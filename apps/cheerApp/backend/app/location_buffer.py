"""Write-behind for location reports.

At stadium scale every phone reporting its location is the heaviest load: one database
upsert per report. Reports are instead kept here (latest per phone) and written in one bulk
upsert about every second. The location endpoint reads a phone's prior state from here first,
so a report that arrives before the flush still sees the previous one.

Admin views (device list, crowd map, counts) read the database, so they lag by up to a
flush interval - invisible next to the reporting interval.
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal
from app.db_models import EventUserORM

log = logging.getLogger("cheerapp.location")

FLUSH_SECONDS = 1.0
# Written on insert only - a report must not overwrite how/when the phone joined.
INSERT_ONLY = ("joined_at", "user_type")

_pending: dict[tuple[str, str], dict] = {}
_lock = asyncio.Lock()
_task: asyncio.Task | None = None


def put(values: dict) -> None:
    _pending[(values["event_id"], values["user_id"])] = values


def prior(event_id: str, user_id: str) -> SimpleNamespace | None:
    """The latest not-yet-written report for this phone, shaped like an EventUserORM row."""
    v = _pending.get((event_id, user_id))
    return SimpleNamespace(**v) if v else None


async def forget(event_id: str, user_id: str) -> None:
    """The phone left: drop its pending report so a flush can't bring the row back."""
    async with _lock:
        _pending.pop((event_id, user_id), None)


def _upsert(rows: list[dict]):
    stmt = pg_insert(EventUserORM).values(rows)
    cols = [k for k in rows[0] if k not in ("event_id", "user_id", *INSERT_ONLY)]
    return stmt.on_conflict_do_update(
        index_elements=[EventUserORM.event_id, EventUserORM.user_id],
        set_={k: stmt.excluded[k] for k in cols},
    )


async def flush() -> int:
    """Write everything pending. Returns rows written."""
    async with _lock:
        if not _pending:
            return 0
        rows = list(_pending.values())
        _pending.clear()
        async with SessionLocal() as session:
            try:
                for i in range(0, len(rows), 1000):
                    await session.execute(_upsert(rows[i:i + 1000]))
                await session.commit()
                return len(rows)
            except IntegrityError:
                # e.g. an event deleted meanwhile: write row by row and drop the ones that fail.
                await session.rollback()
                written = 0
                for row in rows:
                    try:
                        await session.execute(_upsert([row]))
                        await session.commit()
                        written += 1
                    except IntegrityError:
                        await session.rollback()
                return written


async def _loop() -> None:
    while True:
        await asyncio.sleep(FLUSH_SECONDS)
        try:
            await flush()
        except Exception:  # keep flushing whatever happens to one batch
            log.exception("location flush failed")


def start() -> asyncio.Task:
    global _task
    _task = asyncio.create_task(_loop())
    return _task


async def stop() -> None:
    if _task:
        _task.cancel()
    await flush()
