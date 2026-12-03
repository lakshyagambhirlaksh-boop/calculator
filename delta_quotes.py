"""Monitor Delta option quotes once per second using public market data."""

import argparse
import json
import time
from datetime import datetime
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def fetch_quotes(api, underlying=None, *, include_futures=False):
    contract_types = "call_options,put_options"
    if include_futures:
        contract_types += ",perpetual_futures"
    return fetch_tickers(api, contract_types, underlying)


def fetch_tickers(api, contract_types, underlying=None):
    params = {"contract_types": contract_types}
    if underlying is not None:
        params["underlying_asset_symbols"] = underlying
    query = urlencode(params)
    request = Request(
        f"{api}/v2/tickers?{query}",
        headers={"Accept": "application/json", "User-Agent": "delta-option-monitor/1.0"},
    )
    with urlopen(request, timeout=3) as response:
        payload = json.load(response)
    if not payload.get("success") or not isinstance(payload.get("result"), list):
        raise ValueError("Delta returned an invalid ticker response")
    return payload["result"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--underlying", default="BTC,ETH,XAUT",
        help="One underlying or a comma-separated list (default: BTC,ETH,XAUT)",
    )
    parser.add_argument("--symbol", help="Show only this Delta option symbol")
    parser.add_argument("--api", default="https://api.india.delta.exchange")
    args = parser.parse_args()
    underlyings = ",".join(symbol.strip().upper() for symbol in args.underlying.split(","))

    while True:
        started = time.monotonic()
        try:
            quotes = fetch_quotes(args.api.rstrip("/"), underlyings)
            if args.symbol:
                quotes = [quote for quote in quotes
                          if quote.get("symbol") == args.symbol.upper()]
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            if not quotes:
                print(f"{stamp} No matching option quotes", flush=True)
            else:
                for quote in quotes:
                    book = quote.get("quotes") or {}
                    print(
                        f"{stamp} {quote.get('symbol')} bid={book.get('best_bid')} "
                        f"ask={book.get('best_ask')}",
                        flush=True,
                    )
        except (URLError, TimeoutError, ValueError) as error:
            print(f"Delta quote refresh failed: {error}", flush=True)
        time.sleep(max(0, 1 - (time.monotonic() - started)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
