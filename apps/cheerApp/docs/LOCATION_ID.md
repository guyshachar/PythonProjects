# CheerApp — Location / Zone Identification

Each phone needs to know which **Zone** of the venue it's in, so the Cue
Engine can filter cues scoped to a subset of the crowd (card-stunt style
effects) versus `ALL` (whole-venue effects, which need no zone at all).

## Options

### QR code (v1, MVP)

A printed QR code per zone (section entrance, seat-back, or on a large
static banner visible from the section) encodes a signed zone token
(`zoneId` + short HMAC so a photographed/shared code can't be used to
spoof a different venue's event). User scans once on joining the show;
result is cached locally for the event's duration.

- **Pros**: zero venue hardware, zero ongoing cost, works day one,
  no OS permission beyond camera (already implicitly granted for a QR
  scan UI), trivially testable.
- **Cons**: manual step, wrong-code risk if fans move seats, needs
  physical signage the venue must print and place.
- **Fallback within QR**: a manual zone picker (list/map tap) for anyone
  who can't scan (camera issue, seat has no visible code).

### BLE beacons (Phase 3+)

Fixed iBeacon/Eddystone beacons per zone broadcast `UUID + major(zone) +
minor(subzone)`. App ranges continuously, assigns zone by strongest
non-flickering signal (hysteresis window to avoid rapid reassignment at
zone boundaries).

- **Pros**: automatic, no user action, works without line-of-sight to a
  printed code, can support finer-grained sub-zones.
- **Cons**: venue must purchase/install/maintain beacon hardware; iOS
  requires Core Location + Bluetooth permission (a heavier ask than
  camera-for-QR); RSSI-based zone assignment is noisy in a packed
  stadium (bodies attenuate BLE) and needs real on-site tuning.
- Explicitly **not** in the v1/MVP scope — it's a hardware-dependent
  venue integration, tracked for Phase 3 in `docs/ROADMAP.md` once the
  core sync/cue product is proven with QR alone.

## Decision for v1

QR-only, with a manual picker fallback. This keeps the MVP deployable at
any venue with nothing more than printed signage, and keeps zone
assignment fully decoupled from the sync engine — `docs/SYNC_DESIGN.md`
doesn't care how a zone id was obtained, only that the client has one (or
`ALL`-only shows, which need no zone identification at all and are the
simplest possible v1 demo: a single-section flash-mob effect with no
per-zone scoping).

## Location fusion (implemented, on request — Dec 2026)

Beacons were pulled forward from Phase 3: every fan client now reports all
the signals it has, and the backend fuses them into **one zone per device**
(`backend/app/location.py`, tested in `backend/tests/test_location.py`).

| Signal | Web | Android | Precision | Notes |
|---|---|---|---|---|
| Seat entry (gate/section/row/seat) | ✅ "My seat" | ✅ "My seat" | exact seat | typed, or from a seat QR/link (`?event=…&gate=&section=&row=&seat=`); mapped to a zone by the zones' seat ranges |
| QR scan | ✅ | ✅ | exact zone (even per-seat) | sticky for the session; stale if the fan moves |
| BLE beacon (iBeacon) | ❌ no browser API | ✅ | zone / sub-zone | needs venue hardware; RSSI noisy in a crowd |
| GPS | ✅ | ✅ | ~5–30 m in a bowl | stand-level hint only, never seat-level |

**Priority**: entered seat > fresh beacon > last QR scan > GPS geofence > none (whole-venue
cues only). Beacon zone = highest mean RSSI over the last 10s window, with a
4 dB switch hysteresis so fans on a boundary don't flap between zones. GPS
confidence is `medium` at ≤15 m accuracy, `low` up to 60 m, ignored beyond.

**Config per event** (admin "New event" → Location settings, or the API):
`beaconUuid` (one proximity UUID for the venue), per-zone `beaconMajors`,
per-zone `geofence` polygon (`[[lat,lng],…]`), per-zone `seats` ranges
(`{section, gate?, rowFrom?, rowTo?, seatFrom?, seatTo?}`; numeric or
letter rows; admin form syntax `[gate/]section:rows:seats`), and an optional venue
centre + radius for the "inside the venue" flag.

**Flow**: clients `POST /events/{id}/location` every 10s (Android) / 15s
(web) with `{deviceId, qrToken?, gps?, beacons[]}` and adopt the returned
`zoneId`. Cue engines check zone scope **at fire time**, so a fan who moves
gets the new zone's cues. Admin `GET /events/{id}/crowd` → per-zone counts by
source + an SVG map of GPS points (no map tiles, so no third party sees the
crowd).

**Per-seat effects** (pixel art like the heart demo,
`backend/scripts/create_heart_demo.py`) need a zone per seat. Seat entry
and per-seat QR codes give seat precision; beacons and GPS can't. Because
a fan has exactly one zone, a show mixing seat-level and stand-level zones
would need hierarchical zones (a fan in seat r3-s7 *and* stand North) —
not built yet. Third-party **ticket barcodes** aren't readable either: their
formats belong to the ticketing vendor, so "scan" here means a CheerApp seat
QR/link, not the ticket itself.

## Privacy

A zone id is coarse (typically 100s–1000s of people per zone) and is
never combined with any other identity — CheerApp does not require login
for the crowd-facing app; a join is anonymous per-device. This should stay
true through all phases: beacon ranging in Phase 3 must not be paired
with any persistent user identifier beyond the current show session.

As implemented: `deviceId` is random per join (sessionStorage on web,
in-memory on Android), an entered seat is used only to look up a zone and is
never stored (only the zone it maps to), only the latest fused position is stored
(`device_locations`, one row per device, overwritten), rows are deleted 24h
after their last update, and the admin map's points carry no device id.
