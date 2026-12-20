"""Add the moderator area (#320): who did what, and who decided about a held text

Revision ID: e7b4c2d81f05
Revises: c3f1d2a9b7e4
Create Date: 2026-12-20 23:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7b4c2d81f05"
down_revision: str | Sequence[str] | None = "c3f1d2a9b7e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "moderatoractivity",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("happened_at", sa.DateTime(), nullable=False),
        sa.Column("moderator_twitch_user_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("moderator_name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("source", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_moderatoractivity_happened_at"), "moderatoractivity", ["happened_at"], unique=False)
    op.create_index(
        op.f("ix_moderatoractivity_moderator_twitch_user_id"),
        "moderatoractivity",
        ["moderator_twitch_user_id"],
        unique=False,
    )
    op.add_column(
        "rewardredemption", sa.Column("review_decided_by", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("rewardredemption") as batch_op:
        batch_op.drop_column("review_decided_by")
    op.drop_index(op.f("ix_moderatoractivity_moderator_twitch_user_id"), table_name="moderatoractivity")
    op.drop_index(op.f("ix_moderatoractivity_happened_at"), table_name="moderatoractivity")
    op.drop_table("moderatoractivity")
