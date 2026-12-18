"""Pydantic models for the CheerApp v2 contract.

Domain (docs/ARCHITECTURE.md "Data model"):

    Place 1──* Event                   (stadium / arena / concert hall + its seat map)
    Client 1──* Event *──* Play        (via EventPlay: a scheduled run of a play)
                  │         └──* Effect (flash / screen_paint / photo / audio / video)
                  ├──* Zone
                  └──* EventUser       (one anonymous participant per phone per event)

A Play is a reusable, undated list of Effects owned by a Client. An Event
schedules any number of Plays, each with its own start time (EventPlay), so
the same Play can be shared across events — or run twice in one. The JSON
shape of a Play is defined by ../../shared/play.schema.json (validated
explicitly on create/update in main.py); these models are the FastAPI view.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from pydantic import AliasChoices, BaseModel, Field, computed_field

ClientType = Literal["team", "club", "theater", "stadium"]
UserType = Literal["fans", "supporters", "public_crowd"]
EventType = Literal["sports_game", "concert", "show", "opera"]
EffectType = Literal["flash", "screen_paint", "photo", "audio", "video"]
AssetType = Literal["image", "video", "audio"]
PlaceType = Literal["stadium", "arena", "concert"]
ZoneGranularity = Literal["stand", "section", "row", "seat"]

# Effect types that reference a play asset via params.assetId.
ASSET_EFFECT_TYPES = {"photo", "video", "audio"}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- Client ------------------------------------------------------------------

class Client(BaseModel):
    """Whoever runs events: a team, club, theater or stadium."""
    clientId: str = Field(default_factory=lambda: _new_id("client"))
    name: str = Field(min_length=1, max_length=120)
    clientType: ClientType
    createdAt: datetime = Field(default_factory=_now)


# --- Place & its internal map --------------------------------------------------

_ID = r"^[A-Za-z0-9_-]{1,20}$"


class SeatRow(BaseModel):
    """One row of a section: its label as printed on tickets ("1", "A"), and its seats."""
    row: str = Field(min_length=1, max_length=10)
    seats: int = Field(ge=1, le=500)
    firstSeat: int = Field(default=1, ge=0)


class Section(BaseModel):
    """A block of seats. sectionId is the code printed on tickets - what a fan types in or
    scans - so zones generated from the map match fans' seat entries. x/y/angle place the
    block on the map (map units, 0-1000; seat pitch 10): (x, y) is the first seat of the
    front row, rows run away from the field/stage, rotated by angle degrees."""
    sectionId: str = Field(pattern=_ID)
    name: str = Field(default="", max_length=60)
    gate: str | None = Field(default=None, max_length=20)
    rows: list[SeatRow] = Field(min_length=1, max_length=200)
    x: float = 0
    y: float = 0
    angle: float = 0


class Stand(BaseModel):
    """A grandstand / tier / side of the hall, grouping sections."""
    standId: str = Field(pattern=_ID)
    name: str = Field(min_length=1, max_length=60)
    sections: list[Section] = Field(default_factory=list)


class Focal(BaseModel):
    """What the crowd faces, drawn on the map: the pitch, the court or the stage."""
    kind: Literal["pitch", "court", "stage"]
    x: float
    y: float
    w: float = Field(gt=0)
    h: float = Field(gt=0)


class PlaceLayout(BaseModel):
    stands: list[Stand] = Field(default_factory=list)
    focal: Focal | None = None


class Place(BaseModel):
    """A venue that hosts events, with its location and internal map (stands, sections,
    rows, seats). Plays target zones; an event's zones are generated from this map, so a
    play designed for a place lines up with its real seats."""
    placeId: str = Field(default_factory=lambda: _new_id("place"))
    name: str = Field(min_length=1, max_length=120)
    placeType: PlaceType
    address: str | None = Field(default=None, max_length=200)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    radiusM: float = Field(default=300, gt=0, le=5000)
    beaconUuid: str | None = None
    layout: PlaceLayout = Field(default_factory=PlaceLayout)
    createdAt: datetime = Field(default_factory=_now)


class PlaceSummary(BaseModel):
    placeId: str
    name: str
    placeType: PlaceType
    address: str | None
    lat: float
    lng: float
    standCount: int
    sectionCount: int
    seatCount: int
    eventCount: int


class SeatPoint(BaseModel):
    """One seat on the map, for drawing it and for designing plays across real seats."""
    standId: str
    sectionId: str
    row: str
    seat: str
    x: float
    y: float


class EventPlaceUpdate(BaseModel):
    placeId: str | None


class ZonesFromPlaceRequest(BaseModel):
    granularity: ZoneGranularity = "section"
    lang: Literal["en", "he"] = "en"  # language of the generated zone names


# --- Event & zones -----------------------------------------------------------

class SeatRange(BaseModel):
    """Ticketed seats that belong to a zone, for fans who enter (or scan) their
    gate/section/row/seat. Unset bounds match anything; rows may be numbers
    ("1"-"20") or letters ("A"-"F"); a single bound means exactly that value."""
    section: str = Field(min_length=1, max_length=20)
    gate: str | None = Field(default=None, max_length=20)
    rowFrom: str | None = Field(default=None, max_length=10)
    rowTo: str | None = Field(default=None, max_length=10)
    seatFrom: str | None = Field(default=None, max_length=10)
    seatTo: str | None = Field(default=None, max_length=10)


class Zone(BaseModel):
    zoneId: str
    label: str
    qrToken: str | None = None  # token printed on that zone's QR code
    # Location (docs/LOCATION_ID.md "Location fusion"): iBeacon `major` values of
    # the beacons installed in this zone, an optional GPS geofence ring, and the
    # ticketed seats it covers.
    beaconMajors: list[int] = Field(default_factory=list)
    geofence: list[tuple[float, float]] | None = None  # [(lat, lng), ...], >= 3 points
    seats: list[SeatRange] = Field(default_factory=list)


class Event(BaseModel):
    eventId: str = Field(default_factory=lambda: _new_id("event"))
    clientId: str
    eventType: EventType
    name: str
    venue: str
    startTimeUtc: datetime
    # User type a participant gets when their join link doesn't say
    # (?userType=supporters, e.g. a link handed out in the home end).
    defaultUserType: UserType = "public_crowd"
    zones: list[Zone] = Field(default_factory=list)
    createdAt: datetime = Field(default_factory=_now)
    # Location: the iBeacon proximity UUID every beacon at this venue broadcasts,
    # and an optional venue circle used for the "in venue" GPS check.
    beaconUuid: str | None = None
    venueLat: float | None = None
    venueLng: float | None = None
    venueRadiusM: float | None = None
    # The place hosting it: its map is where the zones come from (POST .../zones/from-place),
    # and its location fills venueLat/venueLng/venueRadiusM/beaconUuid when those are unset.
    placeId: str | None = None


# --- Play & effects ----------------------------------------------------------

class Asset(BaseModel):
    assetId: str
    type: AssetType
    url: str
    sha256: str | None = None


class Effect(BaseModel):
    id: str
    offsetMs: int = Field(ge=0)  # relative to the scheduled play's startAtUtc
    durationMs: int = Field(ge=0)
    type: EffectType
    params: dict
    zones: list[str] = Field(min_length=1)  # zone ids, or ["ALL"]
    # Optional text shown on the fan's screen while the effect runs ("Raise your phone!").
    hint: str | None = Field(default=None, max_length=140)


def _was(new: str, old: str) -> AliasChoices:
    """Accept a field under its old "action" name too (apps and scripts from before the rename)."""
    return AliasChoices(new, old)


class Play(BaseModel):
    """A reusable, undated list of effects. Shared by every event that schedules it:
    editing a play changes it everywhere it's scheduled."""
    schemaVersion: Literal["v2"] = "v2"
    playId: str = Field(default_factory=lambda: _new_id("play"))
    clientId: str
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    assets: list[Asset] = Field(default_factory=list)
    effects: list[Effect] = Field(default_factory=list, validation_alias=_was("effects", "actions"))
    createdAt: datetime = Field(default_factory=_now)
    updatedAt: datetime = Field(default_factory=_now)


    @computed_field  # type: ignore[prop-decorator]
    @property
    def actions(self) -> list[Effect]:
        """Deprecated copy of effects: app builds up to 2026121707 / Android 3.0 (1) read this name."""
        return self.effects


class PlaySummary(BaseModel):
    playId: str
    clientId: str
    name: str
    description: str | None
    effectCount: int
    assetCount: int
    durationMs: int
    effectTypes: list[str]
    usedByEvents: list[str]
    updatedAt: datetime


class ScheduleRequest(BaseModel):
    playId: str
    startAtUtc: datetime


class RunNowRequest(BaseModel):
    playId: str
    # Seconds between the tap and the play starting: phones are told immediately ("starts in 10
    # seconds") and need a moment to add it.
    leadSeconds: int = Field(default=10, ge=5, le=120)


class RunNowResult(BaseModel):
    scheduleId: str
    startAtUtc: datetime
    phonesNotified: int  # phones connected to the event's live channel right now


class QuickShowRequest(BaseModel):
    # Seconds until the play starts; null = only make sure the show exists (to share its link first).
    leadSeconds: int | None = Field(default=None, ge=5, le=120)


class QuickShowResult(BaseModel):
    eventId: str
    name: str
    created: bool  # this call made the show's event
    run: RunNowResult | None = None


class EventPlay(BaseModel):
    """One scheduled run of a play within an event."""
    scheduleId: str
    eventId: str
    playId: str
    startAtUtc: datetime


class ScheduledPlay(BaseModel):
    scheduleId: str
    startAtUtc: datetime
    play: Play


class Program(BaseModel):
    """Everything a fan client runs for an event: every scheduled play, in start order."""
    eventId: str
    plays: list[ScheduledPlay]


# --- Users -------------------------------------------------------------------

class JoinRequest(BaseModel):
    """A phone joining an event. userId is random per event session — never a
    hardware id or account (privacy rule in docs/LOCATION_ID.md)."""
    userId: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    userType: UserType | None = None  # None -> the event's defaultUserType
    # What the fan lets their phone do (app setting). None -> unchanged (every type on first join).
    allowedEffectTypes: list[EffectType] | None = Field(default=None, validation_alias=_was("allowedEffectTypes", "allowedActionTypes"))
    # The phone itself, for the admin's device list. Never a hardware id.
    platform: Literal["ios", "android", "web"] | None = None
    deviceModel: str | None = Field(default=None, max_length=60)
    appVersion: str | None = Field(default=None, max_length=30)


class EventUser(BaseModel):
    userId: str
    eventId: str
    userType: UserType
    zoneId: str | None
    source: str
    joinedAt: datetime
    lastSeenAt: datetime
    allowedEffectTypes: list[EffectType] | None = None  # None = every type


# --- Admin monitoring --------------------------------------------------------

class DeviceInfo(BaseModel):
    """One phone in an event, for the admin's device list (GET /events/{id}/devices)."""
    userId: str  # random per phone per event - the device's unique id in CheerApp
    userType: UserType
    platform: str | None = None
    deviceModel: str | None = None
    appVersion: str | None = None
    connected: bool  # on the live channel now ("Devices" count)
    located: bool  # sent a location in the last LOCATION_ACTIVE_WINDOW ("Located" count)
    zoneId: str | None = None
    zoneLabel: str | None = None
    source: str
    confidence: str
    inVenue: bool | None = None
    joinedAt: datetime
    lastSeenAt: datetime
    allowedEffectTypes: list[EffectType] | None = None
    # Only when the fan signed in (optional for fans).
    accountId: str | None = None
    mobile: str | None = None
    name: str | None = None


class DeviceList(BaseModel):
    devices: list[DeviceInfo]
    # Live connections from app versions that don't say which phone they are.
    unidentifiedConnections: int = 0


EventStatus = Literal["draft", "scheduled", "live", "ended"]


class EventSummary(BaseModel):
    """One row of the admin monitoring screen (GET /events).

    `status` is derived from the program: "draft" with no plays scheduled,
    "live" while any scheduled play is running, "ended" once the last one has
    finished, otherwise "scheduled".

    `connectedDevices` and `checkins` are live, per-process counters (reset
    when the API restarts); `users*` and `locatedDevices` come from the DB.
    """
    eventId: str
    name: str
    venue: str
    eventType: EventType
    clientId: str
    clientName: str
    startTimeUtc: datetime
    createdAt: datetime
    defaultUserType: UserType
    zoneCount: int
    placeId: str | None = None
    status: EventStatus
    playCount: int = 0
    effectCount: int = 0
    nextPlayName: str | None = None
    nextPlayStartAtUtc: datetime | None = None
    programStartAtUtc: datetime | None = None
    programEndAtUtc: datetime | None = None
    users: int = 0
    usersByType: dict[str, int] = Field(default_factory=dict)
    connectedDevices: int = 0
    checkins: int = 0
    checkinsByZone: dict[str, int] = Field(default_factory=dict)
    locatedDevices: int = 0  # users with a location report in the last LOCATION_ACTIVE_WINDOW


# --- Check-in, time ----------------------------------------------------------

class CheckinRequest(BaseModel):
    qrToken: str


class CheckinResponse(BaseModel):
    zoneId: str


class TimeResponse(BaseModel):
    """t1/t2 for the client's SNTP-style calc — see docs/SYNC_DESIGN.md §1.

    t1: server-clock timestamp when the request was received.
    t2: server-clock timestamp when the response was written.
    Both are epoch milliseconds, UTC.
    """
    t1: int
    t2: int


# --- Location ----------------------------------------------------------------

LocationSource = Literal["seat", "beacon", "qr", "gps", "none"]
LocationConfidence = Literal["high", "medium", "low", "none"]


class GpsReport(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracyM: float = Field(ge=0)


class BeaconReport(BaseModel):
    uuid: str
    major: int = Field(ge=0, le=65535)
    minor: int | None = Field(default=None, ge=0, le=65535)
    rssi: float


class SeatReport(BaseModel):
    """What the fan typed (or scanned from a seat QR). Only used to resolve a
    zone — never stored (docs/LOCATION_ID.md "Privacy")."""
    section: str = Field(min_length=1, max_length=20)
    row: str = Field(min_length=1, max_length=10)
    seat: str = Field(min_length=1, max_length=10)
    gate: str | None = Field(default=None, max_length=20)


class LocationReport(BaseModel):
    """Sent by a fan client every ~10-15s while in the event."""
    userId: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    qrToken: str | None = None
    gps: GpsReport | None = None
    beacons: list[BeaconReport] = Field(default_factory=list, max_length=64)
    seat: SeatReport | None = None
    clearSeat: bool = False  # fan removed their seat entry


class LocationResult(BaseModel):
    zoneId: str | None
    source: LocationSource
    confidence: LocationConfidence
    inVenue: bool | None
    seatRecognized: bool | None = None  # set when this report carried a seat: did it map to a zone?


class CrowdZone(BaseModel):
    zoneId: str
    label: str
    devices: int
    bySource: dict[str, int]


class CrowdPoint(BaseModel):
    """A GPS position for the admin map. Deliberately carries no user id."""
    lat: float
    lng: float
    accuracyM: float
    zoneId: str | None
    source: LocationSource


class Crowd(BaseModel):
    eventId: str
    activeWindowSec: int
    totalDevices: int
    unassigned: int
    outsideVenue: int
    byUserType: dict[str, int]
    # Joined phones whose fan allows each effect type (the rest switched it off in the app).
    allowByEffectType: dict[str, int] = Field(default_factory=dict)
    zones: list[CrowdZone]
    points: list[CrowdPoint]


# --- Event-type effect policy ------------------------------------------------

class EventTypePolicy(BaseModel):
    """Which effect types plays may use in this kind of event (e.g. opera: no flash or audio).
    Fans can switch off more on their own phone (JoinRequest.allowedEffectTypes)."""
    eventType: EventType
    allowedEffectTypes: list[EffectType]
    isDefault: bool = False  # true until an admin saves it


class EventTypePolicyUpdate(BaseModel):
    allowedEffectTypes: list[EffectType] = Field(validation_alias=_was("allowedEffectTypes", "allowedActionTypes"))
