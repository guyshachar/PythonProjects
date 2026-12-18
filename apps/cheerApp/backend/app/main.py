"""CheerApp backend — FastAPI service backed by Postgres (see app/db.py,
app/repository.py). Not wired into any other product's DI container on
purpose — see ../README.md.

Data model: Client → Events → scheduled Plays (shared, reusable) → Effects,
plus Event → Users (anonymous participants). See app/models.py.
"""
from __future__ import annotations

import json
import hashlib
import os
import secrets
import time
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from jsonschema import Draft202012Validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth, demo_loop, live, location_buffer, places, policies
from app import location as loc
from app.auth import CurrentUser, optional_user, require_admin
from app import repository as repo
from app.db import engine, get_session
from app.models import (
    QuickShowRequest,
    QuickShowResult,
    DeviceInfo,
    DeviceList,
    UserType,
    ASSET_EFFECT_TYPES,
    CheckinRequest,
    CheckinResponse,
    Client,
    Crowd,
    CrowdPoint,
    CrowdZone,
    Event,
    EventPlay,
    EventSummary,
    EventTypePolicy,
    EventTypePolicyUpdate,
    RunNowRequest,
    RunNowResult,
    EventUser,
    JoinRequest,
    LocationReport,
    LocationResult,
    Place,
    PlaceSummary,
    Play,
    PlaySummary,
    EventPlaceUpdate,
    SeatPoint,
    ZonesFromPlaceRequest,
    Program,
    ScheduledPlay,
    ScheduleRequest,
    TimeResponse,
)

_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "shared" / "play.schema.json"
_play_validator = Draft202012Validator(json.loads(_SCHEMA_PATH.read_text()))

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets_store"
_ASSETS_DIR.mkdir(exist_ok=True)

# A user counts as "located" if they sent a location report within this
# window (clients report every ~10-15s). User rows are deleted after
# USER_RETENTION without activity.
LOCATION_ACTIVE_WINDOW = timedelta(minutes=2)
USER_RETENTION = timedelta(hours=24)


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.settings()  # fail fast on missing prod config
    await auth.bootstrap_admins()
    loop_task = demo_loop.start()  # optional repeating demo shows (CHEERAPP_DEMO_LOOPS)
    location_buffer.start()
    await live.start()
    yield
    await live.stop()
    if loop_task:
        loop_task.cancel()
    await location_buffer.stop()
    await engine.dispose()


app = FastAPI(title="CheerApp API", version="0.2.0", lifespan=lifespan)

# Wide open for now — the web client is served from a different origin with
# no auth yet to scope this to. Tighten once there's a real deployment target
# and/or auth lands (docs/ROADMAP.md Phase 1).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

# Dev-only static file host so Play.assets[].url points at something real for
# local testing (see ../README.md "Assets"). NOT the asset upload/CDN pipeline.
app.include_router(auth.router)

app.mount("/assets", StaticFiles(directory=_ASSETS_DIR), name="assets")

# The web fan page and admin screen (../web), when present - the production image copies them
# to /srv/web: https://api-cheerapp.refereex.com/web/ and /web/admin.html. Same origin as the
# API, so the pages call it directly.
_WEB_DIR = Path(os.environ.get("CHEERAPP_WEB_DIR", Path(__file__).resolve().parents[2] / "web"))


class _RevalidatedStaticFiles(StaticFiles):
    """Web pages must update the moment we deploy: without this, Cloudflare and browsers keep
    a stale admin.js for hours (their default 4 h TTL). no-cache = always revalidate; the
    ETag keeps that a cheap 304."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


if _WEB_DIR.is_dir():
    app.mount("/web", _RevalidatedStaticFiles(directory=_WEB_DIR, html=True), name="web")


def _now() -> datetime:
    return datetime.now(timezone.utc)


@app.get("/time", response_model=TimeResponse)
def get_time() -> TimeResponse:
    """t1/t2 for the client's SNTP-style offset calc (docs/SYNC_DESIGN.md §1).

    Deliberately the cheapest possible handler — any work done here adds
    directly to the asymmetry the offset math assumes is negligible.
    """
    t1 = time.time_ns() // 1_000_000
    t2 = time.time_ns() // 1_000_000
    return TimeResponse(t1=t1, t2=t2)


# --- Clients -----------------------------------------------------------------

# --- Media uploads: photos, videos and sounds that plays show on phones ---------------------
# The file is the request body (Content-Type says what it is). Stored under its SHA-256, so the
# same file uploaded twice is stored once and its URL never changes - phones and the edge can
# cache it for good.
_UPLOAD_TYPES = {
    "image/jpeg": ("image", ".jpg"), "image/png": ("image", ".png"), "image/gif": ("image", ".gif"),
    "image/webp": ("image", ".webp"),
    "video/mp4": ("video", ".mp4"), "video/quicktime": ("video", ".mov"), "video/webm": ("video", ".webm"),
    "audio/mpeg": ("audio", ".mp3"), "audio/mp4": ("audio", ".m4a"), "audio/x-m4a": ("audio", ".m4a"),
    "audio/aac": ("audio", ".aac"), "audio/wav": ("audio", ".wav"), "audio/x-wav": ("audio", ".wav"),
    "audio/ogg": ("audio", ".ogg"),
}
MAX_UPLOAD_BYTES = 30 * 1024 * 1024


@app.post("/assets", status_code=201, dependencies=[Depends(require_admin)])
async def upload_asset(request: Request) -> dict:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    kind = _UPLOAD_TYPES.get(content_type)
    if not kind:
        raise HTTPException(status_code=415, detail=f"unsupported file type {content_type or '(none)'}: "
                                                    "use a JPEG/PNG/GIF/WebP photo, MP4/MOV/WebM video or MP3/M4A/AAC/WAV/OGG sound")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"file over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    if not data:
        raise HTTPException(status_code=422, detail="empty file")
    digest = hashlib.sha256(data).hexdigest()
    name = f"up_{digest[:32]}{kind[1]}"
    path = _ASSETS_DIR / name
    if not path.exists():
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return {"type": kind[0], "url": f"/assets/{name}", "sha256": digest, "bytes": len(data)}


@app.post("/clients", response_model=Client, status_code=201, dependencies=[Depends(require_admin)])
async def create_client(client: Client, session: AsyncSession = Depends(get_session)) -> Client:
    try:
        return await repo.put_client(session, client)
    except repo.AlreadyExists:
        raise HTTPException(status_code=409, detail=f"client {client.clientId!r} already exists")


@app.get("/clients", response_model=list[Client], dependencies=[Depends(require_admin)])
async def list_clients(session: AsyncSession = Depends(get_session)) -> list[Client]:
    return await repo.list_clients(session)


@app.get("/clients/{client_id}", response_model=Client, dependencies=[Depends(require_admin)])
async def get_client(client_id: str, session: AsyncSession = Depends(get_session)) -> Client:
    client = await repo.get_client(session, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="client not found")
    return client


# --- Plays -------------------------------------------------------------------

def _validate_play(play: Play) -> None:
    errors = sorted(_play_validator.iter_errors(json.loads(play.model_dump_json())), key=str)
    if errors:
        raise HTTPException(
            status_code=422,
            detail=[f"{'/'.join(str(p) for p in e.path)}: {e.message}" for e in errors],
        )
    if len({a.id for a in play.effects}) != len(play.effects):
        raise HTTPException(status_code=422, detail="effect ids must be unique within a play")
    # JSON Schema can't express "assetId must exist in assets[]" — check it here,
    # so a dangling reference fails now, not as a missing render at showtime
    # (the whole point of pre-fetching assets, docs/ARCHITECTURE.md §5).
    known = {a.assetId for a in play.assets}
    missing = sorted(
        {a.params["assetId"] for a in play.effects if a.type in ASSET_EFFECT_TYPES and a.params.get("assetId") not in known}
    )
    if missing:
        raise HTTPException(status_code=422, detail=f"effect(s) reference assetId(s) not present in play.assets: {missing}")


def _zone_conflicts(play: Play, event: Event) -> list[str]:
    """Zone ids the play's effects target that this event doesn't have. A shared
    play addresses zones by id, so every event scheduling it must define them."""
    have = {z.zoneId for z in event.zones} | {"ALL"}
    return sorted({z for a in play.effects for z in a.zones if z not in have})


def _play_summary(play: Play, used_by: list[str]) -> PlaySummary:
    return PlaySummary(
        playId=play.playId,
        clientId=play.clientId,
        name=play.name,
        description=play.description,
        effectCount=len(play.effects),
        assetCount=len(play.assets),
        durationMs=max((a.offsetMs + a.durationMs for a in play.effects), default=0),
        effectTypes=sorted({a.type for a in play.effects}),
        usedByEvents=sorted(used_by),
        updatedAt=play.updatedAt,
    )


@app.post("/plays", response_model=Play, status_code=201, dependencies=[Depends(require_admin)])
async def create_play(play: Play, session: AsyncSession = Depends(get_session)) -> Play:
    if not await repo.get_client(session, play.clientId):
        raise HTTPException(status_code=422, detail=f"unknown clientId {play.clientId!r}")
    _validate_play(play)
    try:
        return await repo.put_play(session, play)
    except repo.AlreadyExists:
        raise HTTPException(status_code=409, detail=f"play {play.playId!r} already exists")


# --- Play catalog: plays anyone can run on their own phone ------------------------------------
# Only plays scheduled in some event (quick shows included): those are already public through
# the event's program, so listing them exposes nothing new. A draft play stays private.
@app.get("/catalog/plays", response_model=list[PlaySummary])
async def catalog_plays(session: AsyncSession = Depends(get_session)) -> list[PlaySummary]:
    used = await _catalog_usage(session)
    return sorted((_play_summary(p, used[p.playId]) for p in await repo.list_plays(session) if p.playId in used),
                  key=lambda s: s.name.lower())


async def _catalog_usage(session: AsyncSession) -> dict[str, list[str]]:
    """playId -> events scheduling it; a play whose quick show was made (shared) counts too."""
    used = await repo.events_using_plays(session)
    for event, _ in await repo.list_events(session):
        if event.eventId.startswith(QUICK_SHOW_PREFIX):
            used.setdefault(event.eventId[len(QUICK_SHOW_PREFIX):], []).append(event.eventId)
    return used


@app.get("/catalog/plays/{play_id}", response_model=Play)
async def catalog_play(play_id: str, session: AsyncSession = Depends(get_session)) -> Play:
    play = await repo.get_play(session, play_id)
    if not play or play_id not in await _catalog_usage(session):
        raise HTTPException(status_code=404, detail="play not found")
    return play


@app.get("/plays", response_model=list[PlaySummary], dependencies=[Depends(require_admin)])
async def list_plays(clientId: str | None = None, session: AsyncSession = Depends(get_session)) -> list[PlaySummary]:
    used = await repo.events_using_plays(session)
    return [_play_summary(p, used.get(p.playId, [])) for p in await repo.list_plays(session, clientId)]


@app.get("/plays/{play_id}", response_model=Play, dependencies=[Depends(require_admin)])
async def get_play(play_id: str, session: AsyncSession = Depends(get_session)) -> Play:
    play = await repo.get_play(session, play_id)
    if not play:
        raise HTTPException(status_code=404, detail="play not found")
    return play


@app.put("/plays/{play_id}", response_model=Play, dependencies=[Depends(require_admin)])
async def update_play(play_id: str, body: Play, session: AsyncSession = Depends(get_session)) -> Play:
    """Replaces a play's content. Because plays are shared, the new effects must
    still fit every event that schedules this play (zone ids) — otherwise 422."""
    existing = await repo.get_play(session, play_id)
    if not existing:
        raise HTTPException(status_code=404, detail="play not found")
    play = body.model_copy(update={"playId": play_id, "clientId": existing.clientId, "createdAt": existing.createdAt, "updatedAt": _now()})
    _validate_play(play)
    conflicts = {e.eventId: c for e in await repo.events_scheduling(session, play_id) if (c := _zone_conflicts(play, e))}
    if conflicts:
        raise HTTPException(status_code=422, detail=f"zones missing in events that schedule this play: {conflicts}")
    blocked = {}
    for e in await repo.events_scheduling(session, play_id):
        if b := policies.blocked_types(play, await policies.allowed_for(session, e.eventType)):
            blocked[e.eventId] = b
    if blocked:
        raise HTTPException(status_code=422, detail=f"effect types not allowed in events that schedule this play: {blocked}")
    saved = await repo.replace_play(session, play)
    await live.program_changed(*(e.eventId for e in await repo.events_scheduling(session, play_id)))
    return saved


@app.delete("/plays/{play_id}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_play(play_id: str, session: AsyncSession = Depends(get_session)) -> Response:
    try:
        if not await repo.delete_play(session, play_id):
            raise HTTPException(status_code=404, detail="play not found")
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="play is still scheduled in an event — unschedule it first")
    return Response(status_code=204)


# --- Events ------------------------------------------------------------------

# --- Places --------------------------------------------------------------------

def _place_summary(place: Place, event_count: int) -> PlaceSummary:
    stands, sections, seats = places.counts(place.layout)
    return PlaceSummary(placeId=place.placeId, name=place.name, placeType=place.placeType, address=place.address,
                        lat=place.lat, lng=place.lng, standCount=stands, sectionCount=sections, seatCount=seats,
                        eventCount=event_count)


def _check_layout(place: Place) -> None:
    try:
        places.validate(place.layout)
    except places.LayoutError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


async def _place_or_404(session: AsyncSession, place_id: str) -> Place:
    place = await repo.get_place(session, place_id)
    if not place:
        raise HTTPException(status_code=404, detail="place not found")
    return place


@app.post("/places", response_model=Place, status_code=201, dependencies=[Depends(require_admin)])
async def create_place(place: Place, session: AsyncSession = Depends(get_session)) -> Place:
    _check_layout(place)
    try:
        return await repo.put_place(session, place)
    except repo.AlreadyExists:
        raise HTTPException(status_code=409, detail=f"place {place.placeId!r} already exists")


@app.get("/places", response_model=list[PlaceSummary], dependencies=[Depends(require_admin)])
async def list_places(session: AsyncSession = Depends(get_session)) -> list[PlaceSummary]:
    return [_place_summary(p, n) for p, n in await repo.list_places(session)]


@app.get("/place-templates/{place_type}", dependencies=[Depends(require_admin)])
async def place_template(place_type: str) -> dict:
    """A typical starting map for a stadium, arena or concert hall."""
    if place_type not in ("stadium", "arena", "concert"):
        raise HTTPException(status_code=404, detail="unknown place type")
    return places.template(place_type).model_dump(mode="json")


@app.get("/places/{place_id}", response_model=Place)
async def get_place(place_id: str, session: AsyncSession = Depends(get_session)) -> Place:
    """Public: the apps draw the map (and let fans pick their section) from it."""
    return await _place_or_404(session, place_id)


@app.get("/places/{place_id}/seats", response_model=list[SeatPoint])
async def place_seats(place_id: str, session: AsyncSession = Depends(get_session)) -> list[SeatPoint]:
    """Every seat's position on the map - what plays are designed against."""
    return places.seat_points((await _place_or_404(session, place_id)).layout)


@app.put("/places/{place_id}", response_model=Place, dependencies=[Depends(require_admin)])
async def update_place(place_id: str, place: Place, session: AsyncSession = Depends(get_session)) -> Place:
    place.placeId = place_id
    _check_layout(place)
    updated = await repo.update_place(session, place)
    if not updated:
        raise HTTPException(status_code=404, detail="place not found")
    return updated


@app.delete("/places/{place_id}", status_code=204, dependencies=[Depends(require_admin)])
async def delete_place(place_id: str, session: AsyncSession = Depends(get_session)) -> Response:
    if n := await repo.place_event_count(session, place_id):
        raise HTTPException(status_code=409, detail=f"place hosts {n} event(s); move them first")
    if not await repo.delete_place(session, place_id):
        raise HTTPException(status_code=404, detail="place not found")
    return Response(status_code=204)


@app.put("/events/{event_id}/place", response_model=Event, dependencies=[Depends(require_admin)])
async def set_event_place(event_id: str, body: EventPlaceUpdate, session: AsyncSession = Depends(get_session)) -> Event:
    """Host an existing event at a place (or detach it). Zones stay until regenerated."""
    await _event_or_404(session, event_id)
    if body.placeId:
        await _place_or_404(session, body.placeId)
    await repo.set_event_place(session, event_id, body.placeId)
    return await _event_or_404(session, event_id)


@app.post("/events/{event_id}/zones/from-place", response_model=Event, dependencies=[Depends(require_admin)])
async def zones_from_place(event_id: str, body: ZonesFromPlaceRequest, session: AsyncSession = Depends(get_session)) -> Event:
    """Replace the event's zones with ones generated from its place's map: one per stand,
    section, row or seat. Zone ids that survive keep their QR tokens."""
    event = await _event_or_404(session, event_id)
    if not event.placeId:
        raise HTTPException(status_code=422, detail="event has no place")
    place = await _place_or_404(session, event.placeId)
    try:
        zones = places.zones_from_layout(place, body.granularity, body.lang)
    except places.LayoutError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    for z in zones:
        z.qrToken = secrets.token_urlsafe(12)
    await repo.replace_zones(session, event_id, zones)
    return await _event_or_404(session, event_id)


@app.post("/events", response_model=Event, status_code=201, dependencies=[Depends(require_admin)])
async def create_event(event: Event, session: AsyncSession = Depends(get_session)) -> Event:
    if not await repo.get_client(session, event.clientId):
        raise HTTPException(status_code=422, detail=f"unknown clientId {event.clientId!r}")
    if event.placeId:
        place = await repo.get_place(session, event.placeId)
        if not place:
            raise HTTPException(status_code=422, detail=f"unknown placeId {event.placeId!r}")
        # The place's location is the event's, unless the event says otherwise.
        event.venueLat = place.lat if event.venueLat is None else event.venueLat
        event.venueLng = place.lng if event.venueLng is None else event.venueLng
        event.venueRadiusM = place.radiusM if event.venueRadiusM is None else event.venueRadiusM
        event.beaconUuid = event.beaconUuid or place.beaconUuid
    # Zones without a QR token get an unguessable one minted here, so every zone
    # has something printable on its signage. A caller-supplied token is kept.
    for zone in event.zones:
        if not zone.qrToken:
            zone.qrToken = secrets.token_urlsafe(12)
    if len({z.zoneId for z in event.zones}) != len(event.zones):
        raise HTTPException(status_code=422, detail="zone ids must be unique within an event")
    try:
        return await repo.put_event(session, event)
    except repo.AlreadyExists:
        raise HTTPException(status_code=409, detail=f"event {event.eventId!r} already exists")


# --- Edge caching (crowd scale) ----------------------------------------------
# What every phone in an event fetches - the event and its program - is identical for all of
# them, so Cloudflare's edge serves it (cache rule on /events/*/program, see
# docs/ARCHITECTURE.md "Scale"). A short shared TTL keeps edits visible within seconds; the
# ETag lets the edge (and phones) revalidate with a 304 instead of a full body.
EDGE_CACHE_CONTROL = "public, max-age=5, s-maxage=10, stale-while-revalidate=30"


def _cacheable(request: Request, model) -> Response:
    body = model.model_dump_json().encode()
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": EDGE_CACHE_CONTROL}
    if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


# --- App links: one join link that opens the app when installed, the web page otherwise ---
# QR codes and shared links point at https://<host>/join?event=...  iOS (Universal Links) and
# Android (App Links) hand that URL straight to the installed app - which joins the event,
# signed in or not - after checking the two files below. Without the app the phone loads
# /join, which forwards to the web fan page; that page suggests installing the app.

IOS_APP_IDS = ["BLLS9LPHDG.com.guyshachar.cheerapp"]
ANDROID_APPS = {
    # package: SHA-256 fingerprints of the signing certificates (debug builds; upload key).
    # When the app reaches Google Play, add Play App Signing's certificate here too.
    "com.refereex.cheerapp": [
        "F1:D8:5C:4F:4F:08:01:E8:29:25:BB:5D:A0:99:D1:3C:48:BA:F8:8F:6F:6E:38:26:9E:FC:07:22:B0:0C:CB:49",
        "3C:23:37:DF:24:E2:07:5E:8A:C8:BC:4E:8D:31:DA:8D:BC:8F:91:42:12:51:52:E4:40:94:4F:06:F1:F8:3A:6A",
    ],
    "com.refereex.cheerapp.dev": [
        "3C:23:37:DF:24:E2:07:5E:8A:C8:BC:4E:8D:31:DA:8D:BC:8F:91:42:12:51:52:E4:40:94:4F:06:F1:F8:3A:6A",
    ],
}
_WELL_KNOWN_CACHE = {"Cache-Control": "public, max-age=3600"}


@app.get("/.well-known/apple-app-site-association", include_in_schema=False)
async def apple_app_site_association() -> Response:
    body = {
        "applinks": {
            # iOS 13+ reads "components"; older versions read "appID"/"paths".
            "details": [{"appIDs": IOS_APP_IDS, "components": [{"/": "/join", "comment": "event join links"}],
                         "appID": IOS_APP_IDS[0], "paths": ["/join"]}],
        },
    }
    return Response(content=json.dumps(body), media_type="application/json", headers=_WELL_KNOWN_CACHE)


@app.get("/.well-known/assetlinks.json", include_in_schema=False)
async def android_asset_links() -> Response:
    body = [
        {"relation": ["delegate_permission/common.handle_all_urls"],
         "target": {"namespace": "android_app", "package_name": pkg, "sha256_cert_fingerprints": certs}}
        for pkg, certs in ANDROID_APPS.items()
    ]
    return Response(content=json.dumps(body), media_type="application/json", headers=_WELL_KNOWN_CACHE)


@app.get("/join", include_in_schema=False)
async def join_redirect(request: Request) -> Response:
    """Reached only when the app isn't installed (or the link was opened inside another app's
    browser): on to the web fan page with the same event/zone/seat parameters."""
    query = request.url.query
    return Response(status_code=302, headers={"Location": "/web/index.html" + (f"?{query}" if query else ""),
                                               "Cache-Control": "no-store"})


# --- Join QR codes ------------------------------------------------------------------

def _join_url(request: Request, event_id: str, qr: str | None, user_type: str | None) -> str:
    """The web fan page for this event: any phone camera opens it, no app needed. Built here,
    never taken from the caller, so a CheerApp QR code can't be made to point elsewhere."""
    from urllib.parse import urlencode
    base = os.environ.get("CHEERAPP_PUBLIC_JOIN_URL") or f"{request.url.scheme}://{request.url.netloc}/join"
    params = {"event": event_id} | ({"qr": qr} if qr else {}) | ({"userType": user_type} if user_type else {})
    return f"{base}?{urlencode(params)}"


@app.get("/events/{event_id}/join-qr.svg")
async def join_qr(
    event_id: str,
    request: Request,
    qr: str | None = Query(default=None, max_length=64),
    userType: UserType | None = None,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """QR code of the event's join link (whole venue, or a zone with ?qr=<zone token>), to
    scan from a screen, share or print. Public like the event itself, so <img> can load it."""
    import io

    import qrcode
    import qrcode.image.svg

    event = await _event_or_404(session, event_id)
    if qr and qr not in {z.qrToken for z in event.zones}:
        raise HTTPException(status_code=404, detail="unknown zone code")
    url = _join_url(request, event_id, qr, userType)
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=300", "X-Join-Url": url})


@app.get("/events/{event_id}", response_model=Event)
async def get_event(event_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    return _cacheable(request, await _event_cached(session, event_id))


async def _event_or_404(session: AsyncSession, event_id: str) -> Event:
    event = await repo.get_event(session, event_id)
    if not event:
        raise HTTPException(status_code=404, detail="event not found")
    return event


# Location reports and joins arrive by the thousand during a show; they only need the
# event's zones and venue, so those are kept in memory briefly instead of read every time.
_EVENT_CACHE_SECONDS = 5.0
_event_cache: dict[str, tuple[float, Event]] = {}


# Phone traffic that doesn't change an event; any other write clears the cache at once.
_PHONE_WRITES = ("/location", "/users", "/checkin")


@app.middleware("http")
async def _drop_event_cache_on_admin_writes(request: Request, call_next):
    response = await call_next(request)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not request.url.path.endswith(_PHONE_WRITES) \
            and "/users/" not in request.url.path:
        _event_cache.clear()
        _program_cache.clear()
    return response


async def _event_cached(session: AsyncSession, event_id: str) -> Event:
    hit = _event_cache.get(event_id)
    if hit and time.monotonic() - hit[0] < _EVENT_CACHE_SECONDS:
        return hit[1]
    event = await _event_or_404(session, event_id)
    _event_cache[event_id] = (time.monotonic(), event)
    if len(_event_cache) > 500:
        _event_cache.clear()
    return event


def _window(sp: ScheduledPlay) -> tuple[datetime, datetime]:
    dur = max((a.offsetMs + a.durationMs for a in sp.play.effects), default=0)
    return sp.startAtUtc, sp.startAtUtc + timedelta(milliseconds=dur)


@app.get("/events", response_model=list[EventSummary], dependencies=[Depends(require_admin)])
async def list_events(session: AsyncSession = Depends(get_session)) -> list[EventSummary]:
    """Admin monitoring list — every event with its derived status, program
    summary, user counts and live counters (see EventSummary)."""
    await location_buffer.flush()  # admin view: include reports not yet written
    now = _now()
    await repo.purge_stale_users(session, now - USER_RETENTION)
    rows = await repo.list_events(session)
    phones = await live.fan_counts()
    checkins = await live.counters([f"checkins:{e.eventId}" for e, _ in rows])
    programs = await repo.get_programs(session)
    counts = await repo.user_counts(session, now - LOCATION_ACTIVE_WINDOW)

    out = []
    for event, client in rows:
        program = programs.get(event.eventId, [])
        windows = [_window(sp) for sp in program]
        if not program:
            status = "draft"
        elif any(s <= now <= e for s, e in windows):
            status = "live"
        elif now > max(e for _, e in windows):
            status = "ended"
        else:
            status = "scheduled"
        upcoming = [sp for sp in program if sp.startAtUtc > now]
        c = counts.get(event.eventId, {"byType": {}, "located": 0})
        ck = checkins.get(f"checkins:{event.eventId}", {})
        out.append(
            EventSummary(
                eventId=event.eventId,
                name=event.name,
                venue=event.venue,
                eventType=event.eventType,
                clientId=client.clientId,
                clientName=client.name,
                startTimeUtc=event.startTimeUtc,
                createdAt=event.createdAt,
                defaultUserType=event.defaultUserType,
                zoneCount=len(event.zones),
                placeId=event.placeId,
                status=status,
                playCount=len(program),
                effectCount=sum(len(sp.play.effects) for sp in program),
                nextPlayName=upcoming[0].play.name if upcoming else None,
                nextPlayStartAtUtc=upcoming[0].startAtUtc if upcoming else None,
                programStartAtUtc=min((s for s, _ in windows), default=None),
                programEndAtUtc=max((e for _, e in windows), default=None),
                users=sum(c["byType"].values()),
                usersByType=c["byType"],
                connectedDevices=phones.get(event.eventId, 0),
                checkins=sum(ck.values()),
                checkinsByZone=ck,
                locatedDevices=c["located"],
            )
        )
    return out


# --- Event program -----------------------------------------------------------

@app.post("/events/{event_id}/plays", response_model=EventPlay, status_code=201, dependencies=[Depends(require_admin)])
async def schedule_play(event_id: str, body: ScheduleRequest, session: AsyncSession = Depends(get_session)) -> EventPlay:
    """Schedule a play in this event at startAtUtc. The same play may be
    scheduled in many events, and more than once in one event."""
    event = await _event_or_404(session, event_id)
    play = await repo.get_play(session, body.playId)
    if not play:
        raise HTTPException(status_code=422, detail=f"unknown playId {body.playId!r}")
    if conflicts := _zone_conflicts(play, event):
        raise HTTPException(status_code=422, detail=f"play targets zones this event doesn't have: {conflicts}")
    if blocked := policies.blocked_types(play, await policies.allowed_for(session, event.eventType)):
        raise HTTPException(status_code=422, detail=f"{event.eventType} events don't allow these effect types: {blocked}")
    ep = EventPlay(scheduleId=f"sched_{secrets.token_hex(6)}", eventId=event_id, playId=play.playId, startAtUtc=body.startAtUtc)
    saved = await repo.schedule_play(session, ep, _now())
    await live.program_changed(event_id)
    return saved


QUICK_SHOW_PREFIX = "show_"


@app.post("/plays/{play_id}/quick-show", response_model=QuickShowResult, status_code=201,
          dependencies=[Depends(require_admin)])
async def quick_show(play_id: str, body: QuickShowRequest, session: AsyncSession = Depends(get_session)) -> QuickShowResult:
    """Run a play without setting up an event. Each play has one standing "quick show" event
    (id show_<playId>), made on first use, so its join link and QR stay the same and can be
    shared ahead of time. It borrows the seat map of an event already scheduling the play
    (when the play paints by seat); otherwise it's whole-venue. With leadSeconds it also runs
    the play now, exactly like the event's Run now."""
    play = await repo.get_play(session, play_id)
    if not play:
        raise HTTPException(status_code=404, detail="play not found")
    event_id = QUICK_SHOW_PREFIX + play_id
    event = await repo.get_event(session, event_id)
    created = False
    if not event:
        targeted = {z for e in play.effects for z in e.zones} - {"ALL"}
        source = None
        if targeted:
            candidates = [e for e in await repo.events_scheduling(session, play_id)
                          if not e.eventId.startswith(QUICK_SHOW_PREFIX) and targeted <= {z.zoneId for z in e.zones}]
            source = max(candidates, key=lambda e: e.createdAt, default=None)
            if not source:
                raise HTTPException(status_code=422, detail="this play paints by seat, but no event with those seats "
                                                            "schedules it yet: schedule it in one event first")
        event_type = None
        for t in ([source.eventType] if source else []) + ["show", "concert", "sports_game", "opera"]:
            if not policies.blocked_types(play, await policies.allowed_for(session, t)):
                event_type = t
                break
        if not event_type:
            raise HTTPException(status_code=422, detail="no event type allows all of this play's effect types")
        event = Event(
            eventId=event_id, clientId=play.clientId, eventType=event_type, name=play.name,
            venue=source.venue if source else "Anywhere", startTimeUtc=_now().replace(microsecond=0),
            placeId=source.placeId if source else None,
            zones=[z.model_copy(update={"qrToken": None}) for z in source.zones] if source else [],
            venueLat=source.venueLat if source else None, venueLng=source.venueLng if source else None,
            venueRadiusM=source.venueRadiusM if source else None, beaconUuid=source.beaconUuid if source else None,
        )
        for zone in event.zones:
            zone.qrToken = secrets.token_urlsafe(12)
        try:
            event = await repo.put_event(session, event)
            created = True
        except repo.AlreadyExists:  # another admin tapped at the same moment
            event = await _event_or_404(session, event_id)
        _event_cache.pop(event_id, None)
    run = None
    if body.leadSeconds is not None:
        run = await run_now(event_id, RunNowRequest(playId=play_id, leadSeconds=body.leadSeconds), session)
    return QuickShowResult(eventId=event_id, name=event.name, created=created, run=run)


@app.post("/events/{event_id}/run-now", response_model=RunNowResult, status_code=201,
          dependencies=[Depends(require_admin)])
async def run_now(event_id: str, body: RunNowRequest, session: AsyncSession = Depends(get_session)) -> RunNowResult:
    """Run a play now: scheduled leadSeconds ahead and pushed at once over the live channel to
    every connected phone (message {"type": "run_now", "scheduledPlay", "leadSeconds"}), which
    adds it straight away and shows a "starts in N seconds" notification - no waiting for the
    phones' next (edge-cached) program refresh. Phones not connected pick it up on that refresh."""
    event = await _event_or_404(session, event_id)
    play = await repo.get_play(session, body.playId)
    if not play:
        raise HTTPException(status_code=422, detail=f"unknown playId {body.playId!r}")
    if conflicts := _zone_conflicts(play, event):
        raise HTTPException(status_code=422, detail=f"play targets zones this event doesn't have: {conflicts}")
    allowed = await policies.allowed_for(session, event.eventType)
    if blocked := policies.blocked_types(play, allowed):
        raise HTTPException(status_code=422, detail=f"{event.eventType} events don't allow these effect types: {blocked}")
    start = (_now() + timedelta(seconds=body.leadSeconds)).replace(microsecond=0)
    ep = await repo.schedule_play(
        session, EventPlay(scheduleId=f"sched_{secrets.token_hex(6)}", eventId=event_id, playId=play.playId, startAtUtc=start), _now()
    )
    phones = await live.fan_count(event_id)
    sp = ScheduledPlay(scheduleId=ep.scheduleId, startAtUtc=start, play=play)
    await live.send(event_id, {"type": "run_now", "leadSeconds": body.leadSeconds, "v": time.time_ns() // 1_000_000,
                               "scheduledPlay": json.loads(sp.model_dump_json())})
    return RunNowResult(scheduleId=ep.scheduleId, startAtUtc=start, phonesNotified=phones)


@app.delete("/events/{event_id}/plays/{schedule_id}", status_code=204, dependencies=[Depends(require_admin)])
async def unschedule_play(event_id: str, schedule_id: str, session: AsyncSession = Depends(get_session)) -> Response:
    if not await repo.unschedule_play(session, event_id, schedule_id):
        raise HTTPException(status_code=404, detail="scheduled play not found")
    await live.program_changed(event_id)
    return Response(status_code=204)


@app.get("/events/{event_id}/program", response_model=Program)
async def get_program(event_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """Every play scheduled in the event, with full effects + assets, in start
    order — what fan clients pre-fetch and run. Clients re-poll it to pick up
    plays scheduled or edited after they joined."""
    hit = _program_cache.get(event_id)
    if hit and time.monotonic() - hit[0] < _PROGRAM_CACHE_SECONDS:
        return _cacheable(request, hit[1])
    event = await _event_or_404(session, event_id)
    allowed = set(await policies.allowed_for(session, event.eventType))
    plays = [
        sp.model_copy(update={"play": sp.play.model_copy(update={"effects": [a for a in sp.play.effects if a.type in allowed]})})
        for sp in await repo.get_program(session, event_id)
    ]
    program = Program(eventId=event_id, plays=plays)
    _program_cache[event_id] = (time.monotonic(), program)
    return _cacheable(request, program)


# Each process keeps an event's program briefly (phones mostly get it from Cloudflare, but not
# all). Any program change - in any process - drops it at once via live.program_change_hooks,
# so a download after "program_changed" never gets the old one.
_PROGRAM_CACHE_SECONDS = 30.0
_program_cache: dict[str, tuple[float, Program]] = {}
live.program_change_hooks.append(lambda event_id: _program_cache.pop(event_id, None))


# --- Event-type effect policy (app/policies.py) -------------------------------

@app.get("/event-types", response_model=list[EventTypePolicy])
async def list_event_type_policies(session: AsyncSession = Depends(get_session)) -> list[EventTypePolicy]:
    """Which effect types each kind of event allows. Public: apps can show it to fans."""
    return await policies.all_policies(session)


@app.put("/event-types/{event_type}", response_model=EventTypePolicy, dependencies=[Depends(require_admin)])
async def save_event_type_policy(event_type: str, body: EventTypePolicyUpdate,
                                 session: AsyncSession = Depends(get_session)) -> EventTypePolicy:
    """Admin: set the allowed effect types for an event type. Already-scheduled plays keep
    running, but phones no longer receive the effects this removes."""
    if event_type not in policies.EVENT_TYPES:
        raise HTTPException(status_code=404, detail="unknown event type")
    saved = await policies.save(session, event_type, body.allowedEffectTypes)
    # Phones in live events of this type get the filtered program now.
    affected = [eid for eid in await live.live_event_ids() if (e := await repo.get_event(session, eid)) and e.eventType == event_type]
    await live.program_changed(*affected)
    return saved


# --- Users -------------------------------------------------------------------

@app.post("/events/{event_id}/users", response_model=EventUser)
async def join_event(
    event_id: str,
    body: JoinRequest,
    session: AsyncSession = Depends(get_session),
    user: CurrentUser | None = Depends(optional_user),
) -> EventUser:
    """A phone joining the event (idempotent — rejoining keeps joinedAt and the
    location state, and updates userType only if one is given). Signing in is
    optional for fans: with a valid token the participant is linked to the account."""
    event = await _event_cached(session, event_id)
    prior = await repo.get_event_user(session, event_id, body.userId)
    now = _now()
    user_type = body.userType or (prior.user_type if prior else event.defaultUserType)
    await repo.upsert_event_user(
        session,
        {
            "event_id": event_id,
            "user_id": body.userId,
            "user_type": user_type,
            "joined_at": now,
            "source": prior.source if prior else "none",
            "confidence": prior.confidence if prior else "none",
            "updated_at": now,
            **({"account_id": user.account_id} if user else {}),
            **({"allowed_effect_types": list(dict.fromkeys(body.allowedEffectTypes))}
               if body.allowedEffectTypes is not None else {}),
            **{k: v for k, v in (("platform", body.platform), ("device_model", body.deviceModel),
                                 ("app_version", body.appVersion)) if v},
        },
        insert_only=("joined_at", "source", "confidence"),
    )
    row = await repo.get_event_user(session, event_id, body.userId)
    await session.refresh(row)
    return EventUser(
        userId=row.user_id,
        eventId=event_id,
        userType=row.user_type,
        zoneId=row.zone_id,
        source=row.source,
        joinedAt=row.joined_at,
        lastSeenAt=row.updated_at,
        allowedEffectTypes=row.allowed_effect_types,
    )


@app.get("/events/{event_id}/devices", response_model=DeviceList, dependencies=[Depends(require_admin)])
async def event_devices(event_id: str, session: AsyncSession = Depends(get_session)) -> DeviceList:
    """Every phone in the event: its CheerApp id, platform/model/app version, whether it's on
    the live channel and located now, its zone, and - if the fan signed in - their mobile and
    name. Connected phones first, then most recently seen."""
    await location_buffer.flush()  # admin view: include reports not yet written
    event = await _event_or_404(session, event_id)
    labels = {z.zoneId: z.label for z in event.zones}
    live_ids = await live.fan_user_ids(event_id)
    connected_total = await live.fan_count(event_id)
    located_since = _now() - LOCATION_ACTIVE_WINDOW
    devices = [
        DeviceInfo(
            userId=u.user_id, userType=u.user_type, platform=u.platform, deviceModel=u.device_model,
            appVersion=u.app_version, connected=u.user_id in live_ids,
            located=bool(u.located_at and u.located_at >= located_since),
            zoneId=u.zone_id, zoneLabel=labels.get(u.zone_id) if u.zone_id else None,
            source=u.source, confidence=u.confidence, inVenue=u.in_venue,
            joinedAt=u.joined_at, lastSeenAt=u.updated_at, allowedEffectTypes=u.allowed_effect_types,
            accountId=a.account_id if a else None, mobile=a.mobile_no if a else None, name=a.name if a else None,
        )
        for u, a in await repo.event_devices(session, event_id)
    ]
    devices.sort(key=lambda d: (not d.connected, -d.lastSeenAt.timestamp()))
    known = {d.userId for d in devices}
    unidentified = connected_total - len(live_ids & known)
    return DeviceList(devices=devices, unidentifiedConnections=max(0, unidentified))


@app.delete("/events/{event_id}/users/{user_id}", status_code=204)
async def leave_event(event_id: str, user_id: str, session: AsyncSession = Depends(get_session)) -> Response:
    """The fan left the event (Leave in the app, or the web page closed): forget the phone, so
    users / located / zone counts drop at once instead of after the location window. The
    random per-event userId is the only handle, as for location reports."""
    await location_buffer.forget(event_id, user_id)
    await repo.delete_event_user(session, event_id, user_id)
    return Response(status_code=204)


@app.post("/events/{event_id}/checkin", response_model=CheckinResponse)
async def checkin(event_id: str, body: CheckinRequest, session: AsyncSession = Depends(get_session)) -> CheckinResponse:
    zone_id = await repo.resolve_qr_token(session, event_id, body.qrToken)
    if not zone_id:
        raise HTTPException(status_code=404, detail="unrecognized QR token for this event")
    await live.count(f"checkins:{event_id}", zone_id)
    return CheckinResponse(zoneId=zone_id)


# Successful check-ins per event per zone, for the admin monitoring screen.
# Per-process and in-memory (resets on restart) — a monitoring signal, not an
# attendance record.


# --- Fan location ------------------------------------------------------------

def _venue_geo(event: Event) -> loc.VenueGeo:
    center = (event.venueLat, event.venueLng) if event.venueLat is not None and event.venueLng is not None else None
    return loc.VenueGeo(
        beacon_uuid=event.beaconUuid,
        center=center,
        radius_m=event.venueRadiusM,
        zones=tuple(
            loc.ZoneGeo(
                zone_id=z.zoneId,
                beacon_majors=tuple(z.beaconMajors),
                geofence=tuple(tuple(p) for p in z.geofence) if z.geofence else None,
                seats=tuple(
                    loc.SeatRange(r.section, r.rowFrom, r.rowTo, r.seatFrom, r.seatTo, r.gate) for r in z.seats
                ),
            )
            for z in event.zones
        ),
    )


@app.post("/events/{event_id}/location", response_model=LocationResult)
async def report_location(
    event_id: str, body: LocationReport, session: AsyncSession = Depends(get_session)
) -> LocationResult:
    """Fuses a user's seat / QR / beacon / GPS signals into one zone
    (app/location.py) and stores it on the user. The client should adopt the
    returned zoneId for effect scoping. Implicitly joins an unknown user with
    the event's default user type. The write is batched (app/location_buffer.py)."""
    event = await _event_cached(session, event_id)

    prior = location_buffer.prior(event_id, body.userId) or await repo.get_event_user(session, event_id, body.userId)
    qr_zone = prior.qr_zone_id if prior else None
    if body.qrToken:
        resolved = await repo.resolve_qr_token(session, event_id, body.qrToken)
        if resolved:
            qr_zone = resolved

    gps = loc.GpsFix(body.gps.lat, body.gps.lng, body.gps.accuracyM) if body.gps else None
    readings = [loc.BeaconReading(b.uuid, b.major, b.minor, b.rssi) for b in body.beacons]
    venue = _venue_geo(event)

    seat_zone = None if body.clearSeat else (prior.seat_zone_id if prior else None)
    seat_recognized = None
    if body.seat:
        s = body.seat
        resolved_seat = loc.seat_zone(venue, loc.Seat(s.section, s.row, s.seat, s.gate))
        seat_recognized = resolved_seat is not None
        seat_zone = resolved_seat  # an unrecognized new seat replaces (clears) the old one

    previous_beacon = prior.beacon_zone_id if prior else None
    result = loc.resolve(
        venue, qr_zone=qr_zone, readings=readings, gps=gps, previous_beacon_zone=previous_beacon, seat_zone_id=seat_zone
    )
    beacon_zone, _ = loc.beacon_zone(venue, readings, previous_beacon)

    now = _now()
    location_buffer.put(
        {
            "event_id": event_id,
            "user_id": body.userId,
            "user_type": prior.user_type if prior else event.defaultUserType,
            "joined_at": prior.joined_at if prior else now,
            "zone_id": result.zone_id,
            "source": result.source,
            "confidence": result.confidence,
            "in_venue": result.in_venue,
            "qr_zone_id": qr_zone,
            "beacon_zone_id": beacon_zone,
            "seat_zone_id": seat_zone,
            # Keep the last GPS fix if this report had none (e.g. a beacon-only tick).
            "lat": gps.lat if gps else (prior.lat if prior else None),
            "lng": gps.lng if gps else (prior.lng if prior else None),
            "accuracy_m": gps.accuracy_m if gps else (prior.accuracy_m if prior else None),
            "located_at": now,
            "updated_at": now,
        }
    )
    return LocationResult(
        zoneId=result.zone_id,
        source=result.source,
        confidence=result.confidence,
        inVenue=result.in_venue,
        seatRecognized=seat_recognized,
    )


@app.get("/events/{event_id}/crowd", response_model=Crowd, dependencies=[Depends(require_admin)])
async def get_crowd(event_id: str, session: AsyncSession = Depends(get_session)) -> Crowd:
    """Admin: where the crowd is right now — users per zone (by signal source),
    users per user type, and GPS points for the map. Location stats only count
    users who reported within LOCATION_ACTIVE_WINDOW."""
    await location_buffer.flush()  # admin view: include reports not yet written
    event = await _event_or_404(session, event_id)
    rows = await repo.active_located_users(session, event_id, _now() - LOCATION_ACTIVE_WINDOW)

    zones = []
    for z in event.zones:
        in_zone = [r for r in rows if r.zone_id == z.zoneId]
        zones.append(
            CrowdZone(zoneId=z.zoneId, label=z.label, devices=len(in_zone), bySource=dict(Counter(r.source for r in in_zone)))
        )
    return Crowd(
        eventId=event_id,
        activeWindowSec=int(LOCATION_ACTIVE_WINDOW.total_seconds()),
        totalDevices=len(rows),
        unassigned=sum(1 for r in rows if r.zone_id is None),
        outsideVenue=sum(1 for r in rows if r.in_venue is False),
        byUserType=await repo.users_by_type(session, event_id),
        allowByEffectType=await repo.users_allowing(session, event_id, policies.ALL_EFFECT_TYPES),
        zones=zones,
        points=[
            CrowdPoint(lat=r.lat, lng=r.lng, accuracyM=r.accuracy_m or 0, zoneId=r.zone_id, source=r.source)
            for r in rows
            if r.lat is not None and r.lng is not None
        ],
    )


# --- Live control channel -------------------------------------------------
# Convenience for operator overrides (go-live / delay / abort). Never the
# sync mechanism itself — see docs/ARCHITECTURE.md §4. Fan-out only, no
# per-connection state beyond membership in an event's room.

@app.websocket("/events/{event_id}/live")
async def live_control(
    websocket: WebSocket, event_id: str, role: str = Query("operator"), token: str | None = Query(None),
    userId: str | None = Query(None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
) -> None:
    # Fan clients connect with ?role=fan so the admin screen can show a live
    # "devices connected" count per event (EventSummary.connectedDevices).
    # Anything else is an operator, which can broadcast to every phone in the
    # room - admins only (?token=<access token>; browsers can't set headers here).
    if role != "fan" and await auth.admin_from_token(token) is None:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    room = live.join(event_id)
    room.connections.add(websocket)
    if role == "fan":
        room.fans.add(websocket)
        if userId:
            room.fan_users[websocket] = userId
        # Tell a (re)connecting phone the program version, so it re-downloads the program and
        # picks up whatever went out while it was disconnected (e.g. a Run now).
        await websocket.send_json({"type": "program_changed", "v": live.program_version(event_id)})
    try:
        while True:
            # Only an operator client is expected to send; fans just listen.
            # Any inbound message is broadcast verbatim to the room.
            message = await websocket.receive_json()
            if role != "fan":
                await live.send(event_id, message)
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass  # closed, dropped, or sent garbage
    finally:
        # However the connection ends, it stops counting as a connected device.
        live.leave(event_id, websocket)
