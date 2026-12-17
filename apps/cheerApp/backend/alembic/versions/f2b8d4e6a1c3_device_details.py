"""event_users: platform, device model and app version for the admin's device list

Revision ID: f2b8d4e6a1c3
Revises: e5a9c3d1f7b2
"""
import sqlalchemy as sa
from alembic import op

revision = "f2b8d4e6a1c3"
down_revision = "e5a9c3d1f7b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for col in ("platform", "device_model", "app_version"):
        op.add_column("event_users", sa.Column(col, sa.String(), nullable=True))


def downgrade() -> None:
    for col in ("app_version", "device_model", "platform"):
        op.drop_column("event_users", col)
