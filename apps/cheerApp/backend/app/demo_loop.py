"""Optional repeating demo shows, e.g. the heart demo every 10 minutes for App Review/testers.

    CHEERAPP_DEMO_LOOPS="heart_demo:play_red_heart:600"     # event:play:everySeconds[,...]

Runs start on the clock (every 600s -> hh:00, hh:10, ...). The loop keeps the next AHEAD runs
scheduled - so phones that joined have the play in their program well before it starts - and
deletes this loop's runs that ended long ago, so the program stays small. Runs it created are
marked by their schedule id prefix; plays scheduled by hand are never touched. Unset = off.
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app import repository as repo
from app.db import SessionLocal
from app.db_models import EventPlayORM
from app.models import EventPlay

log = logging.getLogger("cheerapp.demo_loop")
PREFIX = "sched_loop_"
AHEAD = 2
KEEP_PAST = timedelta(minutes=30)
TICK_SECONDS = 60


def parse(spec: str) -> list[tuple[str, str, int]]:
    loops = []
    for part in filter(None, (p.strip() for p in spec.split(","))):
        event_id, play_id, every = part.split(":")
        loops.append((event_id, play_id, max(60, int(every))))
    return loops


def next_starts(now: datetime, every: int, count: int) -> list[datetime]:
    epoch = int(now.timestamp())
    first = (epoch // every + 1) * every
    return [datetime.fromtimestamp(first + i * every, timezone.utc) for i in range(count)]


async def tick(event_id: str, play_id: str, every: int, now: datetime | None = None) -> int:
    """One pass: schedule missing upcoming runs, prune old ones. Returns runs added."""
    now = now or datetime.now(timezone.utc)
    async with SessionLocal() as session:
        if not await repo.get_event(session, event_id) or not await repo.get_play(session, play_id):
            return 0
        await session.execute(
            delete(EventPlayORM).where(
                EventPlayORM.event_id == event_id,
                EventPlayORM.schedule_id.startswith(PREFIX),
                EventPlayORM.start_at_utc < now - KEEP_PAST,
            )
        )
        await session.commit()
        existing = set(
            (await session.execute(
                select(EventPlayORM.start_at_utc).where(
                    EventPlayORM.event_id == event_id, EventPlayORM.play_id == play_id, EventPlayORM.start_at_utc > now
                )
            )).scalars()
        )
        added = 0
        for start in next_starts(now, every, AHEAD):
            if start in existing:
                continue
            await repo.schedule_play(
                session,
                EventPlay(scheduleId=f"{PREFIX}{secrets.token_hex(5)}", eventId=event_id, playId=play_id, startAtUtc=start),
                now,
            )
            added += 1
    if added:
        from app import live  # late import: live is independent, this just avoids import order games
        await live.program_changed(event_id)
    return added


async def run(spec: str) -> None:
    loops = parse(spec)
    log.info("demo loops: %s", loops)
    from app import live  # late import (see tick)

    while True:
        # With several API processes only one runs the loop (a Redis lease; always true without Redis).
        if not await live.leader("demo_loop", ttl=int(TICK_SECONDS * 3)):
            await asyncio.sleep(TICK_SECONDS)
            continue
        for event_id, play_id, every in loops:
            try:
                await tick(event_id, play_id, every)
            except Exception:  # keep looping; the API must not depend on this
                log.exception("demo loop %s/%s failed", event_id, play_id)
        await asyncio.sleep(TICK_SECONDS)


def start() -> asyncio.Task | None:
    spec = os.environ.get("CHEERAPP_DEMO_LOOPS", "").strip()
    return asyncio.create_task(run(spec)) if spec else None
