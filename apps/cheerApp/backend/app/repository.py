"""Async repository — one function per operation main.py needs. Each takes the
request's AsyncSession (app/db.py's get_session) and accepts/returns the
Pydantic models from app/models.py, never ORM rows (except the event-user row,
which the location fusion reads field by field), so main.py stays
storage-agnostic.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db_models import (
    AccountORM,
    PlaceORM,
    ClientORM,
    EventORM,
    EventPlayORM,
    EventUserORM,
    PlayEffectORM,
    PlayAssetORM,
    PlayORM,
    ZoneORM,
)
from app.models import (
    Place,
    PlaceLayout,
    Effect,
    Asset,
    Client,
    Event,
    EventPlay,
    Play,
    ScheduledPlay,
    SeatRange,
    Zone,
)


class AlreadyExists(Exception):
    pass


# --- Clients -----------------------------------------------------------------

async def put_client(session: AsyncSession, client: Client) -> Client:
    session.add(ClientORM(client_id=client.clientId, name=client.name, client_type=client.clientType, created_at=client.createdAt))
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AlreadyExists(client.clientId) from exc
    return client


async def get_client(session: AsyncSession, client_id: str) -> Client | None:
    orm = await session.get(ClientORM, client_id)
    return _client_from_orm(orm) if orm else None


async def list_clients(session: AsyncSession) -> list[Client]:
    rows = (await session.execute(select(ClientORM).order_by(ClientORM.name))).scalars().all()
    return [_client_from_orm(c) for c in rows]


def _client_from_orm(orm: ClientORM) -> Client:
    return Client(clientId=orm.client_id, name=orm.name, clientType=orm.client_type, createdAt=orm.created_at)


# --- Places ------------------------------------------------------------------

def _place_to_orm(place: Place, orm: PlaceORM | None = None) -> PlaceORM:
    orm = orm or PlaceORM(place_id=place.placeId, created_at=place.createdAt)
    orm.name, orm.place_type, orm.address = place.name, place.placeType, place.address
    orm.lat, orm.lng, orm.radius_m, orm.beacon_uuid = place.lat, place.lng, place.radiusM, place.beaconUuid
    orm.layout = place.layout.model_dump(mode="json")
    return orm


def _place_from_orm(orm: PlaceORM) -> Place:
    return Place(placeId=orm.place_id, name=orm.name, placeType=orm.place_type, address=orm.address,
                 lat=orm.lat, lng=orm.lng, radiusM=orm.radius_m, beaconUuid=orm.beacon_uuid,
                 layout=PlaceLayout.model_validate(orm.layout or {}), createdAt=orm.created_at)


async def put_place(session: AsyncSession, place: Place) -> Place:
    session.add(_place_to_orm(place))
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AlreadyExists(place.placeId) from exc
    return place


async def update_place(session: AsyncSession, place: Place) -> Place | None:
    orm = await session.get(PlaceORM, place.placeId)
    if not orm:
        return None
    place.createdAt = orm.created_at
    _place_to_orm(place, orm)
    await session.commit()
    return place


async def get_place(session: AsyncSession, place_id: str) -> Place | None:
    orm = await session.get(PlaceORM, place_id)
    return _place_from_orm(orm) if orm else None


async def list_places(session: AsyncSession) -> list[tuple[Place, int]]:
    """Places with how many events each hosts."""
    n = func.count(EventORM.event_id)
    rows = (await session.execute(
        select(PlaceORM, n).outerjoin(EventORM, EventORM.place_id == PlaceORM.place_id)
        .group_by(PlaceORM.place_id).order_by(PlaceORM.name))).all()
    return [(_place_from_orm(p), c) for p, c in rows]


async def place_event_count(session: AsyncSession, place_id: str) -> int:
    return (await session.execute(select(func.count()).where(EventORM.place_id == place_id))).scalar_one()


async def delete_place(session: AsyncSession, place_id: str) -> bool:
    orm = await session.get(PlaceORM, place_id)
    if not orm:
        return False
    await session.delete(orm)
    await session.commit()
    return True


async def replace_zones(session: AsyncSession, event_id: str, zones: list[Zone]) -> None:
    """Swap an event's zones; a zone id that survives keeps its printed QR token."""
    orm = await session.get(EventORM, event_id, options=[selectinload(EventORM.zones)])
    old = {z.zone_id: z.qr_token for z in orm.zones}
    orm.zones.clear()
    await session.flush()
    for z in zones:
        orm.zones.append(ZoneORM(
            event_id=event_id, zone_id=z.zoneId, label=z.label, qr_token=old.get(z.zoneId) or z.qrToken,
            beacon_majors=list(z.beaconMajors), geofence=[list(p) for p in z.geofence] if z.geofence else None,
            seat_ranges=[r.model_dump(exclude_none=True) for r in z.seats]))
    await session.commit()


async def set_event_place(session: AsyncSession, event_id: str, place_id: str | None) -> None:
    orm = await session.get(EventORM, event_id)
    orm.place_id = place_id
    await session.commit()


# --- Events ------------------------------------------------------------------

async def put_event(session: AsyncSession, event: Event) -> Event:
    orm = EventORM(
        event_id=event.eventId,
        client_id=event.clientId,
        event_type=event.eventType,
        name=event.name,
        venue=event.venue,
        start_time_utc=event.startTimeUtc,
        default_user_type=event.defaultUserType,
        created_at=event.createdAt,
        beacon_uuid=event.beaconUuid,
        venue_lat=event.venueLat,
        venue_lng=event.venueLng,
        venue_radius_m=event.venueRadiusM,
        place_id=event.placeId,
        zones=[
            ZoneORM(
                event_id=event.eventId,
                zone_id=z.zoneId,
                label=z.label,
                qr_token=z.qrToken,
                beacon_majors=list(z.beaconMajors),
                geofence=[list(p) for p in z.geofence] if z.geofence else None,
                seat_ranges=[r.model_dump(exclude_none=True) for r in z.seats],
            )
            for z in event.zones
        ],
    )
    session.add(orm)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AlreadyExists(event.eventId) from exc
    return event


async def get_event(session: AsyncSession, event_id: str) -> Event | None:
    orm = await session.get(EventORM, event_id, options=[selectinload(EventORM.zones)])
    return _event_from_orm(orm) if orm else None


async def list_events(session: AsyncSession) -> list[tuple[Event, Client]]:
    rows = (
        await session.execute(
            select(EventORM)
            .order_by(EventORM.start_time_utc.desc())
            .options(selectinload(EventORM.zones), selectinload(EventORM.client))
        )
    ).scalars().all()
    return [(_event_from_orm(e), _client_from_orm(e.client)) for e in rows]


async def resolve_qr_token(session: AsyncSession, event_id: str, qr_token: str) -> str | None:
    stmt = select(ZoneORM.zone_id).where(ZoneORM.event_id == event_id, ZoneORM.qr_token == qr_token)
    return (await session.execute(stmt)).scalar_one_or_none()


def _event_from_orm(orm: EventORM) -> Event:
    return Event(
        eventId=orm.event_id,
        clientId=orm.client_id,
        eventType=orm.event_type,
        name=orm.name,
        venue=orm.venue,
        startTimeUtc=orm.start_time_utc,
        defaultUserType=orm.default_user_type,
        createdAt=orm.created_at,
        beaconUuid=orm.beacon_uuid,
        venueLat=orm.venue_lat,
        venueLng=orm.venue_lng,
        venueRadiusM=orm.venue_radius_m,
        placeId=orm.place_id,
        zones=[
            Zone(
                zoneId=z.zone_id,
                label=z.label,
                qrToken=z.qr_token,
                beaconMajors=z.beacon_majors or [],
                geofence=[tuple(p) for p in z.geofence] if z.geofence else None,
                seats=[SeatRange(**r) for r in (z.seat_ranges or [])],
            )
            for z in orm.zones
        ],
    )


# --- Plays -------------------------------------------------------------------

def _play_children(play: Play) -> tuple[list[PlayAssetORM], list[PlayEffectORM]]:
    assets = [PlayAssetORM(asset_id=a.assetId, type=a.type, url=a.url, sha256=a.sha256) for a in play.assets]
    effects = [
        PlayEffectORM(
            effect_id=a.id, offset_ms=a.offsetMs, duration_ms=a.durationMs, type=a.type, params=a.params, zones=a.zones,
            hint=a.hint,
        )
        for a in play.effects
    ]
    return assets, effects


async def put_play(session: AsyncSession, play: Play) -> Play:
    assets, effects = _play_children(play)
    session.add(
        PlayORM(
            play_id=play.playId,
            client_id=play.clientId,
            name=play.name,
            description=play.description,
            schema_version=play.schemaVersion,
            created_at=play.createdAt,
            updated_at=play.updatedAt,
            assets=assets,
            effects=effects,
        )
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AlreadyExists(play.playId) from exc
    return play


async def replace_play(session: AsyncSession, play: Play) -> Play:
    """Replaces name/description/assets/effects in place (keeps id, owner, createdAt)."""
    orm = await _load_play(session, play.playId)
    orm.name = play.name
    orm.description = play.description
    orm.updated_at = play.updatedAt
    orm.assets, orm.effects = [], []
    await session.flush()  # delete old children before inserting rows with the same keys
    orm.assets, orm.effects = _play_children(play)
    await session.commit()
    return _play_from_orm(orm)


async def get_play(session: AsyncSession, play_id: str) -> Play | None:
    orm = await _load_play(session, play_id)
    return _play_from_orm(orm) if orm else None


async def list_plays(session: AsyncSession, client_id: str | None = None) -> list[Play]:
    stmt = select(PlayORM).options(selectinload(PlayORM.assets), selectinload(PlayORM.effects)).order_by(PlayORM.name)
    if client_id:
        stmt = stmt.where(PlayORM.client_id == client_id)
    return [_play_from_orm(p) for p in (await session.execute(stmt)).scalars().all()]


async def events_using_plays(session: AsyncSession) -> dict[str, list[str]]:
    rows = (await session.execute(select(EventPlayORM.play_id, EventPlayORM.event_id).distinct())).all()
    out: dict[str, list[str]] = {}
    for play_id, event_id in rows:
        out.setdefault(play_id, []).append(event_id)
    return out


async def delete_play(session: AsyncSession, play_id: str) -> bool:
    res = await session.execute(delete(PlayORM).where(PlayORM.play_id == play_id))
    await session.commit()
    return res.rowcount > 0


async def _load_play(session: AsyncSession, play_id: str) -> PlayORM | None:
    return await session.get(PlayORM, play_id, options=[selectinload(PlayORM.assets), selectinload(PlayORM.effects)])


def _play_from_orm(orm: PlayORM) -> Play:
    return Play(
        schemaVersion=orm.schema_version,
        playId=orm.play_id,
        clientId=orm.client_id,
        name=orm.name,
        description=orm.description,
        createdAt=orm.created_at,
        updatedAt=orm.updated_at,
        assets=[Asset(assetId=a.asset_id, type=a.type, url=a.url, sha256=a.sha256) for a in orm.assets],
        effects=[
            Effect(id=a.effect_id, offsetMs=a.offset_ms, durationMs=a.duration_ms, type=a.type, params=a.params, zones=a.zones,
                   hint=a.hint)
            for a in orm.effects
        ],
    )


# --- Event program (scheduled plays) -------------------------------------------

async def schedule_play(session: AsyncSession, ep: EventPlay, created_at: datetime) -> EventPlay:
    session.add(
        EventPlayORM(
            schedule_id=ep.scheduleId, event_id=ep.eventId, play_id=ep.playId, start_at_utc=ep.startAtUtc, created_at=created_at
        )
    )
    await session.commit()
    return ep


async def unschedule_play(session: AsyncSession, event_id: str, schedule_id: str) -> bool:
    res = await session.execute(
        delete(EventPlayORM).where(EventPlayORM.event_id == event_id, EventPlayORM.schedule_id == schedule_id)
    )
    await session.commit()
    return res.rowcount > 0


async def get_program(session: AsyncSession, event_id: str) -> list[ScheduledPlay]:
    return (await get_programs(session, [event_id])).get(event_id, [])


async def get_programs(session: AsyncSession, event_ids: list[str] | None = None) -> dict[str, list[ScheduledPlay]]:
    """Scheduled plays per event, in start order — one query for all events."""
    stmt = (
        select(EventPlayORM)
        .order_by(EventPlayORM.start_at_utc)
        .options(
            selectinload(EventPlayORM.play).selectinload(PlayORM.assets),
            selectinload(EventPlayORM.play).selectinload(PlayORM.effects),
        )
    )
    if event_ids is not None:
        stmt = stmt.where(EventPlayORM.event_id.in_(event_ids))
    out: dict[str, list[ScheduledPlay]] = {}
    for ep in (await session.execute(stmt)).scalars().all():
        out.setdefault(ep.event_id, []).append(
            ScheduledPlay(scheduleId=ep.schedule_id, startAtUtc=ep.start_at_utc, play=_play_from_orm(ep.play))
        )
    return out


async def events_scheduling(session: AsyncSession, play_id: str) -> list[Event]:
    stmt = (
        select(EventORM)
        .where(EventORM.event_id.in_(select(EventPlayORM.event_id).where(EventPlayORM.play_id == play_id)))
        .options(selectinload(EventORM.zones))
    )
    return [_event_from_orm(e) for e in (await session.execute(stmt)).scalars().all()]


# --- Event users (participants + latest location) -------------------------------

async def get_event_user(session: AsyncSession, event_id: str, user_id: str) -> EventUserORM | None:
    return await session.get(EventUserORM, (event_id, user_id))


async def upsert_event_user(session: AsyncSession, values: dict, *, insert_only: tuple[str, ...] = ()) -> None:
    """Insert or update a participant row. Columns named in insert_only (e.g.
    joined_at) are written on insert but never overwritten."""
    stmt = pg_insert(EventUserORM).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[EventUserORM.event_id, EventUserORM.user_id],
        set_={k: stmt.excluded[k] for k in values if k not in ("event_id", "user_id", *insert_only)},
    )
    await session.execute(stmt)
    await session.commit()


async def active_located_users(session: AsyncSession, event_id: str, since: datetime) -> list[EventUserORM]:
    stmt = select(EventUserORM).where(EventUserORM.event_id == event_id, EventUserORM.located_at >= since)
    return list((await session.execute(stmt)).scalars().all())


async def user_counts(session: AsyncSession, located_since: datetime) -> dict[str, dict]:
    """Per event: {"byType": {userType: n}, "located": n}."""
    out: dict[str, dict] = {}
    for event_id, user_type, n in (
        await session.execute(
            select(EventUserORM.event_id, EventUserORM.user_type, func.count()).group_by(
                EventUserORM.event_id, EventUserORM.user_type
            )
        )
    ).all():
        out.setdefault(event_id, {"byType": {}, "located": 0})["byType"][user_type] = n
    for event_id, n in (
        await session.execute(
            select(EventUserORM.event_id, func.count())
            .where(EventUserORM.located_at >= located_since)
            .group_by(EventUserORM.event_id)
        )
    ).all():
        out.setdefault(event_id, {"byType": {}, "located": 0})["located"] = n
    return out


async def users_by_type(session: AsyncSession, event_id: str) -> dict[str, int]:
    rows = (
        await session.execute(
            select(EventUserORM.user_type, func.count()).where(EventUserORM.event_id == event_id).group_by(EventUserORM.user_type)
        )
    ).all()
    return {t: n for t, n in rows}


async def users_allowing(session: AsyncSession, event_id: str, types: list[str]) -> dict[str, int]:
    """Joined phones per effect type whose fan allows it (NULL preference = allows everything)."""
    prefs = (await session.execute(
        select(EventUserORM.allowed_effect_types).where(EventUserORM.event_id == event_id)
    )).scalars().all()
    return {t: sum(1 for p in prefs if p is None or t in p) for t in types}


async def event_devices(session: AsyncSession, event_id: str) -> list[tuple[EventUserORM, AccountORM | None]]:
    rows = (await session.execute(
        select(EventUserORM, AccountORM).outerjoin(AccountORM, AccountORM.account_id == EventUserORM.account_id)
        .where(EventUserORM.event_id == event_id).order_by(EventUserORM.updated_at.desc()))).all()
    return [(u, a) for u, a in rows]


async def delete_event_user(session: AsyncSession, event_id: str, user_id: str) -> bool:
    result = await session.execute(
        delete(EventUserORM).where(EventUserORM.event_id == event_id, EventUserORM.user_id == user_id))
    await session.commit()
    return result.rowcount > 0


async def purge_stale_users(session: AsyncSession, older_than: datetime) -> None:
    await session.execute(delete(EventUserORM).where(EventUserORM.updated_at < older_than))
    await session.commit()
