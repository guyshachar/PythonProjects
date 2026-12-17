"""SQLAlchemy ORM models — the Postgres-facing shape.

Mirrors app/models.py (the Pydantic/API-facing shape); app/repository.py
converts between the two, so the wire contract (shared/play.schema.json) can
evolve independently of storage details.

    places ─< events
    clients ─< events ─< zones
                  │  ─< event_users          (participants + their latest fused location)
                  └─< event_plays >─ plays ─< play_effects
                                        └──< play_assets

A play is shared: event_plays only points at it, so editing a play changes
every event that schedules it. Deleting a scheduled play is restricted while
any event still schedules it.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# All datetimes here are UTC and timezone-aware on the Pydantic side — map them
# to `timestamptz`, or asyncpg rejects offset-aware values on insert.
_UtcDateTime = DateTime(timezone=True)


class ClientORM(Base):
    __tablename__ = "clients"

    client_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str]
    client_type: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)


class PlaceORM(Base):
    __tablename__ = "places"

    place_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str]
    place_type: Mapped[str]
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    radius_m: Mapped[float] = mapped_column(Float)
    beacon_uuid: Mapped[str | None] = mapped_column(String, nullable=True)
    layout: Mapped[dict] = mapped_column(JSONB)  # PlaceLayout: stands > sections > rows
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)


class EventORM(Base):
    __tablename__ = "events"

    event_id: Mapped[str] = mapped_column(String, primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.client_id"), index=True)
    event_type: Mapped[str]
    name: Mapped[str]
    venue: Mapped[str]
    start_time_utc: Mapped[datetime] = mapped_column(_UtcDateTime)
    default_user_type: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)
    beacon_uuid: Mapped[str | None] = mapped_column(String, nullable=True)
    venue_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    venue_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    venue_radius_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), nullable=True, index=True)

    client: Mapped[ClientORM] = relationship()
    zones: Mapped[list["ZoneORM"]] = relationship(
        back_populates="event", cascade="all, delete-orphan", order_by="ZoneORM.zone_id"
    )


class ZoneORM(Base):
    __tablename__ = "zones"

    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True)
    zone_id: Mapped[str] = mapped_column(String, primary_key=True)
    label: Mapped[str]
    qr_token: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    beacon_majors: Mapped[list[int]] = mapped_column(JSONB, default=list)
    geofence: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    seat_ranges: Mapped[list] = mapped_column(JSONB, default=list)

    event: Mapped[EventORM] = relationship(back_populates="zones")


class PlayORM(Base):
    __tablename__ = "plays"

    play_id: Mapped[str] = mapped_column(String, primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.client_id"), index=True)
    name: Mapped[str]
    description: Mapped[str | None] = mapped_column(String, nullable=True)
    schema_version: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(_UtcDateTime)

    assets: Mapped[list["PlayAssetORM"]] = relationship(cascade="all, delete-orphan", order_by="PlayAssetORM.asset_id")
    effects: Mapped[list["PlayEffectORM"]] = relationship(
        cascade="all, delete-orphan", order_by="PlayEffectORM.offset_ms"
    )


class PlayAssetORM(Base):
    __tablename__ = "play_assets"

    play_id: Mapped[str] = mapped_column(ForeignKey("plays.play_id", ondelete="CASCADE"), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String, primary_key=True)
    type: Mapped[str]
    url: Mapped[str]
    sha256: Mapped[str | None] = mapped_column(String, nullable=True)


class PlayEffectORM(Base):
    __tablename__ = "play_effects"

    play_id: Mapped[str] = mapped_column(ForeignKey("plays.play_id", ondelete="CASCADE"), primary_key=True)
    effect_id: Mapped[str] = mapped_column(String, primary_key=True)
    offset_ms: Mapped[int]
    duration_ms: Mapped[int]
    type: Mapped[str]
    params: Mapped[dict] = mapped_column(JSONB)
    zones: Mapped[list[str]] = mapped_column(JSONB)
    hint: Mapped[str | None] = mapped_column(String, nullable=True)  # shown on the fan's screen


class EventPlayORM(Base):
    __tablename__ = "event_plays"

    schedule_id: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), index=True)
    play_id: Mapped[str] = mapped_column(ForeignKey("plays.play_id", ondelete="RESTRICT"), index=True)
    start_at_utc: Mapped[datetime] = mapped_column(_UtcDateTime)
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)

    play: Mapped[PlayORM] = relationship()


class EventUserORM(Base):
    """One anonymous participant (phone) in one event, with its latest fused location.

    Each location report overwrites the row (no history). Rows are purged
    LOCATION_RETENTION after the user was last seen, so nothing outlives the
    event session — docs/LOCATION_ID.md "Privacy".
    """
    __tablename__ = "event_users"

    event_id: Mapped[str] = mapped_column(ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(String, primary_key=True)
    user_type: Mapped[str]
    joined_at: Mapped[datetime] = mapped_column(_UtcDateTime)
    zone_id: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str]
    confidence: Mapped[str]
    in_venue: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    qr_zone_id: Mapped[str | None] = mapped_column(String, nullable=True)  # sticky: last QR scan this session
    beacon_zone_id: Mapped[str | None] = mapped_column(String, nullable=True)  # for beacon hysteresis
    seat_zone_id: Mapped[str | None] = mapped_column(String, nullable=True)  # sticky: zone of the entered seat (seat itself not stored)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    accuracy_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    located_at: Mapped[datetime | None] = mapped_column(_UtcDateTime, nullable=True)  # last location report
    updated_at: Mapped[datetime] = mapped_column(_UtcDateTime, index=True)  # last seen (join or report)
    # Set only when a fan chose to sign in (optional) - links this participant to their account.
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Effect types this fan lets their phone perform (app setting); NULL = every type.
    allowed_effect_types: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    platform: Mapped[str | None] = mapped_column(String, nullable=True)
    device_model: Mapped[str | None] = mapped_column(String, nullable=True)
    app_version: Mapped[str | None] = mapped_column(String, nullable=True)


class EventTypePolicyORM(Base):
    """Effect types allowed in each kind of event (admin-editable; app/policies.py has the
    defaults used for event types without a row)."""
    __tablename__ = "event_type_policies"

    event_type: Mapped[str] = mapped_column(String, primary_key=True)
    allowed_effect_types: Mapped[list[str]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(_UtcDateTime)


# --- Accounts & login (app/auth.py) -------------------------------------------
#
# Same login model as the other RefereeX apps (ClassX, RefPortal): a device (clientIdentifier,
# random per install) pairs with a mobile number either by sending a pre-filled WhatsApp message
# to the shared bot, or with a 6-digit code delivered over WhatsApp. The device row's
# session_identifier is replaced on every pairing, which revokes older tokens for that device.

class AccountORM(Base):
    """A person who can sign in: admins (manage clients/events/plays) or fans (optional)."""
    __tablename__ = "accounts"

    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    mobile_no: Mapped[str] = mapped_column(String, unique=True, index=True)  # digits, e.g. 972501234567
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    role: Mapped[str]  # "admin" | "fan"
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(_UtcDateTime, nullable=True)


class AuthDeviceORM(Base):
    """A paired device (app install or browser)."""
    __tablename__ = "auth_devices"

    client_identifier: Mapped[str] = mapped_column(String, primary_key=True)
    session_identifier: Mapped[str]
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.account_id", ondelete="CASCADE"), index=True)
    platform: Mapped[str | None] = mapped_column(String, nullable=True)
    paired_at: Mapped[datetime] = mapped_column(_UtcDateTime)


class PairingAttemptORM(Base):
    """A WhatsApp pairing in progress: created by /auth/pairing/start, completed (account set) by
    the webhook, consumed by /auth/pairing/poll - tokens are minted at poll time, never stored."""
    __tablename__ = "pairing_attempts"

    client_identifier: Mapped[str] = mapped_column(String, primary_key=True)
    session_identifier: Mapped[str]
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)


class LoginCodeORM(Base):
    """A pending 6-digit WhatsApp login code (only a hash of it is stored)."""
    __tablename__ = "login_codes"

    mobile_no: Mapped[str] = mapped_column(String, primary_key=True)
    code_hash: Mapped[str]
    client_identifier: Mapped[str]
    session_identifier: Mapped[str]
    attempts: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime)
    expires_at: Mapped[datetime] = mapped_column(_UtcDateTime)
