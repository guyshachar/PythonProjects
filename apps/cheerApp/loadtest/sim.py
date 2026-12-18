"""CheerApp crowd simulator: N phones joining one event and staying in it, against a LOCAL server.

Each simulated phone does what the apps do (web/src/main.js, ShowViewModel on iOS/Android):

  join   GET /events/{id}, 8 x GET /time, POST /events/{id}/users, open the live connection,
         GET /events/{id}/program, POST /events/{id}/location (with a seat)
  stay   location: checked every 10 s, sent when changed (a phone "moves" now and then) or as a
         60 s heartbeat; clock: 4 x GET /time every 5 min; program: backup download every 5-6 min;
         on a live "program_changed": re-download after a random 0-3 s (only a fraction reaches the
         server - in production Cloudflare answers the rest from its cache, see --burst-origin)

Meanwhile an admin schedules a play every --change-every seconds, and the simulator measures how
long the "program_changed" message takes to reach every connected phone.

Arrivals are spread over --ramp seconds (the gates opening). Phones are split across worker
processes; connections alternate between 127.0.0.1 and ::1 (macOS gives ~16k client ports per
address). Results: a line every 10 s, and a summary at the end (also written as JSON).

    ulimit -n 200000; python sim.py --phones 30000 --ramp 300 --duration 900

Only for a local test server: it signs in as admin through the dev-only fake WhatsApp pairing
and refuses any other host.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing as mp
import os
import random
import secrets
import statistics
import subprocess
import sys
import time
import uuid
from urllib.parse import urlparse

import aiohttp

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
SEAT_ROWS, SEATS_PER_ROW = 10, 20


# --- Admin setup (main process) -----------------------------------------------------------

async def admin_token(base: str, mobile: str) -> str:
    cid, sid = str(uuid.uuid4()), str(uuid.uuid4())
    headers = {"X-Client-Identifier": cid, "X-Session-Identifier": sid}
    async with aiohttp.ClientSession() as s:
        async with s.post(f"{base}/auth/pairing/start", headers=headers) as r:
            r.raise_for_status()
        msg = {"entry": [{"changes": [{"value": {"messages": [{
            "from": mobile, "type": "text", "text": {"body": f"pair_client_cheerapp_{cid}_{sid}!!devcheerapp!!"}}]}}]}]}
        async with s.post(f"{base}/meta/incomingWebhook", json=msg) as r:
            r.raise_for_status()
        for _ in range(20):
            async with s.post(f"{base}/auth/pairing/poll", headers=headers, json={}) as r:
                body = await r.json()
                if body:
                    return body["accessToken"]
            await asyncio.sleep(0.5)
    raise SystemExit("admin sign-in failed: is CHEERAPP_BOOTSTRAP_ADMINS set to --admin-mobile on the server?")


async def create_event(base: str, token: str) -> tuple[str, str, list[str]]:
    """A stadium (from the template) with one zone per section, and a short play to schedule."""
    h = {"Authorization": f"Bearer {token}"}
    async with aiohttp.ClientSession(headers=h) as s:
        async def call(method, path, body=None):
            async with s.request(method, base + path, json=body) as r:
                if r.status >= 400:
                    raise SystemExit(f"{method} {path}: {r.status} {await r.text()}")
                return await r.json() if r.status != 204 else None

        client = await call("POST", "/clients", {"name": "Load test", "clientType": "stadium"})
        layout = await call("GET", "/place-templates/stadium")
        place = await call("POST", "/places", {"name": "Load test stadium", "placeType": "stadium",
                                               "lat": 32.1, "lng": 34.8, "layout": layout.get("layout", layout)})
        eid = f"load_{secrets.token_hex(4)}"
        await call("POST", "/events", {"eventId": eid, "clientId": client["clientId"], "eventType": "sports_game",
                                      "name": "Load test", "venue": "Load test stadium",
                                      "startTimeUtc": "2030-01-01T20:00:00Z", "placeId": place["placeId"]})
        detail = await call("POST", f"/events/{eid}/zones/from-place", {"granularity": "section"})
        sections = [z["zoneId"] for z in detail["zones"] if z["zoneId"] != "ALL"]
        play = await call("POST", "/plays", {"clientId": client["clientId"], "name": "Load test wave", "effects": [
            {"id": "w", "offsetMs": 0, "durationMs": 2000, "type": "screen_paint", "params": {"hex": "#00AA55"},
             "zones": ["ALL"], "hint": "Load test"}]})
        return eid, play["playId"], sections


# --- Phones (worker processes) --------------------------------------------------------------

class Stats:
    def __init__(self) -> None:
        self.lat: dict[str, list[float]] = {}
        self.count: dict[str, int] = {}
        self.err: dict[str, int] = {}
        self.err_kinds: dict[str, int] = {}
        self.ws_open = 0
        self.joined = 0
        self.join_failed = 0
        self.pushes: dict[int, list[float]] = {}  # program_changed v -> receive delays (ms)

    def ok(self, label: str, ms: float) -> None:
        self.count[label] = self.count.get(label, 0) + 1
        bucket = self.lat.setdefault(label, [])
        if len(bucket) < 5000:
            bucket.append(ms)
        elif random.random() < 0.1:
            bucket[random.randrange(5000)] = ms

    def fail(self, label: str, kind: str) -> None:
        self.count[label] = self.count.get(label, 0) + 1
        self.err[label] = self.err.get(label, 0) + 1
        self.err_kinds[kind] = self.err_kinds.get(kind, 0) + 1

    def drain(self) -> dict:
        out = {"lat": self.lat, "count": self.count, "err": self.err, "err_kinds": self.err_kinds,
               "ws_open": self.ws_open, "joined": self.joined, "join_failed": self.join_failed,
               "pushes": self.pushes, "pid": os.getpid()}
        self.lat, self.count, self.err, self.err_kinds, self.pushes = {}, {}, {}, {}, {}
        return out


class Phone:
    def __init__(self, n: int, cfg: dict, http: aiohttp.ClientSession, stats: Stats) -> None:
        self.cfg, self.http, self.stats = cfg, http, stats
        self.base = cfg["bases"][n % len(cfg["bases"])]
        self.eid = cfg["event_id"]
        self.user_id = f"load_{secrets.token_hex(8)}"
        sec = random.choice(cfg["sections"])
        self.seat = {"section": sec, "row": str(random.randint(1, SEAT_ROWS)), "seat": str(random.randint(1, SEATS_PER_ROW))}
        self.sent_sig = None
        self.sent_at = 0.0

    async def req(self, label: str, method: str, path: str, body=None) -> dict | None:
        t0 = time.perf_counter()
        try:
            async with self.http.request(method, self.base + path, json=body) as r:
                data = await r.read()
                if r.status >= 400:
                    self.stats.fail(label, f"http {r.status}")
                    return None
                self.stats.ok(label, (time.perf_counter() - t0) * 1000)
                return json.loads(data) if data else {}
        except Exception as e:  # noqa: BLE001 - every failure is a data point
            self.stats.fail(label, type(e).__name__)
            return None

    async def sync_clock(self, samples: int) -> None:
        for _ in range(samples):
            await self.req("time", "GET", "/time")

    async def report(self, force: bool) -> None:
        sig = (self.seat["section"], self.seat["row"], self.seat["seat"])
        if not force and sig == self.sent_sig and time.monotonic() - self.sent_at < 60:
            return
        if await self.req("location", "POST", f"/events/{self.eid}/location", {"userId": self.user_id, "seat": self.seat}) is not None:
            self.sent_sig, self.sent_at = sig, time.monotonic()

    async def run(self, stop_at: float) -> None:
        # Join, as the apps do.
        if await self.req("event", "GET", f"/events/{self.eid}") is None:
            self.stats.join_failed += 1
            return
        await self.sync_clock(8)
        await self.req("join", "POST", f"/events/{self.eid}/users", {"userId": self.user_id, "platform": "web", "deviceModel": "load test"})
        ws_url = self.base.replace("http", "ws", 1) + f"/events/{self.eid}/live?role=fan&userId={self.user_id}"
        try:
            t0 = time.perf_counter()
            ws = await self.http.ws_connect(ws_url, heartbeat=None, timeout=aiohttp.ClientWSTimeout(ws_close=5))
            self.stats.ok("live_connect", (time.perf_counter() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            self.stats.fail("live_connect", type(e).__name__)
            self.stats.join_failed += 1
            return
        self.stats.ws_open += 1
        await self.req("program", "GET", f"/events/{self.eid}/program")
        await self.report(force=True)
        self.stats.joined += 1

        tasks = [asyncio.create_task(t) for t in (self.listen(ws), self.location_loop(), self.clock_loop(), self.backup_loop())]
        await asyncio.sleep(max(0, stop_at - time.time()))
        for t in tasks:
            t.cancel()
        await ws.close()
        self.stats.ws_open -= 1

    async def listen(self, ws) -> None:
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            m = json.loads(msg.data)
            if m.get("type") == "program_changed":
                self.stats.pushes.setdefault(m["v"], []).append(time.time() * 1000 - m["v"])
                asyncio.create_task(self.changed_download(m["v"]))
        # Only reached when the server side ended the connection (our own teardown cancels us).
        self.stats.fail("live_dropped", f"close {ws.close_code}")

    async def changed_download(self, v: int) -> None:
        await asyncio.sleep(random.uniform(0, 3))
        # In production Cloudflare answers most of these from its cache (same ?v for everyone).
        if random.random() < self.cfg["burst_origin"]:
            await self.req("program_changed_dl", "GET", f"/events/{self.eid}/program?v={v}")

    async def location_loop(self) -> None:
        while True:
            await asyncio.sleep(10 + random.uniform(-1, 1))
            if random.random() < self.cfg["move_chance"]:  # walked to another seat
                self.seat = {**self.seat, "seat": str(random.randint(1, SEATS_PER_ROW))}
            await self.report(force=False)

    async def clock_loop(self) -> None:
        while True:
            await asyncio.sleep(300 + random.uniform(-15, 15))
            await self.sync_clock(4)

    async def backup_loop(self) -> None:
        while True:
            await asyncio.sleep(300 + random.uniform(0, 60))
            await self.req("program_backup", "GET", f"/events/{self.eid}/program")


async def worker_main(cfg: dict, count: int, q: mp.Queue) -> None:
    try:
        import uvloop
        uvloop.install()
    except ImportError:
        pass
    stats = Stats()
    conn = aiohttp.TCPConnector(limit=0, limit_per_host=0, ttl_dns_cache=None, force_close=False, keepalive_timeout=75)
    async with aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=30)) as http:
        start, ramp, stop_at = cfg["start"], cfg["ramp"], cfg["stop_at"]

        async def one(n: int) -> None:
            await asyncio.sleep(max(0, start + random.uniform(0, ramp) - time.time()))
            await Phone(n, cfg, http, stats).run(stop_at)

        async def report() -> None:
            while True:
                await asyncio.sleep(5)
                q.put(stats.drain())

        rep = asyncio.create_task(report())
        await asyncio.gather(*(one(cfg["offset"] + i) for i in range(count)), return_exceptions=True)
        rep.cancel()
        q.put(stats.drain())
    q.put(None)


def worker_entry(cfg: dict, count: int, q: mp.Queue) -> None:
    asyncio.run(worker_main(cfg, count, q))


# --- Main: setup, admin changes, aggregation --------------------------------------------------

def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


def server_usage(pid: int | None) -> tuple[float, float]:
    if not pid:
        return float("nan"), float("nan")
    # The server and its worker processes, if any: CPU in % of one core, memory in MB, summed.
    kids = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    out = subprocess.run(["ps", "-o", "%cpu=,rss=", "-p", ",".join([str(pid), *kids])], capture_output=True, text=True).stdout.split()
    if len(out) < 2:
        return float("nan"), float("nan")
    return sum(map(float, out[0::2])), sum(map(float, out[1::2])) / 1024


async def run(args) -> None:
    host = urlparse(args.base).hostname
    if host not in LOCAL_HOSTS and host != args.allow_host:
        raise SystemExit(f"refusing to load-test {host}: local servers only (or a test machine you own: --allow-host {host})")
    port = urlparse(args.base).port
    if host in LOCAL_HOSTS:
        bases = [f"http://127.0.0.1:{port}"] + ([f"http://[::1]:{port}"] if args.ipv6 else [])
    else:  # a dedicated test machine: widen the client's port range instead (Linux ip_local_port_range)
        bases = [args.base.rstrip("/")]

    token = await admin_token(args.base, args.admin_mobile)
    eid, play_id, sections = await create_event(args.base, token)
    print(f"event {eid}: {len(sections)} section zones; {args.phones} phones over {args.ramp}s, run {args.duration}s", flush=True)

    start = time.time() + 2
    cfg = {"bases": bases, "event_id": eid, "sections": sections, "start": start, "ramp": args.ramp,
           "stop_at": start + args.duration, "burst_origin": args.burst_origin, "move_chance": args.move_chance}
    q: mp.Queue = mp.Queue()
    per = [args.phones // args.workers + (1 if i < args.phones % args.workers else 0) for i in range(args.workers)]
    procs, offset = [], 0
    for n in per:
        p = mp.Process(target=worker_entry, args=({**cfg, "offset": offset}, n, q), daemon=True)
        p.start()
        procs.append(p)
        offset += n

    totals_count: dict[str, int] = {}
    totals_err: dict[str, int] = {}
    err_kinds: dict[str, int] = {}
    window_lat: dict[str, list[float]] = {}
    all_lat: dict[str, list[float]] = {}
    window_count: dict[str, int] = {}
    ws_open = {}
    joined = join_failed = 0
    pushes: dict[int, list[float]] = {}
    sent_changes: dict[int, float] = {}
    peak_cpu = peak_rss = 0.0
    timeline = []
    done = 0
    last_print = time.time()
    next_change = start + args.ramp + 20
    worker_last: dict[int, dict] = {}
    device_checks: list[dict] = []

    async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as admin:
        while done < len(procs):
            await asyncio.sleep(0.2)
            while not q.empty():
                item = q.get()
                if item is None:
                    done += 1
                    continue
                for k, v in item["count"].items():
                    totals_count[k] = totals_count.get(k, 0) + v
                    window_count[k] = window_count.get(k, 0) + v
                for k, v in item["err"].items():
                    totals_err[k] = totals_err.get(k, 0) + v
                for k, v in item["err_kinds"].items():
                    err_kinds[k] = err_kinds.get(k, 0) + v
                for k, v in item["lat"].items():
                    window_lat.setdefault(k, []).extend(v)
                    bucket = all_lat.setdefault(k, [])
                    bucket.extend(random.sample(v, min(len(v), 500)))
                for v, d in item["pushes"].items():
                    pushes.setdefault(int(v), []).extend(d)
                worker_last[item["pid"]] = item  # ws_open / joined are running totals per worker
            ws_now = sum(w["ws_open"] for w in worker_last.values())
            joined = sum(w["joined"] for w in worker_last.values())
            join_failed = sum(w["join_failed"] for w in worker_last.values())
            now = time.time()
            if args.change_every and now >= next_change and now < cfg["stop_at"] - 10:
                next_change = now + args.change_every
                async with admin.get(f"{args.base}/events") as r:
                    seen = next((e["connectedDevices"] for e in await r.json() if e["eventId"] == eid), None)
                print(f"  admin sees {seen} connected devices (simulator holds {ws_now})", flush=True)
                device_checks.append({"admin": seen, "simulator": ws_now})
                t0 = time.time()
                async with admin.post(f"{args.base}/events/{eid}/plays",
                                      json={"playId": play_id, "startAtUtc": "2030-01-01T21:00:00Z"}) as r:
                    took = (time.time() - t0) * 1000
                    sent_changes[int(t0 * 1000)] = took
                    print(f"  admin scheduled a play: {r.status} in {took:.0f} ms", flush=True)
            if now - last_print >= 10:
                cpu, rss = server_usage(args.server_pid)
                peak_cpu, peak_rss = max(peak_cpu, cpu if cpu == cpu else 0), max(peak_rss, rss if rss == rss else 0)
                secs = now - last_print
                rps = sum(window_count.values()) / secs
                line = {"t": round(now - start), "rps": round(rps), "cpu": cpu, "rss_mb": None if rss != rss else round(rss)}
                parts = []
                for k in ("event", "time", "join", "live_connect", "program", "location", "program_backup", "program_changed_dl"):
                    if window_count.get(k):
                        lat = window_lat.get(k, [])
                        parts.append(f"{k} {window_count[k] / secs:.0f}/s p50 {pct(lat, .5):.0f} p95 {pct(lat, .95):.0f}ms")
                        line[k] = {"rps": round(window_count[k] / secs), "p50": pct(lat, .5), "p95": pct(lat, .95), "p99": pct(lat, .99)}
                errs = sum(totals_err.values())
                line.update(ws_open=ws_now, joined=joined, join_failed=join_failed)
                print(f"[{line['t']:>4}s] joined {joined} (failed {join_failed}) live {ws_now} | {rps:6.0f} req/s | "
                      f"server cpu {cpu:4.0f}% mem {rss:5.0f} MB | errors {errs}\n        " + "; ".join(parts), flush=True)
                timeline.append(line)
                window_lat, window_count = {}, {}
                last_print = now

    for p in procs:
        p.join(timeout=5)

    # Summary
    print("\n=== summary ===")
    total = sum(totals_count.values())
    print(f"requests {total}, errors {sum(totals_err.values())} ({100 * sum(totals_err.values()) / max(1, total):.2f}%)")
    if err_kinds:
        print("error kinds:", dict(sorted(err_kinds.items(), key=lambda kv: -kv[1])))
    for k in sorted(all_lat):
        lat = all_lat[k]
        print(f"  {k:20s} n={totals_count.get(k, 0):7d} err={totals_err.get(k, 0):5d}  p50 {pct(lat, .5):6.0f}  p95 {pct(lat, .95):6.0f}  p99 {pct(lat, .99):6.0f}  max {max(lat) if lat else float('nan'):6.0f} ms")
    push_rows = []
    for v in sorted(pushes):
        d = pushes[v]
        push_rows.append({"v": v, "phones": len(d), "p50": pct(d, .5), "p95": pct(d, .95), "max": max(d)})
        print(f"  program_changed v={v}: reached {len(d)} phones, p50 {pct(d, .5):.0f} ms, p95 {pct(d, .95):.0f} ms, last {max(d):.0f} ms")
    print(f"phones joined {joined}, failed to join {join_failed}")
    print(f"server peak cpu {peak_cpu:.0f}% (100% = one core), peak memory {peak_rss:.0f} MB")
    result = {"args": vars(args), "event": eid, "requests": total, "errors": sum(totals_err.values()), "error_kinds": err_kinds,
              "latency": {k: {"n": totals_count.get(k, 0), "err": totals_err.get(k, 0), "p50": pct(v, .5), "p95": pct(v, .95),
                              "p99": pct(v, .99), "max": max(v) if v else None} for k, v in all_lat.items()},
              "pushes": push_rows, "device_checks": device_checks, "joined": joined, "join_failed": join_failed, "peak_cpu": peak_cpu, "peak_rss_mb": peak_rss, "timeline": timeline}
    if args.out:
        with open(args.out, "w") as f:
            json.dump(result, f, indent=1, default=str)
        print("written", args.out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:5200")
    ap.add_argument("--phones", type=int, default=1000)
    ap.add_argument("--ramp", type=float, default=60, help="seconds over which phones arrive")
    ap.add_argument("--duration", type=float, default=300, help="seconds from start until phones leave")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) // 2))
    ap.add_argument("--change-every", type=float, default=60, help="admin schedules a play this often (0 = never)")
    ap.add_argument("--burst-origin", type=float, default=0.05,
                    help="share of program re-downloads after a change that reach the server (rest: Cloudflare cache)")
    ap.add_argument("--move-chance", type=float, default=0.02, help="chance per 10 s check that a phone changed seat")
    ap.add_argument("--admin-mobile", default="972547799979")
    ap.add_argument("--server-pid", type=int, default=None, help="uvicorn's pid, to sample its CPU and memory")
    ap.add_argument("--no-ipv6", dest="ipv6", action="store_false")
    ap.add_argument("--allow-host", default=None,
                    help="a non-local test server you own (it must run with CHEERAPP_ENV=dev for the admin sign-in)")
    ap.add_argument("--out", default=None, help="write the summary as JSON here")
    args = ap.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    mp.set_start_method("spawn")
    main()
