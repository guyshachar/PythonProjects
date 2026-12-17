"""accounts & login: accounts, auth_devices, pairing_attempts, login_codes; event_users.account_id

Revision ID: c4e8a2f61d07
Revises: b3d5f7a91c20
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c4e8a2f61d07"
down_revision: Union[str, Sequence[str], None] = "b3d5f7a91c20"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("account_id", sa.String(), primary_key=True),
        sa.Column("mobile_no", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("last_login_at", TS, nullable=True),
    )
    op.create_index("ix_accounts_mobile_no", "accounts", ["mobile_no"], unique=True)
    op.create_table(
        "auth_devices",
        sa.Column("client_identifier", sa.String(), primary_key=True),
        sa.Column("session_identifier", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.account_id", ondelete="CASCADE"), nullable=False),
        sa.Column("platform", sa.String(), nullable=True),
        sa.Column("paired_at", TS, nullable=False),
    )
    op.create_index("ix_auth_devices_account_id", "auth_devices", ["account_id"])
    op.create_table(
        "pairing_attempts",
        sa.Column("client_identifier", sa.String(), primary_key=True),
        sa.Column("session_identifier", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.account_id", ondelete="CASCADE"), nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_table(
        "login_codes",
        sa.Column("mobile_no", sa.String(), primary_key=True),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("client_identifier", sa.String(), nullable=False),
        sa.Column("session_identifier", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
    )
    op.add_column("event_users", sa.Column("account_id", sa.String(), nullable=True))
    op.create_foreign_key("fk_event_users_account", "event_users", "accounts", ["account_id"], ["account_id"], ondelete="SET NULL")
    op.create_index("ix_event_users_account_id", "event_users", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_event_users_account_id", table_name="event_users")
    op.drop_constraint("fk_event_users_account", "event_users", type_="foreignkey")
    op.drop_column("event_users", "account_id")
    op.drop_table("login_codes")
    op.drop_table("pairing_attempts")
    op.drop_index("ix_auth_devices_account_id", table_name="auth_devices")
    op.drop_table("auth_devices")
    op.drop_index("ix_accounts_mobile_no", table_name="accounts")
    op.drop_table("accounts")
