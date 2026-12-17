"""v2 data model: clients, event types, shared plays + actions, event users

Revision ID: b3d5f7a91c20
Revises: 9a4b6c2e8d31
Create Date: 2026-12-17 12:00:00

- clients (team/club/theater/stadium); every event belongs to one.
- events gain event_type + default_user_type.
- shows/assets/cues -> plays/play_assets/play_actions (reusable, undated)
  + event_plays (an event's scheduled runs of plays). Each event's latest
  show becomes one play scheduled at the show's old start time; cue types
  are renamed (color -> screen_paint, image -> photo).
- device_locations -> event_users (participants with a user_type).

Existing rows get a "Legacy client" (stadium) and event_type sports_game.
Downgrade is not supported (the old show history isn't recoverable).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "b3d5f7a91c20"
down_revision: Union[str, Sequence[str], None] = "9a4b6c2e8d31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LEGACY_CLIENT = "client_legacy"


def upgrade() -> None:
    # --- clients ---
    op.create_table(
        "clients",
        sa.Column("client_id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("client_type", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(
        f"INSERT INTO clients (client_id, name, client_type, created_at) "
        f"SELECT '{LEGACY_CLIENT}', 'Legacy client', 'stadium', now() WHERE EXISTS (SELECT 1 FROM events)"
    )

    # --- events ---
    op.add_column("events", sa.Column("client_id", sa.String(), nullable=True))
    op.add_column("events", sa.Column("event_type", sa.String(), nullable=True))
    op.add_column("events", sa.Column("default_user_type", sa.String(), nullable=True))
    op.execute(
        f"UPDATE events SET client_id = '{LEGACY_CLIENT}', event_type = 'sports_game', default_user_type = 'public_crowd'"
    )
    for col in ("client_id", "event_type", "default_user_type"):
        op.alter_column("events", col, nullable=False)
    op.create_foreign_key("fk_events_client", "events", "clients", ["client_id"], ["client_id"])
    op.create_index("ix_events_client_id", "events", ["client_id"])

    # --- plays ---
    op.create_table(
        "plays",
        sa.Column("play_id", sa.String(), primary_key=True),
        sa.Column("client_id", sa.String(), sa.ForeignKey("clients.client_id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("schema_version", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_plays_client_id", "plays", ["client_id"])
    op.create_table(
        "play_assets",
        sa.Column("play_id", sa.String(), sa.ForeignKey("plays.play_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("asset_id", sa.String(), primary_key=True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=True),
    )
    op.create_table(
        "play_actions",
        sa.Column("play_id", sa.String(), sa.ForeignKey("plays.play_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("action_id", sa.String(), primary_key=True),
        sa.Column("offset_ms", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("zones", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    )
    op.create_table(
        "event_plays",
        sa.Column("schedule_id", sa.String(), primary_key=True),
        sa.Column("event_id", sa.String(), sa.ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False),
        sa.Column("play_id", sa.String(), sa.ForeignKey("plays.play_id", ondelete="RESTRICT"), nullable=False),
        sa.Column("start_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_event_plays_event_id", "event_plays", ["event_id"])
    op.create_index("ix_event_plays_play_id", "event_plays", ["play_id"])

    # Each event's latest published show -> a play + its scheduled run.
    op.execute(
        """
        CREATE TEMP TABLE latest_shows ON COMMIT DROP AS
        SELECT s.* FROM shows s
        JOIN (SELECT event_id, max(id) AS id FROM shows GROUP BY event_id) m ON m.id = s.id
        """
    )
    op.execute(
        f"""
        INSERT INTO plays (play_id, client_id, name, description, schema_version, created_at, updated_at)
        SELECT ls.show_id, '{LEGACY_CLIENT}', e.name || ' — show', 'Migrated from the v1 show of ' || e.event_id,
               'v2', ls.created_at, ls.created_at
        FROM latest_shows ls JOIN events e ON e.event_id = ls.event_id
        """
    )
    op.execute(
        "INSERT INTO play_assets (play_id, asset_id, type, url, sha256) "
        "SELECT ls.show_id, a.asset_id, a.type, a.url, a.sha256 FROM assets a JOIN latest_shows ls ON ls.id = a.show_pk"
    )
    op.execute(
        """
        INSERT INTO play_actions (play_id, action_id, offset_ms, duration_ms, type, params, zones)
        SELECT ls.show_id, c.cue_id, c.offset_ms, c.duration_ms,
               CASE c.type WHEN 'color' THEN 'screen_paint' WHEN 'image' THEN 'photo' ELSE c.type END,
               c.params, c.zones
        FROM cues c JOIN latest_shows ls ON ls.id = c.show_pk
        """
    )
    op.execute(
        "INSERT INTO event_plays (schedule_id, event_id, play_id, start_at_utc, created_at) "
        "SELECT 'sched_' || ls.show_id, ls.event_id, ls.show_id, ls.start_at_utc, ls.created_at FROM latest_shows ls"
    )
    op.drop_table("cues")
    op.drop_table("assets")
    op.drop_table("shows")

    # --- users ---
    op.rename_table("device_locations", "event_users")
    op.alter_column("event_users", "device_id", new_column_name="user_id")
    op.execute("ALTER INDEX ix_device_locations_updated_at RENAME TO ix_event_users_updated_at")
    op.add_column("event_users", sa.Column("user_type", sa.String(), nullable=False, server_default="public_crowd"))
    op.add_column("event_users", sa.Column("joined_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("event_users", sa.Column("located_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE event_users SET joined_at = updated_at, located_at = updated_at")
    op.alter_column("event_users", "joined_at", nullable=False)
    op.alter_column("event_users", "user_type", server_default=None)


def downgrade() -> None:
    raise NotImplementedError("v2 data model migration is one-way; restore from a backup to go back")
