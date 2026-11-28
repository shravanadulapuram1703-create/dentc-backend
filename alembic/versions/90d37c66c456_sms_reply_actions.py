"""SMS reply automation (SMS-AUTO-1/2/6).

* ``sms_messages``: ``action_taken`` / ``action_taken_at`` / ``action_taken_by``
  / ``action_error`` / ``action_appointment_id`` — what was done with a reply
  (SMS-AUTO-2).
* ``account_communications.sms_auto_cancel_on_no`` (NOT NULL, default true) +
  ``offices.sms_auto_cancel_on_no`` (nullable = inherit) — SMS-AUTO-1.
* Data, both idempotent:
  - ``appointments.status`` folded onto the canonical Title Case spelling
    (``appointment_status.canonical_status``; unknown values untouched) —
    SMS-AUTO-6. Not reversible (the original casing was noise), so downgrade
    leaves it.
  - ``sms_messages.action_taken`` backfilled for replies the webhook already
    acted on deterministically: ``stop``/``start`` on a matched patient →
    ``opted_out``/``opted_in``; ``reschedule`` with an appointment →
    ``added_to_call_list``; ``confirm`` with an appointment that carries
    ``confirmed_on`` → ``appointment_confirmed``. ``cancel`` is never
    backfilled (the webhook never cancelled).

Revision ID: 90d37c66c456
Revises: a1c7e9d3b5f2
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "90d37c66c456"
down_revision = "a1c7e9d3b5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sms_messages") as b:
        b.add_column(sa.Column("action_taken", sa.String(30), nullable=True))
        b.add_column(sa.Column("action_taken_at", sa.DateTime(), nullable=True))
        b.add_column(sa.Column("action_taken_by", sa.Integer(), nullable=True))
        b.add_column(sa.Column("action_error", sa.Text(), nullable=True))
        b.add_column(sa.Column("action_appointment_id", sa.String(50), nullable=True))
        b.create_foreign_key("fk_sms_messages_action_taken_by_users", "users",
                             ["action_taken_by"], ["id"])
        b.create_foreign_key("fk_sms_messages_action_appointment_id_appointments",
                             "appointments", ["action_appointment_id"], ["id"])
    op.create_index("ix_sms_messages_action_taken", "sms_messages", ["action_taken"])
    op.create_index("ix_sms_messages_action_appointment_id", "sms_messages",
                    ["action_appointment_id"])

    with op.batch_alter_table("account_communications") as b:
        b.add_column(sa.Column("sms_auto_cancel_on_no", sa.Boolean(), nullable=False,
                               server_default=sa.true()))
    with op.batch_alter_table("offices") as b:
        b.add_column(sa.Column("sms_auto_cancel_on_no", sa.Boolean(), nullable=True))

    bind = op.get_bind()

    # SMS-AUTO-6: canonical appointment status spelling.
    from app.services.appointment_status import canonical_updates

    distinct = [r[0] for r in bind.execute(sa.text("SELECT DISTINCT status FROM appointments"))]
    for stored, canonical in canonical_updates(distinct).items():
        bind.execute(sa.text("UPDATE appointments SET status = :c WHERE status = :s"),
                     {"c": canonical, "s": stored})

    # SMS-AUTO-2: record actions the webhook already took.
    bind.execute(sa.text(
        "UPDATE sms_messages SET action_taken = 'opted_out', "
        "action_taken_at = COALESCE(reply_received_on, updated_at) "
        "WHERE action_taken IS NULL AND reply_intent = 'stop' AND patient_id IS NOT NULL"))
    bind.execute(sa.text(
        "UPDATE sms_messages SET action_taken = 'opted_in', "
        "action_taken_at = COALESCE(reply_received_on, updated_at) "
        "WHERE action_taken IS NULL AND reply_intent = 'start' AND patient_id IS NOT NULL"))
    bind.execute(sa.text(
        "UPDATE sms_messages SET action_taken = 'added_to_call_list', "
        "action_appointment_id = appointment_id, "
        "action_taken_at = COALESCE(reply_received_on, updated_at) "
        "WHERE action_taken IS NULL AND reply_intent = 'reschedule' "
        "AND appointment_id IS NOT NULL"))
    bind.execute(sa.text(
        "UPDATE sms_messages SET action_taken = 'appointment_confirmed', "
        "action_appointment_id = appointment_id, "
        "action_taken_at = COALESCE(reply_received_on, updated_at) "
        "WHERE action_taken IS NULL AND reply_intent = 'confirm' "
        "AND appointment_id IN (SELECT id FROM appointments WHERE confirmed_on IS NOT NULL)"))


def downgrade() -> None:
    with op.batch_alter_table("offices") as b:
        b.drop_column("sms_auto_cancel_on_no")
    with op.batch_alter_table("account_communications") as b:
        b.drop_column("sms_auto_cancel_on_no")
    op.drop_index("ix_sms_messages_action_appointment_id", table_name="sms_messages")
    op.drop_index("ix_sms_messages_action_taken", table_name="sms_messages")
    with op.batch_alter_table("sms_messages") as b:
        b.drop_constraint("fk_sms_messages_action_appointment_id_appointments", type_="foreignkey")
        b.drop_constraint("fk_sms_messages_action_taken_by_users", type_="foreignkey")
        b.drop_column("action_appointment_id")
        b.drop_column("action_error")
        b.drop_column("action_taken_by")
        b.drop_column("action_taken_at")
        b.drop_column("action_taken")
