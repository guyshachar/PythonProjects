"""Dev static server for the web client: like `python -m http.server`, but
sends Cache-Control: no-cache so browsers revalidate every ES module on load.

Without it Chrome heuristically caches the modules, and after an update a page
can run a mix of old and new files (seen in testing: a stale cueEngine.js
silently ignored zone-scoped actions). Production hosting must do the same
(no-cache, or content-hashed file names).

    python3 serve.py [port]   # default 8080
"""
import functools
import http.server
import os
import sys


class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    handler = functools.partial(NoCacheHandler, directory=os.path.dirname(os.path.abspath(__file__)))
    http.server.ThreadingHTTPServer(("", port), handler).serve_forever()
