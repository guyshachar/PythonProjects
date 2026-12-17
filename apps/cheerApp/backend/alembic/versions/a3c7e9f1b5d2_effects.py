"""Rename actions to effects; optional hint text per effect

Revision ID: a3c7e9f1b5d2
Revises: f2b8d4e6a1c3
"""
import sqlalchemy as sa
from alembic import op

revision = "a3c7e9f1b5d2"
down_revision = "f2b8d4e6a1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("play_actions", "play_effects")
    op.alter_column("play_effects", "action_id", new_column_name="effect_id")
    op.add_column("play_effects", sa.Column("hint", sa.String(), nullable=True))
    op.alter_column("event_users", "allowed_action_types", new_column_name="allowed_effect_types")
    op.alter_column("event_type_policies", "allowed_action_types", new_column_name="allowed_effect_types")


def downgrade() -> None:
    op.alter_column("event_type_policies", "allowed_effect_types", new_column_name="allowed_action_types")
    op.alter_column("event_users", "allowed_effect_types", new_column_name="allowed_action_types")
    op.drop_column("play_effects", "hint")
    op.alter_column("play_effects", "effect_id", new_column_name="action_id")
    op.rename_table("play_effects", "play_actions")
