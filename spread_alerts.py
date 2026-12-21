"""Send private Telegram alerts for small calendar spreads near spot."""

import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen

from comparison_feed import PATH, PORT


THRESHOLDS = {"ETH": Decimal("2.4"), "BTC": 130, "XAUT": Decimal("3.5")}
WEEKLY_THRESHOLDS = {"ETH": 15, "BTC": 350, "XAUT": 8}
OTM_SPOT_DISTANCE = Decimal("0.02")
XAUT_OTM_SPOT_DISTANCE = Decimal("0.015")
WEEKLY_OTM_SPOT_DISTANCE = Decimal("0.03")
MIN_OTM_SPOT_DISTANCE = Decimal("0.005")
# Cross-strike alert range: spacing between strikes and the furthest strike
# considered.  This keeps the configured range independent of strike spacing.
CROSS_STRIKE_STEP = {
    "BTC": Decimal("200"),
    "ETH": Decimal("20"),
    "XAUT": Decimal("10"),
}
CROSS_STRIKE_LIMIT = {
    "BTC": Decimal("200"),
    "ETH": Decimal("20"),
    "XAUT": Decimal("20"),
}
# Cross-strike bid/ask difference alerts are disabled; only same-strike alerts
# should be sent to Telegram.
CROSS_STRIKE_ALERTS = True
SAME_STRIKE_ALERTS = False
FOLLOWUP_RATIO = Decimal("0.95")
IST = timezone(timedelta(hours=5, minutes=30))
DAY = timedelta(days=1)
WEEK = timedelta(days=7)
ALERT_COOLDOWN_SECONDS = 15 * 60


def positive(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number > 0 else None


def daily_expiry_pairs(asset, expiries):
    first = min(expiries)
    pairs = [(first, first + DAY)]
    if asset != "XAUT":
        pairs.append((first + DAY, first + 2 * DAY))
    return [(near, far) for near, far in pairs if near in expiries and far in expiries]


def weekly_expiry_pair(asset, expiries, first_day):
    if asset == "XAUT":
        first = min(expiries)
        if first > first_day + DAY:
            return None
        near = first + DAY if first + DAY in expiries else first
        far = near + DAY * ((4 - near.weekday()) % 7 or 7)
        return (near, far) if far in expiries else None
    cutoff = max(date(2026, 12, 18), first_day + 3 * DAY)
    return next(((near, near + WEEK) for near in sorted(expiries)
                 if near >= cutoff and near.weekday() == 4 and near + WEEK in expiries), None)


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
        # Alert only on the first active daily expiry pair (today/next active
        # expiry), never on older or weekly comparison pairs.
        daily_pairs = daily_expiry_pairs(asset, chain)
        comparisons = [("Daily", *daily_pairs[0])] if daily_pairs else []
        for period, near, far in comparisons:
            limit = WEEKLY_THRESHOLDS[asset] if period == "Weekly" else THRESHOLDS[asset]
            otm_limit = WEEKLY_OTM_SPOT_DISTANCE if period == "Weekly" else (
                XAUT_OTM_SPOT_DISTANCE if asset == "XAUT" else OTM_SPOT_DISTANCE
            )
            otm_distance = spot * otm_limit
            min_otm_distance = spot * MIN_OTM_SPOT_DISTANCE
            listed = {strike for strikes in chain[near].values() for strike in strikes}
            atm = min(listed, key=lambda strike: (abs(strike - spot), strike))
            for side in ("C", "P"):
                earlier = chain[near].get(side, {})
                later = chain[far].get(side, {})
                if not SAME_STRIKE_ALERTS:
                    continue
                for strike in earlier.keys() & later.keys():
                    distance = strike - spot if side == "C" else spot - strike
                    # Telegram alerts are OTM-only; do not alert on ATM or ITM.
                    if not min_otm_distance <= distance <= otm_distance:
                        continue
                    bid = positive(earlier[strike].get("best_bid"))
                    ask = positive(later[strike].get("best_ask"))
                    if bid is not None and ask is not None and abs(bid - ask) < limit:
                        key = (asset, near, far, side, strike)
                        moneyness = "ATM" if strike == atm else ("OTM" if distance > 0 else "ITM")
                        alerts[key] = (abs(bid - ask),
                            f"{asset} Side: {'Call' if side == 'C' else 'Put'} {strike:f} "
                            f"{moneyness} · {period} · {near:%d %b} / {far:%d %b}\n"
                            f"Spot {spot:,.2f} · Bid {bid:f} − ask {ask:f} = {bid - ask:f}"
                        )
                if not CROSS_STRIKE_ALERTS:
                    continue
                for entry_strike, entry_quotes in earlier.items():
                    entry_bid = positive(entry_quotes.get("best_bid"))
                    if entry_bid is None:
                        continue
                    entry_is_not_otm = entry_strike <= spot if side == "C" else entry_strike >= spot
                    entry_distance = entry_strike - spot if side == "C" else spot - entry_strike
                    if entry_is_not_otm or entry_distance < min_otm_distance:
                        continue
                    step = CROSS_STRIKE_STEP.get(asset)
                    if step is not None:
                        max_strikes = int(CROSS_STRIKE_LIMIT[asset] / step)
                        target_strikes = [
                            entry_strike + step * index if side == "C"
                            else entry_strike - step * index
                            for index in range(1, max_strikes + 1)
                        ]
                    else:
                        target_strikes = sorted(
                            (target_strike for target_strike in later
                             if (target_strike > entry_strike if side == "C" else target_strike < entry_strike)),
                            reverse=side == "P",
                        )[:MAX_CROSS_STRIKES]
                    for target_strike in target_strikes:
                        if target_strike not in later:
                            continue
                        target_quotes = later[target_strike]
                        target_is_otm = target_strike > spot if side == "C" else target_strike < spot
                        target_distance = target_strike - spot if side == "C" else spot - target_strike
                        if not target_is_otm or target_distance < min_otm_distance:
                            continue
                        target_ask = positive(target_quotes.get("best_ask"))
                        if target_ask is None or target_ask > entry_bid:
                            continue
                        key = ("cross", asset, near, far, side, entry_strike, target_strike)
                        alerts[key] = (
                            entry_bid - target_ask,
                            f"{asset} {'Call' if side == 'C' else 'Put'} cross-strike OTM · {period} · "
                            f"{near:%d %b} / {far:%d %b}\n"
                            f"Spot {spot:,.2f} · {entry_strike:f} bid {entry_bid:f} → "
                            f"{target_strike:f} ask {target_ask:f}"
                        )
    return alerts


def pending_alerts(alerts, sent):
    return sorted(key for key, (gap, _) in alerts.items()
                  if key not in sent or 0 < sent[key] and gap <= sent[key] * FOLLOWUP_RATIO)


def send_alerts(token, chat_id, messages):
    for message in messages:
        # Keep alerts compact: omit the spot-price segment from each message.
        message = re.sub(r"Spot [^\n]*?((?:Bid|\d+(?:\.\d+)? bid))", r"\1", message)
        request = Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps({"chat_id": chat_id, "text": message}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=8) as response:
            if not json.load(response).get("ok"):
                raise ValueError("Telegram rejected the alert")


def main():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = int(os.environ["TELEGRAM_CHAT_ID"])
    sent = {}
    last_sent = {}
    last_batch = -float("inf")
    while True:
        try:
            with urlopen(f"http://127.0.0.1:{PORT}{PATH}", timeout=2) as response:
                snapshot = json.load(response)
            now = datetime.now(IST)
            if now - datetime.fromisoformat(snapshot["fetched_at"]) <= timedelta(seconds=30):
                alerts = matching_alerts(snapshot["result"], now)
                sent = {key: gap for key, gap in sent.items() if key in alerts}
                now_mono = time.monotonic()
                last_sent = {key: stamp for key, stamp in last_sent.items() if key in alerts}
                pending = [
                    key for key in pending_alerts(alerts, sent)
                    if now_mono - last_sent.get(key, -float("inf")) >= ALERT_COOLDOWN_SECONDS
                ][:25]
                if pending and time.monotonic() - last_batch >= 10:
                    last_batch = time.monotonic()
                    send_alerts(token, chat_id, [alerts[key][1] for key in pending])
                    sent.update((key, alerts[key][0]) for key in pending)
                    sent_at = time.monotonic()
                    last_sent.update((key, sent_at) for key in pending)
                    logging.warning("Sent %d spread alerts.", len(pending))
        except (OSError, ValueError, KeyError) as error:
            logging.warning("Spread alert check failed (%s).", type(error).__name__)
        time.sleep(1)


if __name__ == "__main__":
    main()
