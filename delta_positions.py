"""Read open Delta India option positions and calculate position P&L."""

import hmac
import json
import re
import time
from decimal import Decimal
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

from delta_quotes import open_delta_url as urlopen

POSITIONS_PATH = "/v2/positions/margined"
POSITIONS_QUERY = "?contract_types=call_options%2Cput_options"
POSITIONS_URL = "https://api.india.delta.exchange" + POSITIONS_PATH + POSITIONS_QUERY


def credentials():
    values = {}
    for line in Path(__file__).with_name(".env").read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        if name.strip() in {"DELTA_API_KEY", "DELTA_API_SECRET"}:
            values[name.strip()] = value.strip().strip("'\x22")
    key, secret = (values.get(name) for name in ("DELTA_API_KEY", "DELTA_API_SECRET"))
    if not key or not secret:
        raise ValueError("Delta credentials are missing")
    return key, secret


def position_error_label(error):
    cached = getattr(error, "delta_label", None)
    if cached is not None:
        return cached
    label = f"HTTP {error.code}"
    try:
        payload = json.loads(error.read(16384))
        details = payload.get("error") if isinstance(payload, dict) else None
        code = details.get("code") if isinstance(details, dict) else None
        if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,63}", code):
            label += f": {code}"
    except (OSError, ValueError):
        pass
    error.delta_label = label
    return label


def open_option_positions(auth):
    key, secret = auth
    for attempt in range(2):
        timestamp = str(int(time.time()))
        message = f"GET{timestamp}{POSITIONS_PATH}{POSITIONS_QUERY}"
        signature = hmac.new(secret.encode(), message.encode(), "sha256").hexdigest()
        request = Request(POSITIONS_URL, method="GET", headers={
            "api-key": key, "timestamp": timestamp, "signature": signature,
            "Accept": "application/json", "User-Agent": "delta-calendar-calculator/1.0",
        })
        try:
            with urlopen(request, timeout=4) as response:
                payload = json.load(response)
            break
        except HTTPError as error:
            if attempt or position_error_label(error) != "HTTP 401: expired_signature":
                raise
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError("Delta returned an invalid account response")
    positions = payload.get("result")
    if not isinstance(positions, list):
        raise ValueError("Delta returned an invalid positions response")
    rows = []
    for position in positions:
        product = position.get("product") or {}
        symbol = position.get("product_symbol") or product.get("symbol", "")
        size = int(position["size"])
        if size:
            rows.append({
                "symbol": symbol, "size": size, "entry": position.get("entry_price"),
                "productId": position.get("product_id") or product.get("id"),
                "contractValue": product.get("contract_value"),
                "quoteCurrency": (product.get("quoting_asset") or {}).get("symbol"),
            })
    return rows


def position_snapshot():
    try:
        auth = credentials()
    except (OSError, ValueError):
        return None, "Credentials needed", "Add DELTA_API_KEY and DELTA_API_SECRET to this dashboard's .env file."
    try:
        return open_option_positions(auth), "Connected", None
    except HTTPError as error:
        if position_error_label(error) == "HTTP 401: ip_not_whitelisted_for_api_key":
            return None, "IP not whitelisted", "Add the public IP shown in the sidebar to the Delta API key's whitelist."
        if error.code == 429 or error.code >= 500:
            return None, "Temporarily unavailable", f"Delta returned HTTP {error.code}."
        return None, "Connection failed", f"Delta returned HTTP {error.code}. Check the API key's account access."
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return None, "Temporarily unavailable", "Could not load positions from Delta India. The dashboard will retry."



def positive_price(raw):
    try:
        price = Decimal(str(raw))
    except ArithmeticError:
        return None
    return price if price.is_finite() and price > 0 else None


def running_trade(position, quote):
    book = quote.get("quotes") or {}
    bid, ask = book.get("best_bid"), book.get("best_ask")
    entry = positive_price(position["entry"])
    bid_price, ask_price = positive_price(bid), positive_price(ask)
    short = position["size"] < 0
    close_price = ask_price if short else bid_price
    row = {**position, "bid": bid, "ask": ask}
    if entry is not None and close_price is not None:
        difference = entry - close_price if short else close_price - entry
        row["premiumPnl"] = str(difference)
        multiplier = positive_price(quote.get("contract_value")) or positive_price(position.get("contractValue"))
        if multiplier is not None:
            row["runningPnl"] = str(round(difference * abs(position["size"]) * multiplier, 6))
    return row
