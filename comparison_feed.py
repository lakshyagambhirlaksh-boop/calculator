"""Serve a shared, in-memory snapshot of Delta's public comparison quotes."""

import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from delta_quotes import fetch_quotes


PATH = "/_calculator/comparison-quotes"
snapshot = None


def refresh():
    global snapshot
    while True:
        started = time.monotonic()
        try:
            tickers = fetch_quotes("https://api.india.delta.exchange", "ETH,BTC,XAUT", include_futures=True)
            result = []
            for ticker in tickers:
                row = {key: ticker.get(key) for key in (
                    "symbol", "product_trading_status", "strike_price", "spot_price", "close",
                )}
                quotes = ticker.get("quotes") or {}
                row["quotes"] = {key: quotes.get(key) for key in ("best_bid", "best_ask")}
                result.append(row)
            snapshot = json.dumps({"success": True, "result": result}, separators=(",", ":")).encode()
        except (OSError, ValueError):
            logging.warning("Delta comparison quote refresh failed.", exc_info=True)
        time.sleep(max(0, 1 - (time.monotonic() - started)))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != PATH:
            self.send_error(404)
            return
        payload = snapshot
        if payload is None:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8518), Handler) as server:
        Thread(target=refresh, daemon=True).start()
        server.serve_forever()
