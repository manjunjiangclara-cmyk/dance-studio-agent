"""Record which approved absences released a dated roster seat."""

import sqlalchemy as sa
from alembic import op

revision = "0fde15e1ac17"
down_revision = "7db302ed2cc1"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "session_actions",
        sa.Column("released_roster_seat", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        "absence_releases_seat",
        "session_actions",
        "NOT released_roster_seat OR kind = 'absence_notice'",
    )


def downgrade():
    op.drop_constraint("absence_releases_seat", "session_actions", type_="check")
    op.drop_column("session_actions", "released_roster_seat")
