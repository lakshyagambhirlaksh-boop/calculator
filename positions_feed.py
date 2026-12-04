"""Serve the private calculator's account snapshot on VPS loopback only."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from time import monotonic

from delta_positions import position_snapshot


PATH = "/_calculator/positions"
PORT = 8517
URL = f"http://127.0.0.1:{PORT}{PATH}"
HEADER = "X-Calculator-Positions"
_lock = Lock()
_fetched_at = -float("inf")
_snapshot = (None, "Awaiting Delta", None)


def snapshot():
    global _fetched_at, _snapshot
    with _lock:
        now = monotonic()
        if now - _fetched_at >= 0.9:
            _snapshot = position_snapshot()
            _fetched_at = now
        return _snapshot


class PositionsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != PATH or self.headers.get(HEADER) != "1":
            self.send_error(404)
            return
        if self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            self.send_error(403)
            return
        positions, status, detail = snapshot()
        if positions is not None:
            positions = [
                {"symbol": row["symbol"], "size": row["size"], "entry": row["entry"],
                 "contractValue": row.get("contractValue"), "quoteCurrency": row.get("quoteCurrency")}
                for row in positions
            ]
        body = json.dumps({"positions": positions, "status": status, "detail": detail}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), PositionsHandler).serve_forever()
