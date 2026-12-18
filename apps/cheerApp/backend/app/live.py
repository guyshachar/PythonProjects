"""Live channel: one room per event holding every open /events/{id}/live connection.

Phones keep one connection open while they're in an event. The server pushes on it:
  {"type": "run_now", ...}                  a play starting in a few seconds (with the play)
  {"type": "program_changed", "v": <ms>}    plays were scheduled/removed/edited: re-download
                                            the program (with ?v=<ms>, so the edge cache can't
                                            hand back the old copy) after a short random delay
Admins (operators) can also broadcast to a room.

Several API processes: set CHEERAPP_REDIS_URL. Each process keeps the connections it holds;
messages for a room go through Redis pub/sub so every process delivers them to its own phones,
and each process publishes its presence (phones per event, and which) so the admin sees totals.
Without Redis everything stays in this process (dev, tests, single worker).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import socket
import time

from fastapi import WebSocket

log = logging.getLogger("cheerapp.live")

# Sending to a huge room in one go would queue every write at once; send in slices.
_SEND_SLICE = 2000


class EventRoom:
    def __init__(self) -> None:
        self.connections: set[WebSocket] = set()
        self.fans: set[WebSocket] = set()  # subset of connections that joined with ?role=fan
        self.fan_users: dict[WebSocket, str] = {}  # fan connection -> the phone's userId, if it said

    def fan_user_ids(self) -> set[str]:
        return set(self.fan_users.values())

    @property
    def fan_count(self) -> int:
        return len(self.fans)

    def discard(self, ws: WebSocket) -> None:
        self.connections.discard(ws)
        self.fans.discard(ws)
        self.fan_users.pop(ws, None)

    async def broadcast(self, message: dict) -> int:
        """Send to every connection in parallel (serialized once). Drops connections that fail.
        Returns how many were sent to."""
        text = json.dumps(message, separators=(",", ":"))
        targets = list(self.connections)

        async def send(ws: WebSocket) -> WebSocket | None:
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=5)
                return None
            except Exception:
                return ws

        dead: list[WebSocket] = []
        for i in range(0, len(targets), _SEND_SLICE):
            results = await asyncio.gather(*(send(ws) for ws in targets[i:i + _SEND_SLICE]))
            dead.extend(ws for ws in results if ws is not None)
        for ws in dead:
            self.discard(ws)
        return len(targets) - len(dead)


rooms: dict[str, EventRoom] = {}

# --- Cross-process plumbing (Redis) ------------------------------------------------------------

PROC = f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(3)}"
_CHANNEL = "cheerapp:live:"
_PRESENCE = "cheerapp:presence:"   # + PROC -> {"eventId": [userId or "", ...]}
_PROCS = "cheerapp:procs"          # set of PROCs that published presence
PRESENCE_SECONDS = 1.0             # how often a process publishes its presence
PRESENCE_TTL = 10                  # a process that stops publishing drops out after this

_redis = None
_tasks: list[asyncio.Task] = []
# Called with the event id whenever a "program_changed" or "run_now" goes out, in every process (e.g. to drop
# a cached program before phones ask for the new one).
program_change_hooks: list = []


# The latest program version per event, as phones see it ("v" of the last change), so a phone
# that (re)connects can be told it at once - it then re-downloads the program and catches up on
# anything (a Run now, a change) sent while its live connection was down. Events not changed
# since this process started get its start time.
_BOOT_V = time.time_ns() // 1_000_000
_program_versions: dict[str, int] = {}


def program_version(event_id: str) -> int:
    return _program_versions.get(event_id, _BOOT_V)


def _run_hooks(event_id: str, message: dict) -> None:
    if message.get("type") in ("program_changed", "run_now"):  # both mean the program is different
        if isinstance(message.get("v"), int):
            _program_versions[event_id] = max(message["v"], _program_versions.get(event_id, 0))
        for hook in program_change_hooks:
            hook(event_id)


def redis_url() -> str | None:
    return os.environ.get("CHEERAPP_REDIS_URL") or None


async def start() -> None:
    """Connect to Redis (if configured) and start relaying room messages and presence."""
    global _redis
    url = redis_url()
    if not url:
        return
    import redis.asyncio as aioredis

    _redis = aioredis.from_url(url, decode_responses=True)
    for attempt in range(30):  # Redis may still be starting alongside the API
        try:
            await _redis.ping()
            break
        except Exception:
            if attempt == 29:
                raise
            await asyncio.sleep(1)
    _tasks.append(asyncio.create_task(_relay()))
    _tasks.append(asyncio.create_task(_publish_presence()))
    log.info("live: process %s using Redis", PROC)


async def stop() -> None:
    for t in _tasks:
        t.cancel()
    _tasks.clear()
    if _redis is not None:
        try:
            await _redis.delete(_PRESENCE + PROC)
            await _redis.srem(_PROCS, PROC)
        finally:
            await _redis.aclose()


async def _relay() -> None:
    """Deliver room messages published by any process to this process's phones."""
    while True:
        try:
            pubsub = _redis.pubsub()
            await pubsub.psubscribe(_CHANNEL + "*")
            async for item in pubsub.listen():
                if item.get("type") != "pmessage":
                    continue
                event_id = item["channel"][len(_CHANNEL):]
                message = json.loads(item["data"])
                _run_hooks(event_id, message)
                r = rooms.get(event_id)
                if r and r.connections:
                    await r.broadcast(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("live relay lost Redis; retrying")
            await asyncio.sleep(1)


def _local_presence() -> dict[str, list[str]]:
    return {eid: [r.fan_users.get(ws, "") for ws in r.fans] for eid, r in rooms.items() if r.fans}


async def _publish_presence() -> None:
    while True:
        try:
            pipe = _redis.pipeline()
            pipe.set(_PRESENCE + PROC, json.dumps(_local_presence(), separators=(",", ":")), ex=PRESENCE_TTL)
            pipe.sadd(_PROCS, PROC)
            await pipe.execute()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("live presence publish failed")
        await asyncio.sleep(PRESENCE_SECONDS)


async def _all_presence() -> list[dict[str, list[str]]]:
    if _redis is None:
        return [_local_presence()]
    procs = list(await _redis.smembers(_PROCS))
    if not procs:
        return [_local_presence()]
    values = await _redis.mget([_PRESENCE + p for p in procs])
    gone = [p for p, v in zip(procs, values) if v is None]
    if gone:
        await _redis.srem(_PROCS, *gone)
    out = [json.loads(v) for v in values if v]
    if PROC not in procs or values[procs.index(PROC)] is None:
        out.append(_local_presence())  # this process hasn't published yet
    else:  # use this process's live view rather than its last snapshot
        out[[p for p, v in zip(procs, values) if v].index(PROC)] = _local_presence()
    return out


async def fan_counts() -> dict[str, int]:
    """Connected phones per event, across every process."""
    totals: dict[str, int] = {}
    for snap in await _all_presence():
        for eid, users in snap.items():
            totals[eid] = totals.get(eid, 0) + len(users)
    return totals


async def fan_count(event_id: str) -> int:
    return (await fan_counts()).get(event_id, 0)


async def fan_user_ids(event_id: str) -> set[str]:
    """userIds of the connected phones in an event (phones that said which they are)."""
    return {u for snap in await _all_presence() for u in snap.get(event_id, []) if u}


async def live_event_ids() -> list[str]:
    return [eid for eid, n in (await fan_counts()).items() if n]


async def leader(name: str, ttl: int) -> bool:
    """True in exactly one process at a time for this job (e.g. the demo loop)."""
    if _redis is None:
        return True
    key = f"cheerapp:leader:{name}"
    if await _redis.set(key, PROC, nx=True, ex=ttl):
        return True
    if await _redis.get(key) == PROC:
        await _redis.expire(key, ttl)
        return True
    return False


# --- Counters shared by all processes (QR check-ins per zone) ------------------------------------

_local_counters: dict[str, dict[str, int]] = {}


async def count(name: str, field: str) -> None:
    if _redis is not None:
        await _redis.hincrby(f"cheerapp:count:{name}", field, 1)
    else:
        bucket = _local_counters.setdefault(name, {})
        bucket[field] = bucket.get(field, 0) + 1


async def counters(names: list[str]) -> dict[str, dict[str, int]]:
    if _redis is None:
        return {n: dict(_local_counters.get(n, {})) for n in names}
    pipe = _redis.pipeline()
    for n in names:
        pipe.hgetall(f"cheerapp:count:{n}")
    return {n: {k: int(v) for k, v in h.items()} for n, h in zip(names, await pipe.execute())}


# --- Rooms --------------------------------------------------------------------------------------

def room(event_id: str) -> EventRoom | None:
    return rooms.get(event_id)


def join(event_id: str) -> EventRoom:
    return rooms.setdefault(event_id, EventRoom())


def leave(event_id: str, ws: WebSocket) -> None:
    r = rooms.get(event_id)
    if r is None:
        return
    r.discard(ws)
    if not r.connections:
        rooms.pop(event_id, None)


async def send(event_id: str, message: dict) -> None:
    """Send to every phone (and operator) in the event, whichever process holds them."""
    if _redis is not None:
        _run_hooks(event_id, message)  # this process at once; the others when the relay hears it
        await _redis.publish(_CHANNEL + event_id, json.dumps(message, separators=(",", ":")))
        return
    _run_hooks(event_id, message)
    r = rooms.get(event_id)
    if r and r.connections:
        await r.broadcast(message)


async def program_changed(*event_ids: str) -> None:
    """Tell the phones in these events to re-download the program."""
    v = time.time_ns() // 1_000_000
    for event_id in set(event_ids):
        await send(event_id, {"type": "program_changed", "v": v})
        log.info("program_changed %s v=%s", event_id, v)
