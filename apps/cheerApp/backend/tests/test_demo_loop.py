"""The optional repeating demo loop (app/demo_loop.py), against the local heart demo."""
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("CHEERAPP_ENV", "dev")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app import demo_loop, repository as repo  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.db_models import EventPlayORM  # noqa: E402
from app.main import app  # noqa: E402

EVENT, PLAY = "heart_demo", "play_red_heart"


def test_next_starts_on_the_clock():
    now = datetime(2026, 12, 17, 14, 3, 20, tzinfo=timezone.utc)
    assert demo_loop.next_starts(now, 600, 2) == [
        datetime(2026, 12, 17, 14, 10, tzinfo=timezone.utc),
        datetime(2026, 12, 17, 14, 20, tzinfo=timezone.utc),
    ]
    assert demo_loop.parse("heart_demo:play_red_heart:600, e:p:5") == [("heart_demo", "play_red_heart", 600), ("e", "p", 60)]


async def _loop_runs():
    async with SessionLocal() as s:
        return list((await s.execute(
            select(EventPlayORM.start_at_utc).where(EventPlayORM.event_id == EVENT, EventPlayORM.schedule_id.startswith(demo_loop.PREFIX))
            .order_by(EventPlayORM.start_at_utc))).scalars())


async def _clear():
    async with SessionLocal() as s:
        await s.execute(delete(EventPlayORM).where(EventPlayORM.event_id == EVENT, EventPlayORM.schedule_id.startswith(demo_loop.PREFIX)))
        await s.commit()


async def _have_demo():
    async with SessionLocal() as s:
        return bool(await repo.get_event(s, EVENT) and await repo.get_play(s, PLAY))


def test_tick_schedules_ahead_and_prunes():
    with TestClient(app) as c:
        if not c.portal.call(_have_demo):
            pytest.skip("heart demo not created locally")
        c.portal.call(_clear)
        try:
            t0 = datetime(2030, 1, 1, 12, 3, tzinfo=timezone.utc)
            assert c.portal.call(demo_loop.tick, EVENT, PLAY, 600, t0) == 2
            assert c.portal.call(demo_loop.tick, EVENT, PLAY, 600, t0) == 0  # idempotent
            # an hour later: old runs pruned, the next two scheduled
            t1 = t0 + timedelta(hours=1)
            c.portal.call(demo_loop.tick, EVENT, PLAY, 600, t1)
            runs = c.portal.call(_loop_runs)
            assert [r.replace(tzinfo=timezone.utc) if r.tzinfo is None else r for r in runs] == [
                datetime(2030, 1, 1, 13, 10, tzinfo=timezone.utc), datetime(2030, 1, 1, 13, 20, tzinfo=timezone.utc)]
        finally:
            c.portal.call(_clear)
