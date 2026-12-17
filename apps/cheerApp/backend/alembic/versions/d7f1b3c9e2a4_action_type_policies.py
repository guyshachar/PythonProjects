"""action-type policies: per event type, and per fan

Revision ID: d7f1b3c9e2a4
Revises: c4e8a2f61d07
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "d7f1b3c9e2a4"
down_revision = "c4e8a2f61d07"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "event_type_policies",
        sa.Column("event_type", sa.String(), primary_key=True),
        sa.Column("allowed_action_types", JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("event_users", sa.Column("allowed_action_types", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("event_users", "allowed_action_types")
    op.drop_table("event_type_policies")
