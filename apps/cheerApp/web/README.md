# CheerApp Web

Browser client for the Time Sync + Cue Engine described in
`../docs/SYNC_DESIGN.md`, now wired to the real backend for join/zone
check-in/program-fetch (see "Try it" below) — not just the standalone
two-cue demo this started as. Plain ES modules, no build step yet; that
will follow `rpPwa/`'s Vite-based conventions once this moves past
prototype, per `../docs/ROADMAP.md` Phase 1.

## Try it

```bash
# terminal 1
cd cheerApp/backend
docker compose up -d db && alembic upgrade head
uvicorn app.main:app --port 5100

# terminal 2 — any static file server
cd cheerApp/web && python3 serve.py 8080   # static server with no-cache headers (see serve.py)
```

Open the admin screen at `http://localhost:8080/admin.html`. Three tabs:
**Events** (monitor every event — status, program, users by type, devices —
refreshed every 5s; create events; an event's drawer schedules/unschedules
plays, shows live crowd location and every zone's join link, optionally with
a user type), **Plays** (the reusable play library — create/edit plays as
JSON, see `../docs/PLAY_FORMAT.md`) and **Clients**. Then open a join link:

```
http://localhost:8080/?event=<eventId>&qr=<qrToken>&userType=supporters
```

`qr` is optional — the QR token printed on a venue zone's physical
signage (`POST /events` returns each zone's `qrToken`); omit it to join
as zone `"ALL"` for testing. The page then: fetches the event, starts
clock sync, resolves your zone via `/checkin` if a QR token was given,
registers as a user (`userType` from the link, else the event default),
polls `/program` until a play is scheduled, downloads and primes every
asset the program's plays reference, then waits for a tap ("Tap to join the
show") before starting one `CueEngine` per scheduled run
(`src/programRunner.js`); the program is re-fetched every 30s — status text
tracks progress through each step. The tap is required, not cosmetic:
browsers refuse to autoplay audio/video with sound before a user
gesture, so without it every video/audio cue would silently fail to
play (see `docs/ARCHITECTURE.md` §5).

To try image/video/audio cues, drop a file into `../backend/assets_store/`
(dev-only static host — see `../backend/README.md` "Assets") and
reference it from a play's `assets[]`.

Open it in several tabs/devices at once (with different `qr` tokens) to
eyeball cross-device sync and per-zone cue scoping.

## Language (English / Hebrew)

The join-flow UI (status text, the join button, page title) is
bilingual — see `src/i18n.js`. Resolution order: `?lang=en|he` in the
URL (lets a join link force a language) → the user's saved default
(EN/עב buttons top-right, persisted to `localStorage`) → the browser's
own language → English. Hebrew also flips `<html dir>` to `rtl`, which
is what actually reflows the layout (status text alignment, the
switcher swapping sides) — see `applyLangToDocument()`'s comment for why
that one line does most of the work instead of per-element RTL CSS.

Only the flow authored in `main.js` is translated; lower-level
diagnostic errors from `timeSync.js`/`assetStore.js`/`apiClient.js`
(e.g. a sha256 mismatch) stay in English — see `i18n.js`'s header
comment for the reasoning.

## Files

- `src/timeSync.js` — SNTP-style offset estimation + periodic resync.
- `src/cueEngine.js` — two-stage cue scheduler + default effect renderers
  (flash-as-strobe, color, image, video/audio) + backgrounding handling.
- `src/apiClient.js` — thin fetch wrapper for the backend's REST contract.
- `src/assetStore.js` — pre-fetches, sha256-verifies, and primes every
  show asset before the CueEngine starts (docs/ARCHITECTURE.md §5).
- `src/wakeLock.js` — Screen Wake Lock for the show's duration.
- `src/i18n.js` — en/he strings + language detection/persistence/RTL.
- `admin.html` + `src/admin.js` — admin: monitor events, create events
  (incl. beacon/GPS location settings), live crowd-location panel + map.
- `sim.html` — crowd simulator: one tile per seat zone, each running the
  real CueEngine off one shared clock sync (e.g. `?event=heart_demo`).
- "My seat" panel (`index.html`, `main.js`): fan enters gate/section/row/seat,
  or a link carries `&section=&row=&seat=` (seat QR); sent with every report.
- `src/locationReporter.js` — reports seat + QR + GPS to `/location` every 15s and
  adopts the fused zone (no beacons: browsers can't scan BLE).
- `src/programRunner.js` — runs the program: one CueEngine per scheduled
  run, assets cached per play, reconciles on every 30s re-fetch.
- `src/main.js` — join flow: URL params → event → join as user → sync →
  checkin → program → asset pre-fetch → tap-to-join gate → ProgramRunner.

## Known gaps (tracked in `../docs/ROADMAP.md` Phase 1)

- **No real asset upload/CDN** — `backend/assets_store/` is a dev-only
  static host, not production infrastructure.
- **Admin screen has no auth** — don't expose `admin.html` publicly until
  auth lands. Plays are edited as JSON; there's no visual timeline editor yet.
- **Program changes take up to 30s to reach phones** — a run scheduled less
  than ~30s ahead may be missed by phones that already joined.
- **No per-device audio/video latency compensation** — cues fire via a
  plain `play()` at the synced instant; see `docs/SYNC_DESIGN.md` §5's
  "Current web implementation status" for what's still aspirational
  there (warm-up latency measurement, Web Audio API scheduling).
