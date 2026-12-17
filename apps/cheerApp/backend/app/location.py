"""Fan location fusion: QR scan + BLE beacons + GPS -> one zone per device.

Pure functions, no I/O, so the rules are unit-testable (tests/test_location.py).
See docs/LOCATION_ID.md "Location fusion" for the rationale.

Priority, highest first:
  0. Seat — gate/section/row/seat the fan entered (or scanned from a seat QR),
     mapped to a zone via the zones' seat ranges. The fan told us exactly
     where they sit, and it's the only signal precise enough for per-seat
     effects, so it outranks everything (a fan who moves can edit it).
  1. Beacon — a fresh report whose strongest beacon maps to a zone. Continuous
     and automatic, so it tracks fans who move after scanning. Hysteresis keeps
     the previous beacon zone when the new winner is only marginally stronger
     (bodies make stadium RSSI noisy; flapping between zones is worse than
     lagging one report behind).
  2. QR — the zone from the last successful QR scan this session. Exact when
     scanned, but goes stale if the fan changes seats, hence below beacons.
  3. GPS — point-in-polygon against zone geofences. Phone GPS inside a bowl is
     ~5-30m, so it's a stand-level hint, never seat-level; confidence drops
     with the reported accuracy radius.
Nothing matched -> zone None (fan still gets whole-venue "ALL" cues).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

Source = Literal["seat", "beacon", "qr", "gps", "none"]
Confidence = Literal["high", "medium", "low", "none"]

BEACON_MIN_RSSI = -95  # weaker than this is noise, ignore
BEACON_SWITCH_MARGIN_DB = 4.0  # new beacon zone must beat the previous one by this much
BEACON_HIGH_MARGIN_DB = 6.0  # winner this far ahead of runner-up -> high confidence
GPS_GOOD_ACCURACY_M = 15.0
GPS_MAX_ACCURACY_M = 60.0  # worse than this, don't assign a zone from GPS at all


@dataclass(frozen=True)
class BeaconReading:
    uuid: str
    major: int
    minor: int | None
    rssi: float


@dataclass(frozen=True)
class GpsFix:
    lat: float
    lng: float
    accuracy_m: float


@dataclass(frozen=True)
class Seat:
    section: str
    row: str
    seat: str
    gate: str | None = None


@dataclass(frozen=True)
class SeatRange:
    """Seats belonging to a zone. Unset bounds match anything; gate is only
    checked when both the range and the fan's entry name one."""
    section: str
    row_from: str | None = None
    row_to: str | None = None
    seat_from: str | None = None
    seat_to: str | None = None
    gate: str | None = None


@dataclass(frozen=True)
class ZoneGeo:
    zone_id: str
    beacon_majors: tuple[int, ...] = ()
    geofence: tuple[tuple[float, float], ...] | None = None  # (lat, lng) ring
    seats: tuple[SeatRange, ...] = ()


@dataclass(frozen=True)
class VenueGeo:
    beacon_uuid: str | None
    zones: tuple[ZoneGeo, ...]
    center: tuple[float, float] | None = None  # (lat, lng)
    radius_m: float | None = None


@dataclass(frozen=True)
class Resolution:
    zone_id: str | None
    source: Source
    confidence: Confidence
    in_venue: bool | None  # None = unknown (no GPS / no venue geofence)


def beacon_zone(
    venue: VenueGeo, readings: list[BeaconReading], previous_beacon_zone: str | None
) -> tuple[str | None, Confidence]:
    """Strongest zone by mean RSSI of its beacons, with switch hysteresis."""
    if not venue.beacon_uuid or not readings:
        return None, "none"
    by_major = {m: z.zone_id for z in venue.zones for m in z.beacon_majors}
    per_zone: dict[str, list[float]] = {}
    for r in readings:
        if r.uuid.lower() != venue.beacon_uuid.lower() or r.rssi < BEACON_MIN_RSSI:
            continue
        zone = by_major.get(r.major)
        if zone:
            per_zone.setdefault(zone, []).append(r.rssi)
    if not per_zone:
        return None, "none"

    means = sorted(((sum(v) / len(v), z) for z, v in per_zone.items()), reverse=True)
    best_rssi, best = means[0]
    margin = best_rssi - means[1][0] if len(means) > 1 else math.inf

    if previous_beacon_zone and previous_beacon_zone != best and previous_beacon_zone in per_zone:
        prev_rssi = sum(per_zone[previous_beacon_zone]) / len(per_zone[previous_beacon_zone])
        if best_rssi - prev_rssi < BEACON_SWITCH_MARGIN_DB:
            return previous_beacon_zone, "medium"

    return best, "high" if margin >= BEACON_HIGH_MARGIN_DB else "medium"


def _norm(v: str) -> str:
    return v.strip().upper()


def _in_range(value: str, lo: str | None, hi: str | None) -> bool:
    """Numeric comparison when all parts are numbers ("5" in 1-10), else
    same-length lexical comparison so letter rows work ("C" in A-F, "BB" in
    AA-CC). A single bound means exact match."""
    if lo is None and hi is None:
        return True
    lo = lo if lo is not None else hi
    hi = hi if hi is not None else lo
    v, lo, hi = _norm(value), _norm(lo), _norm(hi)
    if v.isdigit() and lo.isdigit() and hi.isdigit():
        return int(lo) <= int(v) <= int(hi)
    if len(v) == len(lo) == len(hi):
        return lo <= v <= hi
    return v == lo == hi


def seat_zone(venue: VenueGeo, seat: Seat | None) -> str | None:
    if seat is None:
        return None
    for z in venue.zones:
        for r in z.seats:
            if _norm(r.section) != _norm(seat.section):
                continue
            if r.gate and seat.gate and _norm(r.gate) != _norm(seat.gate):
                continue
            if _in_range(seat.row, r.row_from, r.row_to) and _in_range(seat.seat, r.seat_from, r.seat_to):
                return z.zone_id
    return None


def point_in_polygon(lat: float, lng: float, ring: tuple[tuple[float, float], ...]) -> bool:
    """Ray casting on (lat, lng) treated as planar — fine at stadium scale."""
    inside = False
    n = len(ring)
    for i in range(n):
        y1, x1 = ring[i]
        y2, x2 = ring[(i + 1) % n]
        if (y1 > lat) != (y2 > lat):
            x_cross = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lng < x_cross:
                inside = not inside
    return inside


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def gps_zone(venue: VenueGeo, fix: GpsFix | None) -> tuple[str | None, Confidence, bool | None]:
    if fix is None:
        return None, "none", None
    in_venue = None
    if venue.center and venue.radius_m:
        in_venue = haversine_m(venue.center, (fix.lat, fix.lng)) <= venue.radius_m + fix.accuracy_m
    if fix.accuracy_m > GPS_MAX_ACCURACY_M:
        return None, "none", in_venue
    for z in venue.zones:
        if z.geofence and len(z.geofence) >= 3 and point_in_polygon(fix.lat, fix.lng, z.geofence):
            return z.zone_id, ("medium" if fix.accuracy_m <= GPS_GOOD_ACCURACY_M else "low"), True if in_venue is None else in_venue
    return None, "none", in_venue


def resolve(
    venue: VenueGeo,
    *,
    qr_zone: str | None,
    readings: list[BeaconReading],
    gps: GpsFix | None,
    previous_beacon_zone: str | None = None,
    seat_zone_id: str | None = None,
) -> Resolution:
    """seat_zone_id: zone already resolved from the fan's seat (seat_zone()),
    passed in so the caller can keep it sticky across reports."""
    b_zone, b_conf = beacon_zone(venue, readings, previous_beacon_zone)
    g_zone, g_conf, in_venue = gps_zone(venue, gps)
    if seat_zone_id:
        return Resolution(seat_zone_id, "seat", "high", in_venue)
    if b_zone:
        return Resolution(b_zone, "beacon", b_conf, True if in_venue is None else in_venue)
    if qr_zone:
        return Resolution(qr_zone, "qr", "high", in_venue)
    if g_zone:
        return Resolution(g_zone, "gps", g_conf, in_venue)
    return Resolution(None, "none", "none", in_venue)
