# CheerApp — Roadmap

## Phase 0 — Planning (this drop)

- Architecture, sync design, show format, location ID docs.
- Backend skeleton: Events/Shows/Zones models + `/time` endpoint contract.
- Web prototype of the Time Sync + Cue Engine (the highest-risk piece,
  validated first, cheapest platform to iterate on).
- Swift source prototypes mirroring the same design for iOS.

## Phase 1 — Web MVP

- Backend: real persistence — **done**, Postgres via SQLAlchemy + Alembic
  (`backend/app/db.py`, `db_models.py`, `repository.py`); see
  `backend/README.md` "Database". Show publish validates against
  `shared/play.schema.json` **and** cross-checks every cue's `assetId`
  actually exists in `show.assets` (`main.py`'s `publish_show`) — a
  dangling reference is caught at publish time, not discovered live at
  showtime. Still open: real asset upload + CDN — for now producers drop
  files into `backend/assets_store/`, served by a dev-only static mount
  (`main.py`'s `/assets`), not a production pipeline.
- Web client: join-by-link/QR flow, QR zone check-in — **done**
  (`web/src/main.js`, `apiClient.js`). Asset pre-fetch — **done**
  (`web/src/assetStore.js`): every asset is downloaded, sha256-verified,
  and (for video/audio) primed to a ready-to-play `<video>`/`<audio>`
  element before the CueEngine ever starts, so no cue depends on live
  network at fire time (docs/ARCHITECTURE.md §5) — not via a service
  worker as originally planned, a plain in-memory fetch+Blob store
  turned out sufficient for a single-session client. All five cue types
  (flash/color/image/video/audio) render for real now.
  A **"Tap to join the show" gate** blocks starting the engine (not the
  setup work before it) — required because Chrome/Safari refuse
  audio/video autoplay-with-sound without a prior user gesture; this
  wasn't anticipated in the original design and was only caught by
  testing in a real browser (a bare page load, no click, throws
  `NotAllowedError` on the first video/audio cue).
  "Bring to foreground" guard + Wake Lock — **done** (`web/src/wakeLock.js`,
  `CueEngine`'s `onVisibilityChange`). Language (English/Hebrew), user-
  settable default with RTL layout for Hebrew — **done** (`web/src/i18n.js`,
  see `web/README.md` "Language"); not an originally-planned Phase 1
  item, added on request.
- Admin console — **partly done** (`web/admin.html`, `web/src/admin.js`):
  monitors every event (derived status draft/scheduled/live/ended, latest
  show summary, live connected-device and zone check-in counters, 5s
  refresh) and creates new events with zones, minting each zone's QR token
  and showing its join link. Backed by `GET /events` and fan clients
  holding a `?role=fan` WebSocket. Still open: authoring/publishing a show
  from the UI (JSON + schema validation + timeline preview) and **auth** —
  the admin screen is unauthenticated, so don't expose it publicly yet.
- **Exit criterion**: an empty-venue (or living-room, 10+ phones)
  rehearsal measuring actual cross-device fire-time spread for a
  `flash`/`color` show, checked against the ~50ms target in
  `docs/SYNC_DESIGN.md` §4, before any live crowd use.

- **Data model v2** (done): Clients (team/club/theater/stadium) own Events
  (sports game/concert/show/opera) and a library of reusable Plays; events
  schedule plays as runs with their own start time, and a play can be shared
  across events. Actions: flash/screen_paint/photo/audio/video. Users are
  anonymous per-event participants typed fans/supporters/public crowd. Admin
  screen has Events/Plays/Clients tabs; web and Android run the whole program
  and re-fetch it every 30s. See `docs/PLAY_FORMAT.md`.

## Phase 2 — iOS native

- Real Xcode project (created in Xcode, this repo's `ios/` app is a
  useful reference for signing/scheme conventions but is a *separate*
  app — CheerApp ships as its own bundle id, not a RefPortal feature).
- Port `ios/Sources/*.swift` prototypes into the project: `AVCaptureDevice`
  torch control for true flash, `AVAudioEngine` sample-accurate audio,
  `CADisplayLink` fine-scheduling.
- Same backend, same `play.schema.json` — no server changes required to
  add this platform.

## Android — pulled forward (on request)

- Native Kotlin + Compose fan app in `android/` — **done** for the same
  scope as the web client: QR/deep-link join, clock sync, cue engine, all
  five cue types (flash uses the real camera LED), asset pre-fetch, presence,
  en/he. See `android/README.md` "Not yet" for remaining gaps.

## Fan location — pulled forward (on request)

- QR + BLE beacon + GPS fused server-side into one zone per device, admin
  crowd panel/map — **done** (`docs/LOCATION_ID.md` "Location fusion").
  Still open: on-site RSSI tuning with real beacons, iOS client support
  (CoreLocation beacon ranging), manual zone picker fallback.

## Phase 3 — Beacons + Android

- BLE beacons: software is in (see above); remaining work is one pilot
  venue's hardware install and RSSI tuning.
- Android: bring the app (built early, see above) to parity with whatever
  iOS adds in Phase 2 (e.g. sample-accurate audio).

## Phase 4 — Play authoring tools

- Visual timeline editor for producers.
- BPM/beat-aligned cue generation from an uploaded audio track.
- Rehearsal/simulation mode: preview a show against a simulated crowd of
  virtual clients with injected network jitter, to catch sync
  regressions before a live venue does.

## Explicitly out of scope for now

- Any action type beyond flash/screen_paint/photo/audio/video.
- Beacon-based zones before QR-only is proven live.
