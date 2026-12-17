# CheerApp — Architecture

## 1. Concept

A **Client** (team, club, theater, stadium) runs **Events** (sports game,
concert, show, opera) and keeps a library of reusable **Plays**. An event
schedules any number of plays, each at its own start time — the event's
**Program** — and the same play can be shared across events. A play is a
list of **Actions** (cues). Each action says "at time T, for duration D, do effect X" — optionally scoped
to one or more **Zones** of the venue (e.g. "north stand only" for a card
stunt, or `ALL` for a whole-house blackout). Every fan's phone has joined
the event, knows its own zone, has the full program pre-downloaded,
and knows its offset from a shared clock. When wall-clock time crosses a
cue's scheduled instant, every phone in scope fires the effect at (as
close to) the same instant.

There is no live per-cue network dependency during the show — cues are
**pre-authored and pre-fetched**, not streamed. The network is only
needed for: joining the event, downloading the show + assets ahead of
time, periodic clock resync, and an optional low-frequency "control"
channel for last-minute changes (delay the show, abort a cue, insert an
ad-hoc cue). This is deliberate: a stadium with 40,000 phones on 4G/5G is
a hostile, high-jitter network environment, and the sync must survive it.

## 2. Components

```
                      ┌────────────────────┐
                      │   Admin / Producer  │  manages Clients, the Play library,
                      │   console (web)     │  Events, and schedules Plays on Events
                      └──────────┬──────────┘
                                 │ REST
                                 ▼
┌───────────────────────────────────────────────────────┐
│                  CheerApp Backend (FastAPI)             │
│  - Clients / Events / Zones / Plays / Program / Users     │
│  - Asset storage (images/video/audio, CDN-fronted)        │
│  - /time endpoint (HTTPS round-trip time source)          │
│  - WS control channel per event (go-live, abort, delay)   │
│  - Zone check-in (QR scan / beacon report -> zone id)      │
└───────────────────────────────────────────────────────┘
        │ REST (fetch program)  │ WS (control)     │ REST (check-in)
        ▼                       ▼                   ▼
┌────────────────────────────────────────────────────────┐
│                     Client (per phone)                   │
│  1. Zone Identification  — scan QR or range BLE beacons   │
│  2. Program Sync         — download plays + assets, 30s │
│  3. Time Sync            — NTP-style offset vs. /time      │
│  4. Cue Engine           — schedules & fires cues in scope │
│  5. Effect Renderers     — torch / screen-color / image /  │
│                            video / audio                   │
└────────────────────────────────────────────────────────┘
```

Web and iOS share the same backend contract (`shared/play.schema.json`)
and the same *design* for the Cue Engine and Time Sync — see
`web/src/timeSync.js` / `web/src/cueEngine.js` and
`ios/Sources/TimeSyncService.swift` / `ios/Sources/CueEngine.swift`.
Keeping the algorithm identical across platforms is what makes "synced"
mean the same thing on every phone.

## 3. Data model

- **Client** — `team` / `club` / `theater` / `stadium`; owns events and plays.
- **Event** — one occurrence: client, `eventType` (`sports_game` / `concert` /
  `show` / `opera`), venue, start time, zones, `defaultUserType`.
- **Zone** — a venue subdivision: id, human label (e.g. "North Stand"), QR
  token, beacon majors, geofence, seat ranges (`LOCATION_ID.md`).
- **Play** — a reusable, undated list of actions plus the assets they use.
  Shared, not copied: editing it changes every event that schedules it.
- **EventPlay** — one scheduled run of a play in an event, with its own
  `startAtUtc`. An event's runs together are its **Program**.
- **Action** — `{ id, offsetMs, durationMs, type, params, zones }`; fire time
  is the run's `startAtUtc + offsetMs`. Types: `flash`, `screen_paint`,
  `photo`, `audio`, `video`.
- **EventUser** — an anonymous participant (random id per phone per event)
  with a user type: `fans` / `supporters` / `public_crowd`.

Full shape and rules: [`docs/PLAY_FORMAT.md`](PLAY_FORMAT.md), JSON Schema
[`shared/play.schema.json`](../shared/play.schema.json).

## 4. Why "pre-fetch the whole timeline" instead of "stream cues live"

Streaming a cue over the network at the instant it should fire adds that
network's latency and jitter (tens to thousands of ms on a congested
stadium cell) directly to the sync error. Pre-fetching the full show and
all its media, then scheduling locally against a synced clock, removes
the show-time network entirely from the critical path — the only thing
that has to be accurate at showtime is each phone's clock offset, which
is refreshed *before* the show and doesn't depend on network conditions
*during* it. The WS control channel still exists for operator overrides,
but it is a convenience, not the sync mechanism.

## 5. Cross-cutting concerns

- **Foreground requirement**: iOS suspends background apps and revokes
  torch access when backgrounded; mobile Safari throttles background
  tabs. The app must keep the screen on (`Idle Timer` disabled / Web
  Wake Lock API) and instruct users to keep it open and foregrounded for
  the show — this is a hard platform constraint, not a bug to fix later.
- **Web has no torch/flashlight API.** No browser exposes camera-torch
  control to web pages. On web, `flash` cues render as full-screen
  strobe (white/black) instead of the camera LED. iOS renders true torch
  strobe via `AVCaptureDevice`. This must be visible to producers when
  authoring a show (see `docs/PLAY_FORMAT.md`).
- **Asset pre-fetch**: video/image/audio for a show must be fully
  downloaded and decoded/primed *before* showtime — first-frame decode
  latency at cue time would silently desync playback, and a stadium
  network is exactly the environment a cue can't depend on live. Web:
  `web/src/assetStore.js` fetches+sha256-verifies every asset and
  primes video/audio elements up front (plain fetch+Blob, not a service
  worker — sufficient for a single-session client; a service worker
  would matter for repeat-visit caching across sessions, not attempted
  yet). iOS: local file cache, not yet built.
- **Autoplay requires a user gesture**: browsers refuse to autoplay
  audio/video with sound until the page has seen a user interaction —
  the web client gates starting the CueEngine on a "Tap to join" click
  for exactly this reason (`web/src/main.js`); a show that never
  requires a tap would have every video/audio cue silently fail to play
  with no error visible to anyone but the browser console.
- **Privacy**: QR/beacon check-in only ever yields a coarse zone id, not
  precise geolocation. No fine-grained location permission needed for
  QR; BLE ranging requires the OS Bluetooth/location permission prompt
  on both platforms — this is disclosed in-app before requesting it.

## 6. Roadmap pointer

See [`docs/ROADMAP.md`](ROADMAP.md) for phased delivery (Web MVP → iOS →
beacons + Android).

## Scale

A show never needs the network while it plays: phones download the program ahead of time and fire actions from their synced clock. Load comes from the phones keeping that program fresh. 50,000 phones refreshing every 30 seconds is about 1,700 requests per second.

- **Edge cache.** `GET /events/{id}/program` returns `Cache-Control: public, max-age=5, s-maxage=10, stale-while-revalidate=30` and an `ETag`. A conditional request gets a `304` reply when nothing changed. Cloudflare serves the response from its edge because of the cache rule "CheerApp show programs (edge cache)" on the refereex.com zone. The rule matches GET requests to `api-cheerapp.refereex.com` whose path starts with `/events/` and ends with `/program`. The origin sees about one request per edge location every 10 seconds, however many phones there are. An edited or newly scheduled play reaches phones within the refresh interval plus 10 seconds, so schedule plays at least a minute ahead.
- **Not cached:** `/time` (clock sync), event details, joins, location reports, and all admin calls.
- **Spread:** each phone refreshes after a random 30–40 seconds, so a crowd doesn't refresh in lockstep.
- **Still to do at stadium scale:**
  - queue and batch the join and location writes;
  - serve media from R2 behind Cloudflare;
  - run more API workers;
  - load-test with simulated phones.
