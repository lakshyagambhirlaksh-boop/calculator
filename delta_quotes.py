"""Monitor Delta option quotes once per second using public market data."""

import argparse
import json
import os
import socket
import time
from datetime import datetime
from http.client import HTTPSConnection
from ipaddress import IPv4Address
from threading import Lock
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, Request, build_opener, urlopen


_delta_dns_lock = Lock()
_delta_dns_cache = (0.0, ())


def _delta_ipv4_addresses():
    global _delta_dns_cache
    with _delta_dns_lock:
        expires, addresses = _delta_dns_cache
        if time.monotonic() < expires:
            return addresses
        request = Request(
            "https://1.1.1.1/dns-query?name=api.india.delta.exchange&type=A",
            headers={"Accept": "application/dns-json"},
        )
        try:
            with urlopen(request, timeout=2) as response:
                records = json.load(response).get("Answer", [])
            addresses = tuple(str(IPv4Address(record["data"])) for record in records if record.get("type") == 1)
            if addresses:
                ttl = max(1, min(60, *(int(record.get("TTL", 1)) for record in records)))
                _delta_dns_cache = (time.monotonic() + ttl, addresses)
                return addresses
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return ()


def _connect_ipv4(address, timeout, source_address):
    host, port = address
    last_error = OSError(f"No IPv4 address available for {host}")
    addresses = _delta_ipv4_addresses() if host == "api.india.delta.exchange" else ()
    endpoints = [(ip, port) for ip in addresses] or [
        endpoint for _, _, _, _, endpoint in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    ]
    for endpoint in endpoints:
        connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            if source_address is not None:
                connection.bind(source_address)
            connection.connect(endpoint)
            return connection
        except OSError as error:
            connection.close()
            last_error = error
    raise last_error


class _IPv4Connection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4


class _IPv4Handler(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(_IPv4Connection, request)


_ipv4_opener = build_opener(_IPv4Handler())


def open_delta_url(request, *, timeout):
    if os.environ.get("DELTA_IPV4_ONLY") == "1":
        return _ipv4_opener.open(request, timeout=timeout)
    return urlopen(request, timeout=timeout)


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
    with open_delta_url(request, timeout=3) as response:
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
