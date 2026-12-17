"""places: venues with location and an internal seat map; events.place_id

Revision ID: e5a9c3d1f7b2
Revises: d7f1b3c9e2a4
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e5a9c3d1f7b2"
down_revision = "d7f1b3c9e2a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "places",
        sa.Column("place_id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("place_type", sa.String(), nullable=False),
        sa.Column("address", sa.String(), nullable=True),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lng", sa.Float(), nullable=False),
        sa.Column("radius_m", sa.Float(), nullable=False),
        sa.Column("beacon_uuid", sa.String(), nullable=True),
        sa.Column("layout", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("events", sa.Column("place_id", sa.String(), sa.ForeignKey("places.place_id"), nullable=True))
    op.create_index("ix_events_place_id", "events", ["place_id"])


def downgrade() -> None:
    op.drop_index("ix_events_place_id", table_name="events")
    op.drop_column("events", "place_id")
    op.drop_table("places")
