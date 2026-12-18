# CheerApp load test

Simulates a stadium crowd against a **local** API: each phone joins the way the apps do
(event, clock sync, register, live connection, program, location), then keeps the in-event
behaviour (location when it changes or every 60 s, a 4-sample clock check every 5 min, a backup
program download every 5–6 min). An admin schedules a play every `--change-every` seconds and
the run measures how long the live "program_changed" message takes to reach every phone.

## Run

```sh
cd loadtest && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# terminal 1 - the API on one socket for IPv4 + IPv6 (macOS allows ~16k client ports per address)
cd backend && ulimit -n 200000
CHEERAPP_ENV=dev CHEERAPP_BOOTSTRAP_ADMINS=972547799979 CHEERAPP_META_BOT_MOBILE=972500000001 \
  .venv/bin/python ../loadtest/serve_dualstack.py 5200

# terminal 2
cd loadtest && ulimit -n 200000
.venv/bin/python sim.py --phones 30000 --ramp 300 --duration 560 \
  --server-pid $(lsof -nP -iTCP:5200 -sTCP:LISTEN -t) --out result.json
```

`sim.py` refuses any host but localhost: it signs in as admin with the dev-only fake WhatsApp
pairing, and it would hammer whatever it points at.

## What it doesn't cover

- **Cloudflare.** In production the edge serves most program downloads; here only
  `--burst-origin` (default 5%) of the re-downloads after a change reach the server.
- **Real networks.** Everything is on loopback: no mobile latency, packet loss or reconnect storms.
- **The production machine.** A laptop core is faster than a small cloud core; treat the numbers
  as relative, and rerun on a copy of the production instance before a real stadium event.
