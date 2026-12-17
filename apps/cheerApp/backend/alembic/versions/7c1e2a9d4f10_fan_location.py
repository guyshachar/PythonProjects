"""fan location: zone beacons/geofences, venue geo, device_locations

Revision ID: 7c1e2a9d4f10
Revises: 32dfecac8b61
Create Date: 2026-12-17 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "7c1e2a9d4f10"
down_revision: Union[str, Sequence[str], None] = "32dfecac8b61"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("events", sa.Column("beacon_uuid", sa.String(), nullable=True))
    op.add_column("events", sa.Column("venue_lat", sa.Float(), nullable=True))
    op.add_column("events", sa.Column("venue_lng", sa.Float(), nullable=True))
    op.add_column("events", sa.Column("venue_radius_m", sa.Float(), nullable=True))
    op.add_column(
        "zones",
        sa.Column("beacon_majors", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column("zones", sa.Column("geofence", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.create_table(
        "device_locations",
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("device_id", sa.String(), nullable=False),
        sa.Column("zone_id", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("confidence", sa.String(), nullable=False),
        sa.Column("in_venue", sa.Boolean(), nullable=True),
        sa.Column("qr_zone_id", sa.String(), nullable=True),
        sa.Column("beacon_zone_id", sa.String(), nullable=True),
        sa.Column("lat", sa.Float(), nullable=True),
        sa.Column("lng", sa.Float(), nullable=True),
        sa.Column("accuracy_m", sa.Float(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["events.event_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id", "device_id"),
    )
    op.create_index("ix_device_locations_updated_at", "device_locations", ["updated_at"])


def downgrade() -> None:
    op.drop_index("ix_device_locations_updated_at", table_name="device_locations")
    op.drop_table("device_locations")
    op.drop_column("zones", "geofence")
    op.drop_column("zones", "beacon_majors")
    op.drop_column("events", "venue_radius_m")
    op.drop_column("events", "venue_lng")
    op.drop_column("events", "venue_lat")
    op.drop_column("events", "beacon_uuid")
