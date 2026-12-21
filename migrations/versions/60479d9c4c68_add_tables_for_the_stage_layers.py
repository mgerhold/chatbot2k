"""Add tables for the layers of the Stage (#346) and for which layer each kind of sound plays on

Revision ID: 60479d9c4c68
Revises: b8d3f6a1e2c7
Create Date: 2026-12-21 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "60479d9c4c68"
down_revision: str | Sequence[str] | None = "b8d3f6a1e2c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "stagelayer",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("is_visible", sa.Boolean(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("is_muted", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stagelayer")),
        sa.UniqueConstraint("name", name=op.f("uq_stagelayer_name")),
    )
    op.create_table(
        "stagesoundroute",
        sa.Column("sound_kind", sa.String(), nullable=False),
        sa.Column("layer_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["layer_id"],
            ["stagelayer.id"],
            name=op.f("fk_stagesoundroute_layer_id_stagelayer"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sound_kind", name=op.f("pk_stagesoundroute")),
    )
    op.create_index(op.f("ix_stagesoundroute_layer_id"), "stagesoundroute", ["layer_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_stagesoundroute_layer_id"), table_name="stagesoundroute")
    op.drop_table("stagesoundroute")
    op.drop_table("stagelayer")
