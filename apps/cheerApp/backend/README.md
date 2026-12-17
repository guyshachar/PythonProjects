# CheerApp Backend

Standalone FastAPI service, Postgres-backed. Deliberately independent of
this monorepo's other apps (`refPortal/`, `scoutCut/`) — no shared
tenancy, auth, or domain code; each app here is its own deployable.

## Endpoints (v1 contract)

| Method | Path | Purpose |
|---|---|---|
| GET | `/time` | High-res server timestamp for client-side SNTP-style offset calc (`docs/SYNC_DESIGN.md`) |
| POST / GET | `/clients`, `/clients/{clientId}` | Clients: `team` / `club` / `theater` / `stadium` |
| POST | `/plays` | Create a Play in a client's library (validated against `shared/play.schema.json`) |
| GET | `/plays[?clientId=]` | Play library summaries (action count/types, length, events using it) |
| GET / PUT / DELETE | `/plays/{playId}` | Fetch / edit (affects every event scheduling it; zones must exist in all of them) / delete (409 while scheduled) |
| GET | `/events` | Admin list: every Event with client, type, derived status, program summary (plays, next play), users by type, live counters |
| POST | `/events` | Create an Event: `clientId`, `eventType`, `defaultUserType`, zones (zones without a `qrToken` get one minted) |
| GET | `/events/{eventId}` | Fetch an Event (venue, zones, start time) |
| POST | `/events/{eventId}/plays` | Schedule a play: `{playId, startAtUtc}` → a run with its own `scheduleId` |
| DELETE | `/events/{eventId}/plays/{scheduleId}` | Unschedule one run |
| GET | `/events/{eventId}/program` | Every scheduled run with its full play (actions + assets) — what phones download |
| POST | `/events/{eventId}/users` | Join as a participant: `{userId, userType?}` (idempotent; type defaults to the event's) |
| POST | `/events/{eventId}/checkin` | Client reports a scanned QR token -> resolved zone id |
| WS | `/events/{eventId}/live` | Control channel: go-live / delay / abort broadcasts. Fans connect with `?role=fan` (counted as connected devices) |
| POST | `/events/{eventId}/location` | Fan reports QR/beacon/GPS signals → fused zone (`app/location.py`, `docs/LOCATION_ID.md`) |
| GET | `/events/{eventId}/crowd` | Admin: live devices per zone by signal source + anonymous GPS points |
| GET | `/assets/{filename}` | Static file host — see "Assets" below |

## Status

Clients, events, zones, plays, schedules and users are persisted to
Postgres (`app/db.py`, `app/db_models.py`, `app/repository.py`); schema is
managed by Alembic (`alembic/`). The data model is described in
`../docs/PLAY_FORMAT.md`. Still missing: auth and real asset upload/CDN —
both tracked in `../docs/ROADMAP.md` Phase 1.

Creating or editing a play also cross-checks that every action's `assetId`
(photo/video/audio) exists in the play's `assets[]` — JSON Schema can't
express that as a cross-array reference, so `main.py` checks it in Python
and 422s on a dangling reference. Catching this at publish time
rather than live matters because the whole point of `assetStore.js`'s
client-side pre-fetch is that a cue's asset is guaranteed resolvable
before showtime.

## Assets

`app.mount("/assets", ...)` in `main.py` serves `assets_store/` as a
plain static directory — a stand-in for a real CDN so `Play.assets[].url`
points at something real during local dev/testing. It is **not** the
production asset pipeline: there's no upload endpoint, no auth, and
nothing in `assets_store/` is committed (see its `.gitignore`) — a
producer (or you, testing) drops a file in by hand and references it by
filename: `http://localhost:5100/assets/<filename>`.

`GET /events`'s `connectedDevices` (open `?role=fan` sockets) and
`checkins` (successful `/checkin` calls) are per-process, in-memory
counters: monitoring signals that reset on restart, not attendance
records.

The WS control channel (`/events/{eventId}/live`) is intentionally
**not** persisted — it's a live fan-out convenience for operator
overrides, not the sync mechanism (`docs/ARCHITECTURE.md` §4), so
in-memory per-process room state is the right amount of durability.

## Demo: red heart

`python scripts/create_heart_demo.py [--start-in 60]` creates the "Demo Arena"
client, the reusable "Red Heart" play, and `heart_demo`, a 10 rows × 10 seats
section with one zone + QR per seat; each run schedules another run of the play
that paints a red heart (heartbeats, then held red on a white frame, then a
sparkle). Each seat zone also has a seat range, so fans can type Section A /
Row 1–10 / Seat 1–10 under "My seat" instead of scanning. Re-run to schedule another run. Watch all 100 seats at once on
`web/sim.html?event=heart_demo`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests
```

## Run locally

```bash
cd cheerApp/backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

docker compose up -d db          # Postgres on localhost:5433
alembic upgrade head              # create the schema

uvicorn app.main:app --reload --port 5100
```

Point `CHEERAPP_DATABASE_URL` at a different Postgres (env-var, see
`app/config.py`) to use something other than the bundled
`docker-compose.yml` instance — e.g. in CI or against a shared dev DB.

## Database

Schema changes go through Alembic, not `Base.metadata.create_all`:

```bash
# after changing app/db_models.py
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
```

Always read an autogenerated revision before applying it — Alembic
doesn't reliably detect every kind of change (column type tweaks,
renames) on its own.

## Production deployment

The API runs at **https://api-cheerapp.refereex.com** on the shared RefereeX EC2 host (ssh alias `ec2-guy`, Docker Swarm). It runs as the stack `cheerapp_prod_stack`:
- `api`: this image, which runs `alembic upgrade head` on start;
- `db`: Postgres 16 with a named volume.

Both have a 512 MB memory limit. No host ports are published. The shared Cloudflare tunnel (`refereexshared_stack_cloudflared`, on `refereex_shared_net`) routes the hostname to `http://cheerapp_prod_stack_api:5100`.

To deploy, run from `cheerApp/`:

    ./deploy.sh

The script builds a linux/arm64 image from `backend/Dockerfile` and copies it to the host over ssh (no registry, so it's never published). Then it runs `docker stack deploy` with `backend/docker-compose.prod.yml`.

The database password is generated on the first deploy into `~/cheerApp/cheerapp.env` on the host, and it is never committed.

Notes:
- **Bot protection:** Cloudflare blocks the default `Python-urllib` user agent. Scripts must send their own (`scripts/create_heart_demo.py` does).
- **One-time setup:** the tunnel route and the `api-cheerapp` DNS record were set up once. They don't need redoing per deploy.

## Sign-in

Sign-in works the same way as in ClassX and RefPortal; the code is in `app/auth.py`.

**Admin accounts.** Creating, editing and deleting clients, events and plays, the event list, crowd data, and account management all require an admin account. The admin screen shows a sign-in page first.

**Fans.** Fans don't need to sign in. Joining an event, the program, location and check-in stay open. A signed-in fan's participation is linked to their account.

**Two ways to sign in:**
1. **WhatsApp pairing.** `POST /auth/pairing/start` returns a wa.me link to the shared RefereeX bot, with the message `pair_client_cheerapp_<client>_<session>!!<env>cheerapp!!` pre-filled.
   - The bot's webhook goes to RefPortal production. RefPortal forwards it to `https://api[-<env>]-<app>.refereex.com/meta/incomingWebhook`.
   - The address comes from a naming convention, so new apps need no RefPortal change. Exceptions go in RefPortal's config `siblingPairingTargets`.
   - The app polls `POST /auth/pairing/poll` until the tokens arrive.
2. **Code on WhatsApp.** `POST /auth/otp/request` sends a 6-digit code using the `login_otp_app` template. `POST /auth/otp/verify` exchanges the code for tokens.

**Tokens.** Access tokens last 24 hours and refresh tokens 30 days (`POST /auth/refresh`). Signing in again or signing out (`POST /auth/logout`) revokes the device's older tokens immediately.

**Admins.** `CHEERAPP_BOOTSTRAP_ADMINS` makes accounts admins at startup. More admins can be added from the admin screen's Admins tab (`PUT /accounts`).

**Settings.** See the header of `app/auth.py`. In production, `~/cheerApp/cheerapp.env` on the host holds:
- `CHEERAPP_JWT_SECRET`, which is generated automatically;
- `CHEERAPP_META_BOT_MOBILE` and `CHEERAPP_META_APP_SECRET`, needed for WhatsApp pairing;
- `CHEERAPP_META_ACCESS_TOKEN` and `CHEERAPP_META_PHONE_NUMBER_ID`, needed to send codes.

These are the same WhatsApp values ClassX uses (AWS secret `classx/meta-credentials`). Redeploy after changing them.
