"""Persist local calculator selections across Streamlit sessions."""

import json
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile


STATE_FILE = Path(__file__).with_name(".calendar-strategy.json")
DATE_PREFIXES = ("chain-expiry-", "spread-near-", "spread-far-")
STATE_PREFIXES = DATE_PREFIXES + ("spread-type-", "strike-", "spread-selections-", "chain-all-strikes-")


def strategy_key(key):
    return key in {"underlying", "strategy-payoff-table"} or key.startswith(STATE_PREFIXES)


def load_strategy():
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return decode_strategy(raw)


def decode_strategy(raw):
    if not isinstance(raw, dict):
        raise ValueError("Invalid local strategy settings")
    settings = {}
    for key, value in raw.items():
        if not strategy_key(key):
            continue
        if key.startswith(DATE_PREFIXES):
            value = date.fromisoformat(value)
        elif key.startswith("spread-selections-") and not key.endswith("-lots"):
            value = [(code, strike) for code, strike in value if code in ("C", "P")]
        settings[key] = value
    return settings


def save_strategy(settings):
    content = json.dumps(settings, default=date.isoformat, allow_nan=False)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE_FILE.parent,
                                prefix=".calendar-strategy.", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        temporary.replace(STATE_FILE)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
