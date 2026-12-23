"""Standalone Delta India calendar spread calculator."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from http.client import HTTPException
from ipaddress import IPv4Address
from math import erf, isfinite, log, sqrt
from pathlib import Path
from time import monotonic
from urllib.request import Request, urlopen

import altair as alt
import streamlit as st

from delta_positions import position_snapshot
from delta_quotes import fetch_quotes
from comparison_feed import PATH as COMPARISON_PATH, PORT as COMPARISON_PORT
from positions_feed import HEADER as POSITIONS_HEADER, PATH as POSITIONS_PATH, URL as POSITIONS_URL
from strategy_state import decode_strategy, load_strategy, save_strategy, strategy_key


API = "https://api.india.delta.exchange"
PUBLIC_MODE = os.environ.get("CALCULATOR_PUBLIC") == "1"
USE_POSITIONS_FEED = os.environ.get("CALCULATOR_POSITIONS_FEED") == "1"
DEFAULT_LOTS = {"ETH": 100, "XAUT": 1000}
IST = timezone(timedelta(hours=5, minutes=30))


def restore_strategy():
    if "_saved_strategy" not in st.session_state:
        try:
            st.session_state["_saved_strategy"] = load_strategy()
        except (OSError, ValueError, TypeError):
            st.session_state["_saved_strategy"] = {}
            st.session_state["_strategy_warning"] = "Could not restore the saved strategy."
    for key, value in st.session_state["_saved_strategy"].items():
        if key not in st.session_state:
            st.session_state[key] = value


def persist_strategy():
    previous = st.session_state["_saved_strategy"]
    settings = {**previous, **{key: value for key, value in st.session_state.items() if strategy_key(key)}}
    if settings == previous:
        return
    try:
        save_strategy(settings)
    except OSError:
        st.warning("Could not save the strategy locally. Your current selections are still active in this tab.")
    else:
        st.session_state["_saved_strategy"] = settings


def keep_valid_choice(key, choices, default):
    if st.session_state.get(key) not in choices:
        st.session_state[key] = default


def follow_spread_expiry(chain_key, spread_key):
    st.session_state[chain_key] = st.session_state[spread_key]


def remove_calendar(selection_key, contract):
    selections = st.session_state.get(selection_key, [])
    st.session_state[selection_key] = [selection for selection in selections if selection != contract]


def finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def positive_number(value):
    number = finite_number(value)
    return number if number is not None and number > 0 else None


def first_active_expiry(asset, now):
    rollover_hour = 21 if asset == "XAUT" else 17
    return now.date() + timedelta(days=(now.hour, now.minute) >= (rollover_hour, 31))


@st.cache_data(ttl=0.75, show_spinner=False)
def option_chains(asset_filter=None):
    markets = {}
    fetched_at = datetime.now(timezone.utc)
    if os.environ.get("CALCULATOR_COMPARISON_FEED") == "1":
        with urlopen(f"http://127.0.0.1:{COMPARISON_PORT}{COMPARISON_PATH}", timeout=0.5) as response:
            snapshot = json.load(response)
        tickers = snapshot["result"]
        fetched_at = datetime.fromisoformat(snapshot["fetched_at"])
    else:
        tickers = fetch_quotes(API, asset_filter)
        fetched_at = datetime.now(timezone.utc)
    now = datetime.now(IST)
    for ticker in tickers:
        parts = (ticker.get("symbol") or "").split("-")
        if len(parts) != 4 or parts[0] not in {"C", "P"} or ticker.get("product_trading_status") != "operational":
            continue
        option_type, asset, _, expiry_code = parts
        if asset_filter is not None and asset != asset_filter:
            continue
        strike = positive_number(ticker.get("strike_price"))
        try:
            expiry = datetime.strptime(expiry_code, "%d%m%y").date()
        except ValueError:
            continue
        if strike is not None and expiry >= first_active_expiry(asset, now):
            markets.setdefault(asset, {}).setdefault(option_type, {}).setdefault(expiry, {})[strike] = ticker
    return markets, fetched_at


def listed_expiries(option_types):
    return sorted({expiry for chain in option_types.values() for expiry in chain})


def quote(ticker, field):
    return positive_number((ticker.get("quotes") or {}).get(field))


def intrinsic(spot, strike, is_call):
    return max(spot - strike if is_call else strike - spot, 0)


def model_price(spot, strike, years, volatility, is_call):
    """Price a European option assuming zero carry and zero interest."""
    if spot == 0 or volatility == 0 or years == 0:
        return intrinsic(spot, strike, is_call)
    standard_deviation = volatility * sqrt(years)
    d1 = log(spot / strike) / standard_deviation + standard_deviation / 2
    d2 = d1 - standard_deviation

    def cdf(value):
        return (1 + erf(value / sqrt(2))) / 2

    if is_call:
        return max(spot * cdf(d1) - strike * cdf(d2), 0)
    return max(strike * cdf(-d2) - spot * cdf(-d1), 0)


def amount(value):
    return "—" if value is None else f"{value:,.8f}".rstrip("0").rstrip(".")


def show_option_chain(option_types, asset, expiry, near_expiry, far_expiry, selected_type):
    st.subheader(f"Option chain · {expiry:%d %b %Y}")
    selection_key = f"spread-selections-{asset}-{near_expiry}-{far_expiry}"
    saved = st.session_state.get(selection_key, [])
    if st.session_state.pop(f"chain-unavailable-{asset}", False):
        st.info("Choose a call or put listed at the same strike in both spread expiries.")
    st.caption("Click circles to add or remove calendars from the combined strategy.")
    calls = option_types.get("C", {})
    puts = option_types.get("P", {})
    expiry_calls, expiry_puts = calls.get(expiry, {}), puts.get(expiry, {})
    listed_strikes = sorted(expiry_calls.keys() | expiry_puts.keys())
    spot = next((price for chain in (expiry_calls, expiry_puts) for ticker in chain.values()
                 if (price := positive_number(ticker.get("spot_price"))) is not None), None)
    atm_strike = None
    if spot is not None and listed_strikes:
        atm_index = min(range(len(listed_strikes)), key=lambda i: abs(listed_strikes[i] - spot))
        atm_strike = listed_strikes[atm_index]
        if not st.toggle("Show all strikes", key=f"chain-all-strikes-{asset}"):
            listed_strikes = listed_strikes[max(0, atm_index - 4):atm_index + 5]
    live_spot(data={"api": API, "asset": asset, "initial": spot, "atm": atm_strike, "compact": True},
              key="chain-live-spot")
    eligible = {
        side: chain.get(near_expiry, {}).keys() & chain.get(far_expiry, {}).keys()
        for side, chain in (("C", calls), ("P", puts))
    }
    selected_strike = st.session_state.get(f"strike-{asset}-{selected_type}-{near_expiry}-{far_expiry}")
    rows = []
    for strike in listed_strikes:
        row = {"strike": strike}
        for code, chain in (("C", expiry_calls), ("P", expiry_puts)):
            ticker = chain.get(strike)
            if ticker is not None:
                row[code] = {
                    "ticker": {"symbol": ticker["symbol"], "quotes": ticker.get("quotes"), "greeks": ticker.get("greeks")},
                    "selectable": strike in eligible[code],
                    "selected": (code, strike) in saved,
                }
        rows.append(row)
    table_key = f"chain-{asset}-{near_expiry}-{far_expiry}-{expiry}"

    def select_contract():
        event = st.session_state.get(table_key, {}).get("contract")
        if not isinstance(event, dict):
            return
        code, strike = event.get("side"), positive_number(event.get("strike"))
        if (code not in ("C", "P") or strike not in eligible[code]
                or not any(row["strike"] == strike and code in row for row in rows)):
            st.session_state[f"chain-unavailable-{asset}"] = True
            return
        contract = (code, strike)
        selections = st.session_state.get(selection_key, []).copy()
        if contract in selections:
            selections.remove(contract)
        else:
            selections.append(contract)
        st.session_state[selection_key] = selections
        if selections:
            active_code, active_strike = contract if contract in selections else selections[-1]
            st.session_state[f"spread-type-{asset}"] = active_code
            st.session_state[f"strike-{asset}-{active_code}-{near_expiry}-{far_expiry}"] = active_strike

    live_option_chain(
        data={"api": API, "asset": asset, "expiry": expiry.strftime("%d-%m-%Y"),
              "rows": rows, "atm": atm_strike, "selectedStrike": selected_strike},
        key=table_key, default={"contract": None}, on_contract_change=select_contract,
    )


def breakeven_prices(pnl, strikes):
    if pnl(0) >= 0 or max(map(pnl, strikes)) < 0:
        return []

    def bisect(left, right):
        left_is_loss = pnl(left) < 0
        for _ in range(55):
            middle = (left + right) / 2
            if (pnl(middle) < 0) == left_is_loss:
                left = middle
            else:
                right = middle
        return (left + right) / 2

    # Between strikes the payoff is convex. Include each interval's minimum
    # so separate profit zones can have their own breakeven crossings.
    points = [0, *strikes]
    for left, right in zip(strikes, strikes[1:]):
        for _ in range(48):
            third = (right - left) / 3
            if pnl(left + third) < pnl(right - third):
                right -= third
            else:
                left += third
        points.append((left + right) / 2)
    upper = strikes[-1] * 2
    for _ in range(24):
        if pnl(upper) < 0:
            points.append(upper)
            break
        upper *= 2
    points.sort()
    roots = {point for point in points if pnl(point) == 0}
    roots.update(bisect(left, right) for left, right in zip(points, points[1:])
                 if pnl(left) * pnl(right) < 0)
    return sorted(roots)


def show_payoff_chart(pnl, asset, strikes, spot, scenario_spot, roots):
    reference_prices = [*strikes, scenario_spot, *roots]
    if spot is not None:
        reference_prices.append(spot)
    lower = min(reference_prices) * 0.85
    upper = max(reference_prices) * 1.15
    prices = sorted({lower + (upper - lower) * index / 240 for index in range(241)} | set(reference_prices))
    points = []
    for price in prices:
        value = pnl(price)
        points.append({"price": price, "pnl": value, "profit": max(value, 0), "loss": min(value, 0)})
    x = alt.X("price:Q", title=f"{asset} settlement price", scale=alt.Scale(zero=False), axis=alt.Axis(format="~s"))
    pnl_label = "Net P&L in quote currency"
    y = alt.Y("pnl:Q", title=pnl_label)
    curve = alt.Chart(alt.Data(values=points)).encode(x=x)
    areas = [
        curve.mark_area(color=color, opacity=0.22).encode(y=alt.Y(f"{field}:Q", title=pnl_label))
        for field, color in (("profit", "#0d9488"), ("loss", "#e06c65"))
    ]
    line = curve.mark_line(color="#6574d8", strokeWidth=2.5).encode(y=y)
    zero = alt.Chart(alt.Data(values=[{"pnl": 0}])).mark_rule(color="#87929e").encode(y=y)
    markers = [{"price": strike, "level": "Strike"} for strike in strikes]
    markers.extend({"price": root, "level": "Breakeven"} for root in roots)
    if spot is not None:
        markers.append({"price": spot, "level": "Current spot"})
    markers = [{**marker, "pnl": pnl(marker["price"])} for marker in markers]
    price_tooltips = [
        alt.Tooltip("price:Q", title="Settlement price", format=",.4f"),
        alt.Tooltip("pnl:Q", title="Estimated net P&L", format="+,.6f"),
    ]
    guides = alt.Chart(alt.Data(values=markers)).mark_rule(strokeDash=[4, 4]).encode(
        x=x, color=alt.Color("level:N", title=None, scale=alt.Scale(
            domain=["Current spot", "Strike", "Breakeven"], range=["#287daa", "#8665b3", "#aa7335"])),
        tooltip=[alt.Tooltip("level:N", title="Price level"), *price_tooltips],
    )
    hover = alt.selection_point(fields=["price"], nearest=True, on="pointerover, click",
                                clear="pointerout", empty=False)
    selected = curve.transform_filter(hover)
    cursor = selected.mark_rule(color="#87929e", opacity=0.7).encode(tooltip=price_tooltips)
    dot = selected.mark_point(color="#6574d8", filled=True, size=70).encode(y=y, tooltip=price_tooltips)
    readout = selected.transform_calculate(
        pnl_text="'P&L ' + format(datum.pnl, '+,.2f')"
    ).mark_text(color="#6574d8", fontWeight="bold", dy=-15).encode(y=y, text="pnl_text:N")
    hover_targets = curve.mark_point(opacity=0).encode(tooltip=price_tooltips).add_params(hover)
    st.altair_chart(alt.layer(*areas, zero, line, guides, cursor, dot, readout, hover_targets).properties(height=350),
                    width="stretch")

    if PUBLIC_MODE:
        payoff_table = st.expander("Payoff table", key="strategy-payoff-table", on_change="rerun")
    else:
        payoff_table = st.expander("Payoff table")
    with payoff_table:
        levels = [("Scenario", scenario_spot), *(("Strike", strike) for strike in strikes)]
        if spot is not None:
            levels.insert(0, ("Current spot", spot))
        levels.extend((f"Breakeven {index}", root) for index, root in enumerate(roots, 1))
        levels.extend((("Chart low", lower), ("Chart high", upper)))
        st.dataframe([{"Price level": label, "Settlement price": amount(price), "Estimated net P&L": amount(pnl(price))}
                      for label, price in sorted(levels, key=lambda level: level[1])], hide_index=True, width="stretch")


@st.cache_data(ttl=60, show_spinner=False)
def public_ip():
    try:
        with urlopen("https://api.ipify.org", timeout=3) as response:
            return str(IPv4Address(response.read(64).decode("ascii").strip()))
    except (OSError, HTTPException, ValueError):
        return "Unavailable"


def account_snapshot():
    if not USE_POSITIONS_FEED:
        return position_snapshot()
    request = Request(POSITIONS_URL, headers={POSITIONS_HEADER: "1"})
    try:
        with urlopen(request, timeout=6) as response:
            payload = json.load(response)
        return payload["positions"], payload["status"], payload["detail"]
    except (OSError, HTTPException, ValueError, KeyError):
        return None, "Temporarily unavailable", "The private positions feed is temporarily unavailable."


@st.cache_resource(show_spinner=False)
def position_executor():
    return ThreadPoolExecutor(max_workers=2, thread_name_prefix="delta-positions")


def request_position_refresh():
    st.session_state["_position_refresh_requested"] = True


def current_position_snapshot():
    now = monotonic()
    poll = st.session_state.setdefault("_position_poll", {
        "future": None, "started": -float("inf"),
        "snapshot": (None, "Awaiting Delta", "Waiting for the first positions response from Delta."),
    })
    if poll["future"] is not None and poll["future"].done():
        positions, status, detail = poll["future"].result()
        previous = poll["snapshot"][0]
        if status == "Temporarily unavailable" and previous is not None:
            positions = previous
            detail = "Delta is temporarily unavailable. Showing the last confirmed positions."
        poll["snapshot"] = positions, status, detail
        poll["future"] = None
    if poll["future"] is None and (now - poll["started"] >= 1 or st.session_state.get("_position_refresh_requested")):
        st.session_state.pop("_position_refresh_requested", None)
        poll["future"] = position_executor().submit(account_snapshot)
        poll["started"] = now
    return poll["snapshot"]


def connection_sidebar():
    account_status = None if PUBLIC_MODE else current_position_snapshot()[1]
    st.subheader("Delta Exchange India")
    if not PUBLIC_MODE:
        st.metric("Public IPv4", public_ip())
    try:
        markets, fetched_at = option_chains()
    except (OSError, ValueError):
        st.error("Market data unavailable")
    else:
        st.success("Market data connected")
        st.caption(f"Latest quote snapshot {fetched_at.astimezone(IST):%H:%M:%S} IST")
    if account_status is None:
        return
    st.caption("Positions account")
    if account_status == "Connected":
        st.success(account_status)
    else:
        st.warning(account_status)


def show_positions(markets):
    section = st.container(border=True)
    heading, actions, payoff = section.columns([4, 1.4, 1], vertical_alignment="center")
    heading.subheader("Open option positions")
    actions.button("Refresh positions", on_click=request_position_refresh)
    show_payoff = payoff.toggle("Payoff", key="open-positions-payoff")
    if USE_POSITIONS_FEED:
        positions = []
        detail = None
    else:
        positions, _, detail = current_position_snapshot()
    if positions is None:
        section.info(detail)
    elif not positions and not USE_POSITIONS_FEED:
        section.info("No open option positions.")
    else:
        if detail:
            section.caption(detail)
        symbols = {position["symbol"] for position in positions}
        tickers = [
            {"symbol": ticker["symbol"], "contract_value": ticker.get("contract_value"),
             "quotes": ticker.get("quotes") or {}}
            for types in markets.values() for chains in types.values() for strikes in chains.values()
            for ticker in strikes.values() if ticker["symbol"] in symbols
        ]
        with section:
            live_positions(data={
                "api": API,
                "endpoint": POSITIONS_PATH if USE_POSITIONS_FEED else None,
                "positions": [{"symbol": row["symbol"], "size": row["size"], "entry": row["entry"],
                               "contractValue": row.get("contractValue"), "quoteCurrency": row.get("quoteCurrency")}
                              for row in positions],
                "tickers": tickers,
            }, key="live-open-positions")
        section.caption("Running P&L uses Delta's best bid for longs and best ask for shorts. Actual fills can differ.")
    if show_payoff:
        with section:
            show_live_positions_payoff()


@st.fragment(run_every=1)
def show_live_positions_payoff():
    positions, _, detail = current_position_snapshot()
    if not positions:
        st.info(detail or "No open option positions.")
        return
    try:
        markets, _ = option_chains()
    except (OSError, ValueError):
        st.info("Waiting for Delta quotes to update the open positions payoff.")
    else:
        show_open_positions_payoff(markets, positions)


def show_open_positions_payoff(markets, positions):
    st.subheader("Open positions payoff")
    by_symbol = {position["symbol"]: position for position in positions}
    groups = {}
    spots = {}
    for asset, types in markets.items():
        for code, chain in types.items():
            by_strike = {}
            for expiry, strikes in sorted(chain.items()):
                for strike, ticker in strikes.items():
                    position = by_symbol.get(ticker["symbol"])
                    if position is None:
                        continue
                    multiplier = (positive_number(ticker.get("contract_value"))
                                  or positive_number(position.get("contractValue")))
                    entry = positive_number(position["entry"])
                    if entry is None or multiplier is None:
                        continue
                    iv = quote(ticker, "ask_iv" if position["size"] < 0 else "bid_iv")
                    exit_quote = quote(ticker, "best_ask" if position["size"] < 0 else "best_bid")
                    by_strike.setdefault(strike, []).append((expiry, position, multiplier, entry, iv, exit_quote))
                    if (spot := positive_number(ticker.get("spot_price"))) is not None:
                        spots.setdefault(asset, spot)
            for strike, legs in by_strike.items():
                for index, (near, short, short_size, sold, short_iv, short_ask) in enumerate(legs):
                    if short["size"] >= 0:
                        continue
                    for far, long, long_size, bought, iv, long_bid in legs[index + 1:]:
                        if long["size"] <= 0 or short_size != long_size or iv is None:
                            continue
                        lots = min(-short["size"], long["size"])
                        quantity = lots * short_size
                        current_pnl = ((sold - short_ask + long_bid - bought) * quantity
                                       if short_ask is not None and long_bid is not None else None)
                        groups.setdefault((asset, near, far), []).append(
                            ((code == "C", strike, quantity, (bought - sold) * quantity, iv),
                             2 * lots, current_pnl, (short_iv, iv))
                        )
    if not groups:
        st.info("No open calendar pairs can be priced. A pair needs an earlier short and later long of the same "
                "strike and option type, with entry prices, matching contract sizes, and Delta bid IV.")
        return
    asset, near, far = group = st.selectbox(
        "Open calendar expiries", sorted(groups),
        format_func=lambda group: f"{group[0]} · {group[1]:%d %b %Y} / {group[2]:%d %b %Y}",
    )
    matched = groups[group]
    included_lots = sum(row[1] for row in matched)
    open_lots = sum(abs(position["size"]) for position in positions)
    st.caption(f"Uses actual entry prices and {included_lots:,} of {open_lots:,} open lots across the matched legs.")
    current = [row[2] for row in matched]
    st.metric("Current P&L at bid/ask before fees",
              amount(sum(current)) if all(value is not None for value in current) else "—")
    pairs = [row[0] for row in matched]
    show_calendar_payoff(pairs, asset, near, far, spots.get(asset), pairs[0][1], iv_source="Delta bid IV")
    show_exit_target(pairs, [row[3] for row in matched], asset, near, far, spots.get(asset) or pairs[0][1], "positions")

live_option_chain = st.components.v2.component(
    "live_option_chain",
    html='<div class="live-chain"><div class="chain-scroll" tabindex="0" aria-label="Option chain">'
         '<table><thead></thead><tbody></tbody></table></div><p class="chain-status"></p></div>',
    js=Path(__file__).with_name("live_option_chain.js").read_text(encoding="utf-8"),
    css="""
    .chain-scroll { overflow: auto; max-height: 420px; border: 1px solid var(--st-border-color, #d5d9df);
                    border-radius: .4rem; }
    .live-chain table { width: 100%; border-collapse: collapse; font-size: .875rem; white-space: nowrap;
                        font-variant-numeric: tabular-nums; }
    .live-chain th, .live-chain td { text-align: center; padding: .25rem .45rem;
                                     border-bottom: 1px solid var(--st-border-color, #d5d9df); }
    .live-chain th { position: sticky; top: 0; background: var(--st-secondary-background-color, #eef1f5); }
    .live-chain .bid { color: #00806e; }
    .live-chain .ask { color: #b84b54; }
    .live-chain .atm { background: rgba(13, 148, 136, .22); font-weight: bold; }
    .live-chain .selected-strike { font-weight: bold; }
    .live-chain button { border: 0; background: transparent; color: #3568b0; min-width: 2rem;
                         cursor: pointer; font: inherit; }
    .chain-status { font-size: .875rem; margin: .25rem 0 0; }
    .chain-status:empty { display: none; }
    """,
)


live_spot = st.components.v2.component(
    "live_spot_price",
    html='<div class="spot-quote"><span class="spot-label"></span> <span class="spot-value"></span>'
         ' <span class="spot-note"></span></div>',
    js=Path(__file__).with_name("live_spot.js").read_text(encoding="utf-8"),
    css="""
    .spot-label, .spot-note, .spot-quote.compact { font-size: .875rem; color: var(--st-text-color); }
    .spot-value { display: block; font-size: 2rem; font-variant-numeric: tabular-nums; }
    .spot-quote.compact .spot-value { display: inline; font-size: inherit; }
    .spot-note { opacity: .7; }
    .spot-note:not(:empty)::before { content: " · "; }
    """,
)


live_positions = st.components.v2.component(
    "live_open_positions",
    html="""
    <div class="live-positions">
      <div class="positions-scroll" tabindex="0" aria-label="Open option positions">
        <table>
          <thead><tr><th>Contract</th><th>Side</th><th>Lots</th><th>Entry premium</th>
          <th>Best exit quote</th><th>Running P&amp;L before fees</th></tr></thead>
          <tbody></tbody>
        </table>
      </div>
      <p class="total-label">Total running P&amp;L before fees</p>
      <p class="position-total"></p>
      <p class="position-status"></p>
    </div>
    """,
    js=Path(__file__).with_name("live_positions.js").read_text(encoding="utf-8"),
    css="""
    .positions-scroll { overflow: auto; max-height: 360px; border-radius: .4rem;
                        border: 1px solid var(--st-border-color, #d5d9df); }
    .positions-scroll table { width: 100%; border-collapse: collapse; white-space: nowrap;
                              font-size: .875rem; font-variant-numeric: tabular-nums; }
    .positions-scroll th, .positions-scroll td { padding: .45rem .65rem; text-align: left;
                                                  border-bottom: 1px solid var(--st-border-color, #d5d9df); }
    .positions-scroll th { position: sticky; top: 0; background: var(--st-secondary-background-color, #eef1f5); }
    .positions-scroll th:nth-child(n+3), .positions-scroll td:nth-child(n+3) { text-align: right; }
    .live-positions p { margin: .5rem 0 0; }
    .live-positions p:empty { display: none; }
    .total-label, .position-status { font-size: .875rem; }
    .position-total { font-size: 1.5rem; font-variant-numeric: tabular-nums; }
    """,
)


daily_comparison = st.components.v2.component(
    "daily_expiry_comparison",
    html='<div class="daily-quotes"></div>',
    js=Path(__file__).with_name("daily_comparison.js").read_text(encoding="utf-8"),
    css="""
    .daily-quotes p { color: var(--st-text-color); opacity: .7; font-size: .875rem; margin: 0 0 .5rem; }
    .daily-quotes .futures-prices { font-size: 24px; font-weight: 600; opacity: 1; }
    .daily-quotes p:empty { display: none; }
    .daily-quotes [hidden] { display: none; }
    .asset-grid, .side-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .875rem; }
    .xaut-comparison { grid-column: 1 / -1; min-width: 0; }
    .xaut-pair-grid { display: grid; grid-template-columns: repeat(2, minmax(18rem, 1fr));
                      gap: .875rem; overflow-x: auto; }
    .daily-quotes h4 { margin: .65rem 0 .35rem; }
    .daily-quotes h5 { margin: .75rem 0 .35rem; }
    .quote-table { max-height: 360px; overflow: auto; margin-top: .25rem; border-radius: .4rem;
                   border: 1px solid var(--st-border-color, #d5d9df); }
    .quote-table table { width: 100%; border-collapse: collapse; font-size: .875rem;
                         font-variant-numeric: tabular-nums; }
    .quote-table th, .quote-table td { padding: .35rem .25rem; text-align: right;
                                      border-bottom: 1px solid var(--st-border-color, #d5d9df); }
    .quote-table th:first-child, .quote-table td:first-child { width: 1%; white-space: nowrap; }
    .quote-table th:last-child, .quote-table td:last-child { white-space: normal; }
    .spread-result { display: inline-block; padding: .1rem .3rem; border-radius: .2rem;
                     font-weight: 600; white-space: nowrap; background: #e5e7eb; color: #374151; }
    .spread-result[data-sign="positive"] { background: #d1fae5; color: #065f46; }
    .spread-result[data-sign="negative"] { background: #fee2e2; color: #991b1b; }
    .quote-table th { position: sticky; top: 0; background: var(--st-secondary-background-color, #eef1f5); }
    .quote-table .daily-atm { background: rgba(13, 148, 136, .22); font-weight: bold; }
    @media (max-width: 760px) {
        .asset-grid, .xaut-pair-grid { grid-template-columns: minmax(0, 1fr); }
    }
    """,
)


def show_daily_comparison():
    st.subheader("Expiry comparisons")
    daily_comparison(data={"api": API}, key="daily-comparison")


def main():
    st.set_page_config(page_title="Calendar Spread Calculator", layout="wide", initial_sidebar_state="expanded")
    st.html('<style>[data-testid="stStatusWidget"] { visibility: hidden; }</style>')
    st.title("Calendar Spread Calculator")
    if warning := st.session_state.pop("_strategy_warning", None):
        st.warning(warning)
    st.caption("Delta Exchange India market data · Sell the earlier option and buy the later option at the same strike.")

    market, side, refresh = st.columns([2, 2, 1], vertical_alignment="bottom")
    if refresh.button("Refresh quotes"):
        option_chains.clear()
    with st.sidebar:
        connection_sidebar()
    try:
        markets, _ = option_chains()
    except (OSError, ValueError):
        markets = {}
        st.error("Delta market data is unavailable. Try refreshing quotes.")
    else:
        if markets:
            show_calculator(markets, market, side)
        else:
            st.info("Delta returned no listed options.")
    show_daily_comparison()
    if not PUBLIC_MODE:
        show_positions(markets)


def show_calculator(markets, market, side):
    assets = sorted(markets)
    keep_valid_choice("underlying", assets, "ETH" if "ETH" in markets else assets[0])
    asset = market.selectbox("Underlying", assets, key="underlying")
    option_types = markets[asset]
    option_key = f"spread-type-{asset}"
    keep_valid_choice(option_key, option_types, min(option_types))
    option_type = side.radio("Option type", sorted(option_types), horizontal=True,
                             format_func={"C": "Call", "P": "Put"}.__getitem__, key=option_key)
    chains = option_types[option_type]
    expiries = listed_expiries(option_types)
    expiry_key = f"chain-expiry-{asset}"
    near_key, far_key = f"spread-near-{asset}", f"spread-far-{asset}"
    if len(expiries) >= 2:
        keep_valid_choice(near_key, expiries[:-1], expiries[0])
    chain_default = st.session_state[near_key] if len(expiries) >= 2 else expiries[0]
    chain_scope_key = f"_chain-default-{asset}"
    if st.session_state.get(chain_scope_key, chain_default) != chain_default:
        st.session_state[expiry_key] = chain_default
    st.session_state[chain_scope_key] = chain_default
    keep_valid_choice(expiry_key, expiries, chain_default)
    expiry = st.pills(f"All Delta expiries ({len(expiries)})", expiries, required=True,
                      format_func=lambda date: date.strftime("%d %b %y"), key=expiry_key, wrap=True)
    if len(expiries) < 2:
        show_option_chain(option_types, asset, expiry, None, None, option_type)
        st.info("Delta lists one expiry for this asset. A calendar spread needs two.")
        return

    st.subheader("Spread legs")
    earlier, later = st.columns(2)
    near_expiry = earlier.selectbox("Earlier expiry · Sell", expiries[:-1], format_func=str, key=near_key,
                                    on_change=follow_spread_expiry, args=(expiry_key, near_key))
    later_expiries = [date for date in expiries if date > near_expiry]
    keep_valid_choice(far_key, later_expiries, later_expiries[0])
    far_expiry = later.selectbox("Later expiry · Buy", later_expiries, format_func=str, key=far_key,
                                 on_change=follow_spread_expiry, args=(expiry_key, far_key))
    near_chain, far_chain = chains.get(near_expiry, {}), chains.get(far_expiry, {})
    strikes = sorted(near_chain.keys() & far_chain.keys())
    if not strikes:
        show_option_chain(option_types, asset, expiry, near_expiry, far_expiry, option_type)
        st.info("These expiries have no common strikes. Select a different expiry pair.")
        return

    spot = next((price for ticker in near_chain.values()
                 if (price := positive_number(ticker.get("spot_price"))) is not None), None)
    default_strike = min(strikes, key=lambda strike: abs(strike - spot)) if spot is not None else strikes[0]
    strike_column, spot_column = st.columns(2)
    strike_key = f"strike-{asset}-{option_type}-{near_expiry}-{far_expiry}"
    if st.session_state.get(strike_key) not in strikes:
        st.session_state[strike_key] = default_strike
    strike = strike_column.selectbox("Strike", strikes, format_func=amount, key=strike_key)
    with spot_column:
        live_spot(data={"api": API, "asset": asset, "initial": spot, "atm": None, "compact": False},
                  key="spread-live-spot")

    show_option_chain(option_types, asset, expiry, near_expiry, far_expiry, option_type)

    selection_key = f"spread-selections-{asset}-{near_expiry}-{far_expiry}"
    contracts = st.session_state.get(selection_key, [])
    if not contracts:
        st.info("Select a call or put calendar in the option chain to calculate its payoff.")
        return
    st.subheader(f"Strategy · {2 * len(contracts)} legs")
    st.caption("Quantity is in lots and applies to both legs of each calendar pair.")
    sized_contracts = []
    for code, selected_strike in contracts:
        option_label = "Call" if code == "C" else "Put"
        contract_label = f"{option_label} {amount(selected_strike)}"
        control_key = f"{selection_key}-{code}-{selected_strike}"
        lots_key = f"{control_key}-lots"
        st.session_state.setdefault(lots_key, DEFAULT_LOTS.get(asset, 1))
        quantity_column, remove_column = st.columns([8, 1], vertical_alignment="bottom")
        lots = quantity_column.number_input(f"{contract_label} quantity (lots per leg)",
                                            min_value=1, step=1, key=lots_key)
        remove_column.button("×", key=f"remove-{control_key}", help=f"Remove {contract_label} calendar",
                             on_click=remove_calendar, args=(selection_key, (code, selected_strike)),
                             width="stretch")
        sized_contracts.append((code, selected_strike, lots))
    show_live_strategy(asset, near_expiry, far_expiry, strike, sized_contracts)


@st.fragment(run_every=1)
def show_live_strategy(asset, near_expiry, far_expiry, strike, contracts):
    try:
        markets, _ = option_chains(asset)
    except (OSError, ValueError):
        st.info("Waiting for Delta quotes to update your strategy.")
        return
    option_types = markets.get(asset, {})
    pairs = []
    exit_ivs = []
    rows = []
    spot = None
    for code, selected_strike, lots in contracts:
        chain = option_types.get(code, {})
        near = chain.get(near_expiry, {}).get(selected_strike, {})
        far = chain.get(far_expiry, {}).get(selected_strike, {})
        sell_bid, buy_ask = quote(near, "best_bid"), quote(far, "best_ask")
        spot = positive_number(near.get("spot_price")) or spot
        rows.extend([
            {"Side": side_name, "Contract": ticker.get("symbol", "Unavailable"), "Lots": lots,
             "Entry quote": amount(premium)}
            for side_name, ticker, premium in (("Sell earlier", near, sell_bid), ("Buy later", far, buy_ask))
        ])
        multiplier = positive_number(near.get("contract_value"))
        if (sell_bid is None or buy_ask is None or multiplier is None
                or multiplier != positive_number(far.get("contract_value"))):
            continue
        quantity = lots * multiplier
        market_iv = quote(far, "mark_iv") or positive_number(far.get("mark_vol"))
        pairs.append((code == "C", selected_strike, quantity, (buy_ask - sell_bid) * quantity, market_iv))
        exit_ivs.append((quote(near, "ask_iv") or quote(near, "mark_iv") or positive_number(near.get("mark_vol")),
                         quote(far, "bid_iv") or market_iv))
    st.dataframe(rows, hide_index=True, width="stretch")
    if len(pairs) != len(contracts):
        st.info("Every pair needs matching contract sizes, an earlier bid, and a later ask. Remove any unavailable selection to price the remaining pairs.")
        return

    debit = sum(pair[3] for pair in pairs)
    st.metric("Entry debit before fees" if debit >= 0 else "Entry credit before fees", amount(abs(debit)))

    st.subheader("Combined payoff at the earlier expiry")
    if any(pair[4] is None for pair in pairs):
        st.info("Waiting for Delta mark IV for a later option. Remove that pair to price the remaining selections.")
        return
    show_calendar_payoff(pairs, asset, near_expiry, far_expiry, spot, strike)
    show_exit_target(pairs, exit_ivs, asset, near_expiry, far_expiry, spot or strike, "strategy")


exit_target = st.components.v2.component(
    "exit_target",
    html="""<div class="exit-fields">
      <label>Exit date (IST)<input type="date"></label>
      <label>Exit time (IST)<input type="time"></label>
      <label><span></span><input type="text" inputmode="decimal"></label>
    </div><p role="status"></p>
    <style>
      .exit-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: .8rem; }
      .exit-fields label { display: grid; gap: .35rem; min-width: 0; }
      .exit-fields input { width: 100%; box-sizing: border-box; padding: .5rem; border-radius: .4rem;
        border: 1px solid var(--st-border-color, #d5d9df); color: inherit;
        background: var(--st-secondary-background-color, #eef1f5); font: inherit; }
    </style>""",
    js=Path(__file__).with_name("exit_target.js").read_text(encoding="utf-8"),
)


def show_exit_target(pairs, exit_ivs, asset, near_expiry, far_expiry, price, section):
    st.subheader("Early exit target")
    expiry_time = time(21 if asset == "XAUT" else 17, 30)
    near_close = datetime.combine(near_expiry, expiry_time, IST)
    far_close = datetime.combine(far_expiry, expiry_time, IST)
    now = datetime.now(IST)
    earliest = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if earliest >= near_close:
        st.info("The earlier leg is too close to expiry for a future exit target.")
        return
    default = min(earliest + timedelta(hours=1), near_close - timedelta(minutes=1))
    exit_target(data={
        "asset": asset, "price": price, "defaultTarget": default.isoformat(timespec="minutes")[:16],
        "nearClose": near_close.isoformat(), "farClose": far_close.isoformat(),
        "pairs": pairs, "ivs": exit_ivs, "section": section,
        "endpoint": COMPARISON_PATH if os.environ.get("CALCULATOR_COMPARISON_FEED") == "1" else None,
        "api": API, "nearCode": near_expiry.strftime("%d%m%y"), "farCode": far_expiry.strftime("%d%m%y"),
    }, key=f"exit-target-{section}-{asset}-{near_expiry}-{far_expiry}")
    st.caption("Black–Scholes estimate using current Delta implied volatility held constant. Actual exit quotes can differ.")


def show_calendar_payoff(pairs, asset, near_expiry, far_expiry, spot, strike, *, iv_source="Delta mark IV"):
    debit = sum(pair[3] for pair in pairs)
    scenario_spot = spot if spot is not None else strike
    years = (far_expiry - near_expiry).days / 365

    def pnl(settlement_price):
        time_value = sum(
            (model_price(settlement_price, price, years, volatility_value, call)
             - intrinsic(settlement_price, price, call)) * quantity
            for call, price, quantity, _, volatility_value in pairs
        )
        return time_value - debit

    strategy_strikes = sorted({pair[1] for pair in pairs})
    best_strike = max(strategy_strikes, key=pnl)
    best_pnl = pnl(best_strike)
    worst_pnl = pnl(0)
    best, worst, scenario = st.columns(3)
    best.metric("Estimated max profit", amount(max(best_pnl, 0)))
    best.caption(f"Best-case P&L {amount(best_pnl)} at settlement {amount(best_strike)}")
    worst.metric("Estimated max loss", amount(max(-worst_pnl, 0)))
    worst.caption(f"Worst-case P&L {amount(worst_pnl)} when remaining time value is zero")
    scenario.metric("Estimated expiry P&L at current spot" if spot is not None else "Estimated expiry P&L at selected strike",
                    amount(pnl(scenario_spot)))
    roots = breakeven_prices(pnl, strategy_strikes)
    st.caption("Breakeven prices · " + (" / ".join(map(amount, roots)) if roots else "No breakeven crossings"))
    show_payoff_chart(pnl, asset, strategy_strikes, spot, scenario_spot, roots)
    st.caption("Payoff estimates exclude fees. Earlier options settle at intrinsic value. Later options use "
               f"Black–Scholes with {iv_source}, zero interest, and zero carry.")


public_strategy_storage = st.components.v2.component(
    "public_strategy_storage",
    html="<span hidden></span>",
    js="""export default function ({ data, setStateValue }) {
        const key = "calendar-spread-calculator.strategy.v1";
        if (data.load) {
            let saved = "{}";
            try { saved = localStorage.getItem(key) ?? saved; } catch {}
            setStateValue("saved", saved);
        } else {
            try { localStorage.setItem(key, data.settings); } catch {}
        }
    }""",
)


def public_main():
    component_key = "public-strategy-storage"
    if "_public_strategy" not in st.session_state:
        saved = st.session_state.get(component_key, {}).get("saved")
        if saved is None:
            public_strategy_storage(data={"load": True}, default={"saved": None}, key=component_key,
                                    on_saved_change=lambda: None)
            return
        try:
            st.session_state["_public_strategy"] = decode_strategy(json.loads(saved))
        except (ValueError, TypeError):
            st.session_state["_public_strategy"] = {}
    settings = st.session_state["_public_strategy"]
    for key, value in settings.items():
        if key not in st.session_state:
            st.session_state[key] = value
    main()
    settings.update({key: value for key, value in st.session_state.items() if strategy_key(key)})
    public_strategy_storage(data={"settings": json.dumps(settings, default=date.isoformat, allow_nan=False)},
                            default={"saved": None}, key=component_key, on_saved_change=lambda: None)


if __name__ == "__main__":
    if PUBLIC_MODE:
        public_main()
    else:
        restore_strategy()
        try:
            main()
        finally:
            persist_strategy()
