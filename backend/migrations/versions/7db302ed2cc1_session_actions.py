"""Record approved absence notices and single-session trial bookings."""

import sqlalchemy as sa
from alembic import op

revision = "7db302ed2cc1"
down_revision = "de9dcadd5243"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "session_actions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column(
            "student_id",
            sa.Uuid(),
            sa.ForeignKey("students.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("class_sessions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "source_message_id",
            sa.Uuid(),
            sa.ForeignKey("messages.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "approved_run_id",
            sa.Uuid(),
            sa.ForeignKey("agent_runs.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_digest", sa.String(64), nullable=False),
        sa.CheckConstraint("kind IN ('absence_notice', 'trial_booking')", name="valid_kind"),
        sa.UniqueConstraint("student_id", "session_id", "kind"),
    )

    op.create_index(
        "uq_session_actions_trial_student",
        "session_actions",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'trial_booking'"),
    )


def downgrade():
    op.drop_table("session_actions")
