"""The tile relay on a cloud render worker: the page's /v1/3dtiles/ requests (through the dev server's proxy) go to Google's Map Tiles API
with the VM's attached service account's token, billed to the quota project named in the job (the project that owns the one free
allowance). No key and no secret on this machine: the token comes from the metadata server and is renewed before it runs out.

    QUOTA_PROJECT=your-maps-project-id python3 relay.py        (listens on 127.0.0.1:4190)

Only GET /v1/3dtiles/... is relayed; anything else is a 404.
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
UPSTREAM = "https://tile.googleapis.com"
PORT = 4190
TOKEN_LIFE_S = 1800


class Token:
    def __init__(self, fetch=None, clock=time.time):
        self._fetch, self._clock, self._lock, self._tok, self._at = fetch or self._metadata, clock, threading.Lock(), None, 0.0

    @staticmethod
    def _metadata() -> str:
        req = urllib.request.Request(METADATA, headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))["access_token"]

    def get(self, renew: bool = False) -> str:
        with self._lock:
            if renew or not self._tok or self._clock() - self._at > TOKEN_LIFE_S:
                self._tok, self._at = self._fetch(), self._clock()
            return self._tok


def make_handler(project: str, token: Token, opener=urllib.request.urlopen):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if "://" in self.path or not self.path.startswith("/v1/3dtiles/"):
                self.send_error(404)
                return
            status, ctype, body = 502, "text/plain", b"upstream unreachable"
            for attempt in (0, 1):
                req = urllib.request.Request(UPSTREAM + self.path, headers={"Authorization": "Bearer " + token.get(renew=bool(attempt)),
                                                                            "X-Goog-User-Project": project})
                try:
                    with opener(req, timeout=30) as r:
                        status, ctype, body = r.status, r.headers.get("Content-Type", "application/octet-stream"), r.read()
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 401 and not attempt:
                        continue          # the token ran out: a new one, once
                    status, ctype, body = e.code, e.headers.get("Content-Type", "text/plain"), e.read()
                    break
                except OSError:
                    break
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return Handler


def main() -> int:
    project = os.environ.get("QUOTA_PROJECT", "").strip()
    if not project:
        print("QUOTA_PROJECT is not set: the relay will not guess whose allowance to bill", file=sys.stderr)
        return 2
    ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(project, Token())).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
