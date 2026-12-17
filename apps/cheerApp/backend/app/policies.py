"""Event-type effect policy: which effect types plays may use in each kind of event.

Admins edit them (PUT /event-types/{eventType}); these are the defaults until then.
Enforced when a play is scheduled or edited, and again when the program is served, so a
phone never receives an effect its event type doesn't allow (even after a policy change).
Each fan can additionally switch types off in the app; their phone skips those itself.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_models import EventTypePolicyORM
from app.models import EventTypePolicy, Play

ALL_EFFECT_TYPES = ["flash", "screen_paint", "photo", "audio", "video"]
EVENT_TYPES = ["sports_game", "concert", "show", "opera"]

DEFAULTS: dict[str, list[str]] = {
    "sports_game": ALL_EFFECT_TYPES,
    "concert": ALL_EFFECT_TYPES,
    # Seated, mostly dark auditoriums: no torch strobe; sound only when the show calls for it.
    "show": ["screen_paint", "photo", "video", "audio"],
    "opera": ["screen_paint", "photo"],
}


def _ordered(types) -> list[str]:
    return [t for t in ALL_EFFECT_TYPES if t in set(types)]


async def all_policies(session: AsyncSession) -> list[EventTypePolicy]:
    saved = {r.event_type: r for r in (await session.execute(select(EventTypePolicyORM))).scalars()}
    return [
        EventTypePolicy(eventType=t, allowedEffectTypes=_ordered(saved[t].allowed_effect_types), isDefault=False)
        if t in saved
        else EventTypePolicy(eventType=t, allowedEffectTypes=DEFAULTS[t], isDefault=True)
        for t in EVENT_TYPES
    ]


async def allowed_for(session: AsyncSession, event_type: str) -> list[str]:
    row = await session.get(EventTypePolicyORM, event_type)
    return _ordered(row.allowed_effect_types) if row else DEFAULTS.get(event_type, ALL_EFFECT_TYPES)


async def save(session: AsyncSession, event_type: str, allowed: list[str]) -> EventTypePolicy:
    allowed = _ordered(allowed)
    stmt = pg_insert(EventTypePolicyORM).values(event_type=event_type, allowed_effect_types=allowed,
                                                updated_at=datetime.now(timezone.utc))
    stmt = stmt.on_conflict_do_update(index_elements=[EventTypePolicyORM.event_type],
                                      set_={"allowed_effect_types": stmt.excluded.allowed_effect_types,
                                            "updated_at": stmt.excluded.updated_at})
    await session.execute(stmt)
    await session.commit()
    return EventTypePolicy(eventType=event_type, allowedEffectTypes=allowed, isDefault=False)


def blocked_types(play: Play, allowed: list[str]) -> list[str]:
    return sorted({a.type for a in play.effects} - set(allowed))
