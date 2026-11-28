"""RingCentral subscription health + filter tracking (RC-BE-1/2/3).

Adds to ``ringcentral_sms_subscriptions``:

* ``event_filters`` — the filters the subscription was created with, so a
  subscription still on the old message-store-only filter is re-created
  with the instant-SMS filter (RC-BE-1).
* ``verification_token_digest`` — SHA-256 of the registered
  ``deliveryMode.verificationToken`` (RC-BE-3); a rotated token forces a
  re-create. The token itself is never stored.
* ``last_event_at`` / ``last_error`` — webhook health for ``GET /sms/gateway``
  (RC-BE-2).

Additive only.

Revision ID: a1c7e9d3b5f2
Revises: 9435491c1d19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a1c7e9d3b5f2"
down_revision = "9435491c1d19"
branch_labels = None
depends_on = None

_TABLE = "ringcentral_sms_subscriptions"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("event_filters", sa.JSON(), nullable=True))
    op.add_column(_TABLE, sa.Column("verification_token_digest", sa.String(length=64), nullable=True))
    op.add_column(_TABLE, sa.Column("last_event_at", sa.DateTime(), nullable=True))
    op.add_column(_TABLE, sa.Column("last_error", sa.String(length=500), nullable=True))


def downgrade() -> None:
    op.drop_column(_TABLE, "last_error")
    op.drop_column(_TABLE, "last_event_at")
    op.drop_column(_TABLE, "verification_token_digest")
    op.drop_column(_TABLE, "event_filters")
