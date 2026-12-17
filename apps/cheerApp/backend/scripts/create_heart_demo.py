"""Create the "red heart" demo on the v2 model:

    client  "Demo Arena" (stadium)
    play    "Red Heart"  — reusable; actions paint a heart on a 10x10 seat block
    event   heart_demo   — a sports game whose zones are the 100 seats r01-s01..r10-s10,
                           scheduling the play

    python scripts/create_heart_demo.py                # play starts in 60s
    python scripts/create_heart_demo.py --start-in 300 --api http://localhost:5100

Re-running schedules another run of the same play (the earlier runs stay in the
program), so it can be replayed. Because the play is shared, any other event
with the same r01-s01.. seat zones can schedule it too. Watch it with
web/sim.html?event=heart_demo (all 100 seats on one screen), or hand out the
per-seat join links from the admin screen.

Play timeline (offsets from the scheduled start):
   0.0s  whole section white "ready" flash
   2.0s  3 heartbeats: heart seats red 600ms, dark 400ms
   5.0s  heart held red, every other seat white, 8s
  13.0s  heart seats strobe 4Hz for 2s
"""
from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CLIENT_ID = "client_demo_arena"
PLAY_ID = "play_red_heart"
EVENT_ID = "heart_demo"
SECTION = "A"
ROWS = SEATS = 10

# 10x10, row 1 at the top (the row nearest the pitch is row 1 = top of the image
# as seen from the opposite stand). X = red pixel.
HEART = [
    "..........",
    ".XXX..XXX.",
    "XXXXXXXXXX",
    "XXXXXXXXXX",
    "XXXXXXXXXX",
    ".XXXXXXXX.",
    "..XXXXXX..",
    "...XXXX...",
    "....XX....",
    "..........",
]

RED = "#E6002E"
WHITE = "#FFFFFF"


def seat_id(row: int, seat: int) -> str:
    return f"r{row:02d}-s{seat:02d}"


def call(api: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(
        api + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        # Explicit User-Agent: Cloudflare (prod) blocks the default "Python-urllib/x".
        headers={"Content-Type": "application/json", "User-Agent": "cheerapp-demo-script/1.0"},
    )
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.load(res)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def ensure(api: str, path: str, body: dict, label: str) -> None:
    """Create the resource unless it already exists (GET 200)."""
    status, _ = call(api, "GET", f"{path}/{body[next(k for k in body if k.endswith('Id'))]}")
    if status == 200:
        return
    status, resp = call(api, "POST", path, body)
    if status != 201:
        raise SystemExit(f"create {label} failed: {status} {resp}")
    print(f"created {label}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:5100")
    ap.add_argument("--start-in", type=int, default=60, help="seconds until the play starts")
    args = ap.parse_args()

    all_seats = [seat_id(r, s) for r in range(1, ROWS + 1) for s in range(1, SEATS + 1)]
    heart = [seat_id(r + 1, s + 1) for r in range(ROWS) for s in range(SEATS) if HEART[r][s] == "X"]
    rest = [z for z in all_seats if z not in heart]

    ensure(args.api, "/clients", {"clientId": CLIENT_ID, "name": "Demo Arena", "clientType": "stadium"}, "client Demo Arena")

    actions = [{"id": "ready", "offsetMs": 0, "durationMs": 800, "type": "screen_paint", "params": {"hex": WHITE}, "zones": ["ALL"]}]
    for i in range(3):
        actions.append({"id": f"beat{i + 1}", "offsetMs": 2000 + i * 1000, "durationMs": 600, "type": "screen_paint", "params": {"hex": RED}, "zones": heart})
    actions += [
        {"id": "heart", "offsetMs": 5000, "durationMs": 8000, "type": "screen_paint", "params": {"hex": RED}, "zones": heart},
        {"id": "frame", "offsetMs": 5000, "durationMs": 8000, "type": "screen_paint", "params": {"hex": WHITE}, "zones": rest},
        {"id": "sparkle", "offsetMs": 13000, "durationMs": 2000, "type": "flash", "params": {"frequencyHz": 4}, "zones": heart},
    ]
    play = {
        "playId": PLAY_ID,
        "clientId": CLIENT_ID,
        "name": "Red Heart",
        "description": "Heartbeats, then a red heart on a white frame, then a sparkle. Needs seat zones r01-s01..r10-s10.",
        "actions": actions,
    }
    status, _ = call(args.api, "GET", f"/plays/{PLAY_ID}")
    status, resp = call(args.api, "PUT" if status == 200 else "POST", f"/plays/{PLAY_ID}" if status == 200 else "/plays", play)
    if status not in (200, 201):
        raise SystemExit(f"save play failed: {status} {resp}")

    status, _ = call(args.api, "GET", f"/events/{EVENT_ID}")
    if status == 404:
        now = datetime.now(timezone.utc)
        event = {
            "eventId": EVENT_ID,
            "clientId": CLIENT_ID,
            "eventType": "sports_game",
            "name": "Red Heart Demo",
            "venue": "Demo section A — 10 rows × 10 seats",
            "startTimeUtc": (now + timedelta(days=1)).isoformat(),
            "defaultUserType": "fans",
            # One zone per seat. Fans land in it by scanning that seat's QR, or by
            # typing Section A / Row r / Seat s under "My seat". qrToken omitted:
            # the backend mints one per seat.
            "zones": [
                {
                    "zoneId": seat_id(r, s),
                    "label": f"Row {r} · Seat {s}",
                    "seats": [{"section": SECTION, "rowFrom": str(r), "seatFrom": str(s)}],
                }
                for r in range(1, ROWS + 1)
                for s in range(1, SEATS + 1)
            ],
        }
        status, body = call(args.api, "POST", "/events", event)
        if status != 201:
            raise SystemExit(f"create event failed: {status} {body}")
        print(f"created event {EVENT_ID} with {len(all_seats)} seat zones")

    start = datetime.now(timezone.utc) + timedelta(seconds=args.start_in)
    status, body = call(args.api, "POST", f"/events/{EVENT_ID}/plays", {"playId": PLAY_ID, "startAtUtc": start.isoformat()})
    if status != 201:
        raise SystemExit(f"schedule failed: {status} {body}")

    print(f"scheduled play {PLAY_ID} ({body['scheduleId']}): {len(heart)} heart seats, starts {start:%H:%M:%S} UTC (in {args.start_in}s)")
    print("\n".join(HEART).replace(".", "·").replace("X", "♥"))


if __name__ == "__main__":
    main()
