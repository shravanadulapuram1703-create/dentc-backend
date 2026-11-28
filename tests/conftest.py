"""Test fixtures: an in-memory SQLite DB, dependency overrides, and a client.

The suite runs anywhere (no Postgres required). Tenancy/auth dependencies are
overridden to a seeded super-admin so endpoint contracts can be exercised without
a real token exchange. ``test_auth`` covers the genuine login path separately.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user, get_tenant_id
from app.core.config import settings
from app.core.security import hash_password
from app.db.base import Base
from app.db.models import Tenant, User
from app.db.session import get_db
from app.main import app

TEST_PASSWORD = "test1234"

# No Redis in CI/local test runs: degrade to the in-process safe path so cache
# helpers (balances/ledger/reports) don't pay connection timeouts.
settings.REDIS_ENABLED = False

# No cloud storage either. A developer's ``.env`` legitimately carries a real
# ``GCS_BUCKET_DOCUMENTS``, and without this every document-upload test made a
# live call to Google — slow, dependent on whoever's credentials happened to be
# on the machine, and quietly falling back to local storage when they were the
# wrong ones. Tests that want the bucket path use the ``gcs`` fixture in
# ``test_document_storage.py``, which patches this back on with a fake client.
settings.GCS_BUCKET_DOCUMENTS = None

# Same reasoning for Jira. A developer's ``.env`` legitimately carries real
# ``JIRA_*`` credentials, and with them set ``jira_client.is_configured()`` is
# True, so ``test_help_ticket_create_and_list`` filed a **live ticket** against
# whatever project those credentials point at — and failed with a 502 when the
# project didn't accept it. The support module's documented zero-config path
# (a ``LOCAL-<id>`` key, no outbound call) is what the tests are meant to
# exercise; ``test_support.py`` patches the client back in where it wants the
# configured path.
settings.JIRA_BASE_URL = None

# Same reasoning, now for RingCentral (migrated off Twilio 2026-10). A
# developer's ``.env`` legitimately carries real ``RC_APP_CLIENT_ID`` +
# ``RC_APP_CLIENT_SECRET`` + ``RC_USER_JWT``, and with all three set
# ``ringcentral_client.is_configured()`` is True, so every ``POST /sms/send``
# in ``test_sms_module.py`` would go to the **live** RingCentral REST API —
# same failure mode the Twilio comment above used to describe (this
# account's own numbers aren't even TCR-approved for SMS yet, so it would
# just 403 instead of succeeding). The SMS module's documented zero-config
# path (persist ``queued``, log-only, no carrier call) is what the tests are
# meant to exercise; the ``ringcentral_live`` fixture in ``test_sms_module.py``
# patches the credentials back on with a fake ``send_message``. Clear all
# three — ``is_configured()`` requires every one.
settings.RC_APP_CLIENT_ID = None
settings.RC_APP_CLIENT_SECRET = None
settings.RC_USER_JWT = None
# The webhook guards too: a real RC_WEBHOOK_SECRET / verification token in a
# developer's ``.env`` would 403 every webhook test (they post to a
# throwaway path secret); tests that want them set them with monkeypatch.
settings.RC_WEBHOOK_SECRET = None
settings.RC_WEBHOOK_VERIFICATION_TOKEN = None
settings.RC_DEFAULT_FROM = None

# And for the email transports. ``sendgrid_client.is_configured()`` gates the
# patient-email path the same way Twilio gates SMS; ``email.graph_is_configured()``
# / ``SMTP_HOST`` pick the transport for password-reset mail, and
# ``test_auth_extras.py`` hits ``/auth/forgot-password`` without stubbing it —
# with a real ``GRAPH_*`` block in ``.env`` that was a live Microsoft Graph
# ``sendMail`` to a fixture address on every run (fail-soft, so it never
# failed, it just quietly sent). ``test_email_graph_transport.py`` patches the
# Graph/SMTP settings back on per test with a fake ``httpx.post``.
settings.SENDGRID_API_KEY = None
settings.SENDGRID_FROM_EMAIL = None
settings.GRAPH_TENANT_ID = None
settings.GRAPH_CLIENT_ID = None
settings.GRAPH_CLIENT_SECRET = None
settings.SMTP_HOST = None


@pytest.fixture
def db_session(request):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # SQLite does not enforce foreign keys unless asked per connection. Without
    # this, a unit-of-work ordering bug — an UPDATE that references a row whose
    # INSERT the session has not flushed yet — passes here and is a 23503 on
    # Postgres (AppointNow AN-BUG-1 shipped exactly that way). **Opt-in per
    # module** via ``pytestmark = pytest.mark.enforce_fks``: turning it on
    # suite-wide surfaced fixtures that insert an operatory before its provider
    # in one flush and tests that post charges against ids nothing seeded
    # (lab_tracking, scheduler, reports, restorative, medical_alert_surfacing,
    # at least). Fix those, then make it the default.
    if request.node.get_closest_marker("enforce_fks") is not None:

        @event.listens_for(engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = TestingSessionLocal()

    tenant = Tenant(name="Test Practice", code="test", is_active=True)
    session.add(tenant)
    session.commit()
    session.refresh(tenant)

    admin = User(
        tenant_id=tenant.id,
        email="admin@test.local",
        username="admin",
        password_hash=hash_password(TEST_PASSWORD),
        role="super_admin",
        is_active=True,
    )
    session.add(admin)
    session.commit()
    session.refresh(admin)

    session._tenant_id = tenant.id  # type: ignore[attr-defined]
    session._admin = admin  # type: ignore[attr-defined]
    try:
        yield session
    finally:
        session.close()
        # The schema has FK cycles (users <-> providers, ...), so an ordered DROP
        # is impossible with enforcement on; the DB is discarded anyway.
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        Base.metadata.drop_all(engine)


@pytest.fixture
def client(db_session):
    admin = db_session._admin  # type: ignore[attr-defined]
    tenant_id = db_session._tenant_id  # type: ignore[attr-defined]

    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: admin
    app.dependency_overrides[get_tenant_id] = lambda: tenant_id
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()
