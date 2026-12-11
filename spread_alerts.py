"""Send private Telegram alerts for small ATM and OTM calendar spreads."""

import json
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen

from comparison_feed import PATH, PORT


THRESHOLDS = {"ETH": 2, "BTC": 100, "XAUT": 5}
OTM_STRIKE_LIMIT = 7
IST = timezone(timedelta(hours=5, minutes=30))
DAY = timedelta(days=1)
WEEK = timedelta(days=7)


def positive(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number > 0 else None


def expiry_pairs(asset, expiries, first_day):
    first = min(expiries)
    pairs = [(first, first + DAY)]
    if asset == "XAUT":
        if first <= first_day + DAY:
            near = first + DAY if first + DAY in expiries else first
            days_to_friday = (4 - near.weekday()) % 7 or 7
            pairs.append((near, near + timedelta(days=days_to_friday)))
    else:
        pairs.append((first + DAY, first + 2 * DAY))
        cutoff = max(date(2026, 12, 18), first_day + 3 * DAY)
        weekly = next((day for day in sorted(expiries)
                       if day >= cutoff and day.weekday() == 4 and day + WEEK in expiries), None)
        if weekly is not None:
            pairs.append((weekly, weekly + WEEK))
    return [(near, far) for near, far in pairs if near in expiries and far in expiries]


def matching_alerts(tickers, now):
    first_days = {asset: now.date() + DAY * ((now.hour, now.minute) >= (21 if asset == "XAUT" else 17, 31))
                  for asset in THRESHOLDS}
    chains = {asset: {} for asset in THRESHOLDS}
    spots = {}
    for ticker in tickers:
        symbol = ticker.get("symbol") or ""
        spot = positive(ticker.get("spot_price"))
        asset = symbol.removesuffix("USD")
        if symbol.endswith("USD") and asset in THRESHOLDS and spot is not None:
            spots[asset] = spot
        parts = symbol.split("-")
        if len(parts) != 4 or ticker.get("product_trading_status") != "operational":
            continue
        side, asset, _, code = parts
        strike = positive(ticker.get("strike_price"))
        if asset not in THRESHOLDS or side not in {"C", "P"} or strike is None:
            continue
        try:
            expiry = datetime.strptime(code, "%d%m%y").date()
        except ValueError:
            continue
        if expiry >= first_days[asset]:
            chains[asset].setdefault(expiry, {}).setdefault(side, {})[strike] = ticker.get("quotes") or {}
            if spot is not None:
                spots.setdefault(asset, spot)

    alerts = {}
    for asset, chain in chains.items():
        if asset not in spots or not chain:
            continue
        spot = spots[asset]
        for near, far in expiry_pairs(asset, chain, first_days[asset]):
            listed = {strike for strikes in chain[near].values() for strike in strikes}
            atm = min(listed, key=lambda strike: (abs(strike - spot), strike))
            for side in ("C", "P"):
                earlier = chain[near].get(side, {})
                later = chain[far].get(side, {})
                otm = sorted(
                    (strike for strike in earlier if (strike > atm if side == "C" else strike < atm)),
                    reverse=side == "P",
                )
                eligible = {atm, *otm[:OTM_STRIKE_LIMIT]}
                for strike in eligible & earlier.keys() & later.keys():
                    bid = positive(earlier[strike].get("best_bid"))
                    ask = positive(later[strike].get("best_ask"))
                    if bid is not None and ask is not None and abs(bid - ask) < THRESHOLDS[asset]:
                        key = (asset, near, far, side, strike)
                        alerts[key] = (
                            f"{asset} {'Call' if side == 'C' else 'Put'} {strike:f} "
                            f"{'ATM' if strike == atm else 'OTM'} · {near:%d %b} / {far:%d %b}\n"
                            f"Bid {bid:f} − ask {ask:f} = {bid - ask:f}"
                        )
    return alerts


def send_alerts(token, chat_id, messages):
    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": "\n\n".join(messages)}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=8) as response:
        if not json.load(response).get("ok"):
            raise ValueError("Telegram rejected the alert")


def main():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = int(os.environ["TELEGRAM_CHAT_ID"])
    sent = set()
    last_batch = -float("inf")
    while True:
        try:
            with urlopen(f"http://127.0.0.1:{PORT}{PATH}", timeout=2) as response:
                snapshot = json.load(response)
            now = datetime.now(IST)
            if now - datetime.fromisoformat(snapshot["fetched_at"]) <= timedelta(seconds=30):
                alerts = matching_alerts(snapshot["result"], now)
                sent.intersection_update(alerts)
                pending = sorted(alerts.keys() - sent)[:25]
                if pending and time.monotonic() - last_batch >= 10:
                    last_batch = time.monotonic()
                    send_alerts(token, chat_id, [alerts[key] for key in pending])
                    sent.update(pending)
                    logging.warning("Sent %d spread alerts.", len(pending))
        except (OSError, ValueError, KeyError) as error:
            logging.warning("Spread alert check failed (%s).", type(error).__name__)
        time.sleep(1)


if __name__ == "__main__":
    main()
