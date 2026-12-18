"""Async SQLAlchemy engine/session plumbing.

Schema is managed by Alembic (../alembic/) — see ../README.md "Database"
section for the migration workflow. Nothing here calls
`Base.metadata.create_all`; a fresh dev DB is expected to run
`alembic upgrade head` once before the app starts.
"""
from __future__ import annotations

import os
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import database_url


class Base(DeclarativeBase):
    pass


# Pool per API process. No pre-ping (it doubles round trips under load): connections are
# recycled every 5 minutes instead, and a dead one fails just that request.
engine = create_async_engine(
    database_url(),
    pool_size=int(os.environ.get("CHEERAPP_DB_POOL", "10")),
    max_overflow=int(os.environ.get("CHEERAPP_DB_POOL_OVERFLOW", "10")),
    pool_recycle=300,
    pool_timeout=10,
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency — one session per request, committed on success."""
    async with SessionLocal() as session:
        yield session
