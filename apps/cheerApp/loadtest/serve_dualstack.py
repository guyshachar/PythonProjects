"""Run the API for a load test on one socket that takes IPv4 and IPv6 (127.0.0.1 and ::1).

macOS gives a client ~16k ports per destination address; sim.py alternates between the two
loopback addresses to simulate more phones than that. Run from backend/ with its venv:

    ulimit -n 200000
    CHEERAPP_ENV=dev CHEERAPP_BOOTSTRAP_ADMINS=972547799979 CHEERAPP_META_BOT_MOBILE=972500000001 \
        .venv/bin/python ../loadtest/serve_dualstack.py 5200 [workers]

With workers > 1 also set CHEERAPP_REDIS_URL (processes share live rooms through Redis).
"""
import asyncio
import os
import socket
import sys

import uvicorn

sys.path.insert(0, os.getcwd())  # run from backend/: import its app package


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5200
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 1  # >1 needs CHEERAPP_REDIS_URL
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.bind(("::", port))
    sock.listen(4096)

    config = uvicorn.Config("app.main:app", access_log=False, log_level="warning", backlog=4096, workers=workers)
    if workers > 1:
        from uvicorn.supervisors import Multiprocess

        Multiprocess(config, sockets=[sock]).run()
    else:
        asyncio.run(uvicorn.Server(config).serve(sockets=[sock]))


if __name__ == "__main__":  # worker processes re-import this file
    main()
