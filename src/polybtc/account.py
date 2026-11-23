"""polybtc-account: checks your Polymarket US API keys. It only reads; nothing here can trade.

    uv run polybtc-account check    your balance, your positions, and the live market stream

The keys come from the project's .env file (see auth.py). This prints what Polymarket says
about your account and whether the live WebSocket works, never the keys themselves.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx

from polybtc.auth import Keys, KeysError, env_file_open_to_others, load_keys
from polybtc.stream import MarketStream
from polybtc.windows import window_at

API = "https://api.polymarket.us"
PROJECT = Path(__file__).resolve().parents[2]


class AccountError(Exception):
    pass


class AccountClient:
    """Signed, read-only requests to Polymarket US's account and portfolio endpoints."""

    def __init__(self, keys: Keys, http: httpx.Client | None = None):
        self.keys = keys
        self.http = http or httpx.Client(base_url=API, timeout=15.0,
                                         headers={"User-Agent": "polybtc/0.1"})

    def _get(self, path: str) -> dict:
        response = self.http.get(path, headers=self.keys.headers("GET", path))
        if response.status_code == 401:
            raise AccountError("Polymarket refused the keys (401). Check the key ID and secret in "
                               ".env, and that the Mac's clock is right.")
        if response.status_code != 200:
            raise AccountError(f"GET {path}: HTTP {response.status_code} {response.text[:200]}")
        return response.json()

    def balances(self) -> list[dict]:
        return self._get("/v1/account/balances").get("balances") or []

    def positions(self) -> dict:
        return self._get("/v1/portfolio/positions")

    def close(self) -> None:
        self.http.close()


def _money(x) -> str:
    try:
        return f"${float(x):,.2f}"
    except (TypeError, ValueError):
        return "-"


def stream_check(keys: Keys, seconds: float = 8.0, say=print) -> bool:
    """Connect to the live market stream for the open 15-minute window for a few seconds."""
    slug = window_at("15m", time.time()).slug
    stream = MarketStream(keys)
    stream.watch([slug])
    stream.start()
    try:
        deadline = time.time() + seconds
        while time.time() < deadline:
            time.sleep(0.25)
        book = stream.book(slug)
        state = stream.state()
        trades = stream.drain_trades()
    finally:
        stream.stop()
    if book is None:
        say(f"  Live stream: no book received ({state['problem'] or 'no messages'})")
        return False
    bid = f"{book.best_bid * 100:.0f}c" if book.best_bid is not None else "-"
    ask = f"{book.best_ask * 100:.0f}c" if book.best_ask is not None else "-"
    size = f"{book.asks[0].qty:,.0f}" if book.asks else "-"
    say(f"  Live stream: working. {state['messages']} messages in {seconds:.0f} s; the 15-minute "
        f"window's Up is {bid} / {ask} ({size} contracts offered); {len(trades)} trades seen")
    return True


def check(project: Path = PROJECT, say=print) -> int:
    keys = load_keys(project)
    if keys is None:
        say("No API keys found. Put these two lines in a file named .env in the project folder:")
        say("  POLYMARKET_US_KEY_ID=your-key-id")
        say("  POLYMARKET_US_SECRET_KEY=your-secret-key")
        return 1
    if env_file_open_to_others(project):
        say("Note: other users on this Mac can read .env. To fix: chmod 600 .env")
    client = AccountClient(keys)
    try:
        balances = client.balances()
        positions = client.positions()
    except (AccountError, KeysError) as e:
        say(f"Keys found, but they didn't work: {e}")
        return 1
    except httpx.HTTPError as e:
        say(f"Couldn't reach Polymarket: {e!r}")
        return 1
    finally:
        client.close()
    say("Keys work. Polymarket US says:")
    if not balances:
        say("  Balance: none on record yet (the account probably hasn't been funded; the live "
            "data doesn't need it)")
    for b in balances:
        say(f"  Balance {_money(b.get('currentBalance'))}, buying power "
            f"{_money(b.get('buyingPower'))}, in open orders {_money(b.get('openOrders'))}")
    held = positions.get("positions")
    count = len(held) if isinstance(held, list | dict) else 0
    say(f"  Open positions: {count}")
    ok = stream_check(keys, say=say)
    say("Nothing was bought or sold: this only reads.")
    if ok:
        say("Restart the recorder so it uses the live stream:  uv run polybtc-service install")
    return 0 if ok else 2


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["check"])
    parser.parse_args(argv)
    sys.exit(check())


if __name__ == "__main__":
    main()
