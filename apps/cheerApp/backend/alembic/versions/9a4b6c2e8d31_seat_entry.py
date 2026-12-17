"""seat entry: zone seat ranges, sticky seat zone per device

Revision ID: 9a4b6c2e8d31
Revises: 7c1e2a9d4f10
Create Date: 2026-12-17 11:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "9a4b6c2e8d31"
down_revision: Union[str, Sequence[str], None] = "7c1e2a9d4f10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "zones",
        sa.Column("seat_ranges", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column("device_locations", sa.Column("seat_zone_id", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("device_locations", "seat_zone_id")
    op.drop_column("zones", "seat_ranges")
