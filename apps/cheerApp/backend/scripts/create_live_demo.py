"""A whole-venue demo show anyone can join with just the event ID (no seat needed).

Runs inside the API container (uses the app's repository directly, so no admin token):
    docker exec -i <api container> python - < scripts/create_live_demo.py <HH:MM Israel time>

    event  live_demo  "CheerApp Live Demo"
    play   play_live_demo — ~27s: white, colour sequence, torch strobe, red/white chase, green finale
Re-running schedules another run of the same play.
"""
import asyncio
import secrets
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import repository as repo
from app.db import SessionLocal
from app.models import Action, Client, Event, EventPlay, Play

CLIENT_ID, EVENT_ID, PLAY_ID = "client_demo_arena", "live_demo", "play_live_demo"


def actions() -> list[Action]:
    out, t = [], 0

    def paint(hex_, ms, gap=0):
        nonlocal t
        out.append(Action(id=f"a{len(out)}", offsetMs=t, durationMs=ms, type="screen_paint", params={"hex": hex_}, zones=["ALL"]))
        t += ms + gap

    paint("#FFFFFF", 1000, 500)
    for c in ("#E6002E", "#00C853", "#2962FF", "#FFD600", "#AA00FF"):
        paint(c, 2000)
    out.append(Action(id=f"a{len(out)}", offsetMs=t, durationMs=4000, type="flash", params={"frequencyHz": 4}, zones=["ALL"]))
    t += 4500
    for i in range(8):
        paint("#E6002E" if i % 2 == 0 else "#FFFFFF", 500)
    t += 500
    paint("#00C853", 4000, 500)
    paint("#FFFFFF", 1000)
    return out


async def main(hhmm: str) -> None:
    il = ZoneInfo("Asia/Jerusalem")
    h, m = map(int, hhmm.split(":"))
    start = datetime.now(il).replace(hour=h, minute=m, second=0, microsecond=0)
    if start < datetime.now(il):
        start += timedelta(days=1)
    async with SessionLocal() as s:
        if not await repo.get_client(s, CLIENT_ID):
            await repo.put_client(s, Client(clientId=CLIENT_ID, name="Demo Arena", clientType="stadium"))
        await repo.put_play(s, Play(playId=PLAY_ID, clientId=CLIENT_ID, name="Live Demo",
                                    description="Whole-venue colours, strobe and chase", actions=actions()))
        if not await repo.get_event(s, EVENT_ID):
            await repo.put_event(s, Event(eventId=EVENT_ID, clientId=CLIENT_ID, eventType="concert", name="CheerApp Live Demo",
                                          venue="Anywhere", startTimeUtc=start.astimezone(timezone.utc)))
        await repo.schedule_play(s, EventPlay(scheduleId=f"sched_{secrets.token_hex(6)}", eventId=EVENT_ID, playId=PLAY_ID,
                                              startAtUtc=start.astimezone(timezone.utc)), datetime.now(timezone.utc))
    print(f"scheduled {PLAY_ID} in {EVENT_ID} at {start:%Y-%m-%d %H:%M} Israel time")


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "17:05"))
