# CheerApp — Data model & Play format (schema v2)

Canonical JSON Schema for a play's actions: [`../shared/play.schema.json`](../shared/play.schema.json).
Server models: `backend/app/models.py`.

## Entities

```
Client ──1:N── Event ──N:M── Play ──1:N── Action
  │              │   (via EventPlay: one scheduled run, own startAtUtc)
  │              ├──1:N── Zone
  │              └──1:N── EventUser
  └──1:N── Play   (the client's play library)
```

| Entity | Key fields | Types |
|---|---|---|
| **Client** | `clientId`, `name`, `clientType` | `team` · `club` · `theater` · `stadium` |
| **Event** | `eventId`, `clientId`, `name`, `venue`, `eventType`, `defaultUserType`, `startTimeUtc`, `zones[]` (+ optional beacon/GPS fields, see `LOCATION_ID.md`) | eventType: `sports_game` · `concert` · `show` · `opera` |
| **Play** | `playId`, `clientId`, `name`, `description`, `assets[]`, `actions[]`, `updatedAt` | — |
| **Action** | `id`, `offsetMs`, `durationMs`, `type`, `params`, `zones` | `flash` · `screen_paint` · `photo` · `audio` · `video` |
| **EventPlay** (schedule) | `scheduleId`, `eventId`, `playId`, `startAtUtc` | — |
| **EventUser** | `eventId`, `userId`, `userType`, `joinedAt`, current zone/location | userType: `fans` · `supporters` · `public_crowd` |

- **A play is reusable and undated.** It has no start time of its own; an event
  schedules it (`POST /events/{id}/plays {playId, startAtUtc}`), and the same play
  can be scheduled in many events — or several times in one.
- **Plays are shared, not copied.** Editing a play (`PUT /plays/{id}`) changes every
  event that schedules it. So the backend rejects an edit whose action zones don't
  exist in *every* scheduling event, and refuses to delete a play that is still
  scheduled (409) — unschedule it first.
- **Users are anonymous per event.** `userId` is random per phone per event session
  (never an account or device id). The user type comes from the join link
  (`&userType=supporters`) or else the event's `defaultUserType`.

## What a phone downloads: the Program

`GET /events/{id}/program` returns every scheduled run, in start order, with the
full play inlined:

```json
{
  "eventId": "heart_demo",
  "plays": [
    {
      "scheduleId": "sched_e05d162491b1",
      "startAtUtc": "2026-12-17T19:07:26.639Z",
      "play": {
        "schemaVersion": "v2",
        "playId": "play_red_heart",
        "clientId": "client_demo_arena",
        "name": "Red Heart",
        "assets": [
          { "assetId": "img_logo", "type": "image", "url": "https://cdn.cheerapp.example/.../logo.png" }
        ],
        "actions": [
          { "id": "ready", "offsetMs": 0,    "durationMs": 800,  "type": "screen_paint", "params": { "hex": "#FFFFFF" }, "zones": ["ALL"] },
          { "id": "flash", "offsetMs": 5000, "durationMs": 3000, "type": "flash",        "params": { "frequencyHz": 4 }, "zones": ["r01-s01", "r01-s02"] },
          { "id": "logo",  "offsetMs": 9000, "durationMs": 4000, "type": "photo",        "params": { "assetId": "img_logo" }, "zones": ["ALL"] }
        ],
        "updatedAt": "2026-12-17T09:03:00Z"
      }
    }
  ]
}
```

Clients run one cue engine per scheduled run (fire time = run's `startAtUtc` +
action `offsetMs`), pre-fetch every play's assets before starting, and re-fetch the
program every 30s to pick up runs added, moved or removed, and plays edited
(a run is rebuilt when its `startAtUtc` or its play's `updatedAt` changes).
Assets are cached per play (`playId/assetId`), so two plays may reuse an asset id.

## Action params

- `flash` — `{ frequencyHz }`. Camera-torch strobe on Android/iOS, full-screen
  black/white strobe on the web (no torch API there — `ARCHITECTURE.md` §5).
- `screen_paint` — `{ hex }`. Solid full-screen fill.
- `photo` / `video` — `{ assetId }`, referencing the play's `assets[]` (asset type
  `image` / `video`).
- `audio` — `{ assetId, volume? }` (asset type `audio`).
- `zones` — zone ids, or the literal `"ALL"`. Out-of-scope actions are downloaded
  but never fire on that phone; the zone is checked at fire time, so a fan whose
  location changes mid-play picks up the new zone's actions.
- `offsetMs` is always relative: delaying a run only changes its `startAtUtc`.

## Versioning

Plays carry `schemaVersion: "v2"`. v1 had one dated **Show** per event (types
`color`/`image`); migration `b3d5f7a91c20` turned each event's show into a play of a
"Legacy client", scheduled at the show's old start time, renaming `color` →
`screen_paint` and `image` → `photo`. Clients ignore action types they don't know
rather than guessing.
