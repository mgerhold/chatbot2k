"""Add the tables for alerts of the alert editor (#580, #349): `stage_alert` (draft and published document of each
alert) and `stage_alert_revision` (the undo history), and mark stored templates an alert generated
(`stage_template.managed_by_alert_id`). Additive: nothing existing changes.

Revision ID: e8b4f0a6c2d5
Revises: d7a3e9c5f1b4
Create Date: 2026-12-28 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8b4f0a6c2d5"
down_revision: str | Sequence[str] | None = "d7a3e9c5f1b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "stage_alert",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("event_kind", sa.String(), nullable=False),
        sa.Column("draft_json", sa.String(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("published_json", sa.String(), nullable=True),
        sa.Column("published_revision", sa.Integer(), nullable=True),
        sa.Column("script_name", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["script_name"], ["script.name"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "stage_alert_revision",
        sa.Column("alert_id", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("parent_revision", sa.Integer(), nullable=True),
        sa.Column("document_json", sa.String(), nullable=False),
        sa.Column("operation_json", sa.String(), nullable=False),
        sa.Column("author", sa.String(), nullable=False),
        sa.Column("is_published", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["alert_id"], ["stage_alert.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("alert_id", "revision"),
    )
    with op.batch_alter_table("stage_template") as batch_op:
        batch_op.add_column(sa.Column("managed_by_alert_id", sa.String(), nullable=True))
        batch_op.create_foreign_key(
            "fk_stage_template_managed_by_alert_id", "stage_alert", ["managed_by_alert_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    """Downgrade schema (the alerts and their history are lost; their templates stay as ordinary ones)."""
    with op.batch_alter_table("stage_template") as batch_op:
        batch_op.drop_constraint("fk_stage_template_managed_by_alert_id", type_="foreignkey")
        batch_op.drop_column("managed_by_alert_id")
    op.drop_table("stage_alert_revision")
    op.drop_table("stage_alert")
