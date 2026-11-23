"""The 5-minute and 15-minute windows, kept apart: one paper account for each window length.

Each paper account (the live model, the late favourite, the market maker, the AI, ...) trades
the 5-minute and the 15-minute windows as two separate accounts, each with its own balance and
its own trades, in data/<account>/5m/ and data/<account>/15m/. `ByHorizon` holds them and is
used like one account: a call about a window goes to its length's own account, and `summary`
gives each length's separately.

Before 2026-11-21 each account kept both lengths in one file, data/<account>/trades.jsonl.
`split_folder` moves those rows, once, into the two folders by window length, and keeps the old
file as trades-before-split.jsonl.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

LENGTHS = ("5m", "15m")


def horizon_of(slug: str) -> str | None:
    """'cpc-btc-updown-15m-2026-11-18-0600z' -> '15m'."""
    parts = slug.split("-")
    return parts[3] if len(parts) > 3 else None


def split_folder(folder: Path, horizons: Iterable[str] = LENGTHS) -> bool:
    """Move an account's combined trades.jsonl into one folder per window length, once. Rows
    for other lengths stay only in the kept copy. True if it moved anything."""
    combined = folder / "trades.jsonl"
    if not combined.exists():
        return False
    horizons = tuple(horizons)
    rows: dict[str, list[str]] = defaultdict(list)
    with combined.open() as f:
        for line in f:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # a line cut off by a crash
            h = row.get("h") or horizon_of(row.get("slug", ""))
            if h in horizons:
                rows[h].append(line if line.endswith("\n") else line + "\n")
    for h in horizons:
        target = folder / h / "trades.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        after = target.read_text() if target.exists() else ""  # rows written since: keep them
        tmp = target.with_suffix(".tmp")
        tmp.write_text("".join(rows[h]) + after)
        os.replace(tmp, target)
    combined.rename(folder / "trades-before-split.jsonl")
    return True


def open_split(folder: Path, make: Callable[[Path], Any],
               horizons: Iterable[str] = LENGTHS) -> ByHorizon:
    """One account per window length, from `make(folder / length)`, after moving any combined
    file into the per-length folders."""
    horizons = tuple(horizons)
    split_folder(folder, horizons)
    return ByHorizon({h: make(folder / h) for h in horizons})


class ByHorizon:
    """One account for each window length, used as one. Works for `paper.Paper` (the accounts
    that buy at the market's price) and `making.MakerAccount` (the ones that rest orders)."""

    def __init__(self, accounts: Mapping[str, Any]):
        self.accounts = dict(accounts)

    def get(self, horizon: str) -> Any | None:
        return self.accounts.get(horizon)

    def of(self, slug: str) -> Any | None:
        return self.accounts.get(horizon_of(slug) or "")

    @property
    def rules(self):
        return next(iter(self.accounts.values())).rules

    @property
    def open(self) -> dict:
        """Every length's open positions, by window (read-only)."""
        return {slug: p for a in self.accounts.values() for slug, p in a.open.items()}

    @property
    def traded(self) -> set[str]:
        return set().union(*(a.traded for a in self.accounts.values()))

    # Paper (buying at the market's price)

    def consider(self, now: float, market, *args, **kwargs):
        account = self.accounts.get(market.horizon)
        return account.consider(now, market, *args, **kwargs) if account else None

    def consider_late(self, now: float, market):
        account = self.accounts.get(market.horizon)
        return account.consider_late(now, market) if account else None

    def consider_snap(self, now: float, market, move):
        account = self.accounts.get(market.horizon)
        return account.consider_snap(now, market, move) if account else None

    def stop_out(self, now: float, slug: str, price: float, theta: float):
        account = self.of(slug)
        return account.stop_out(now, slug, price, theta) if account else None

    def arrive(self, now: float, markets: Iterable) -> list:
        """Orders on their way reach the exchange: each length's account at its own windows'
        prices (`Paper.arrive`)."""
        markets = list(markets)
        done = []
        for h, account in self.accounts.items():
            done += account.arrive(now, [m for m in markets if m.horizon == h])
        return done

    # MakerAccount (resting orders)

    def quote(self, now: float, slug: str, horizon: str, end: int, fair, book) -> list:
        account = self.accounts.get(horizon)
        return account.quote(now, slug, horizon, end, fair, book) if account else []

    def on_trades(self, rows: Iterable[Mapping]) -> list:
        """The stream's trades: each length's account gets its own windows' trades."""
        by: dict[str, list] = defaultdict(list)
        for r in rows:
            by[horizon_of(r.get("slug", "")) or ""].append(r)
        made: list = []
        for h, account in self.accounts.items():
            if by.get(h):
                made += account.on_trades(by[h])
        return made

    def working(self, slug: str) -> dict | None:
        account = self.of(slug)
        return account.working(slug) if account else None

    # Both

    def settle(self, slug: str, outcome: str, now: float):
        account = self.of(slug)
        return account.settle(slug, outcome, now) if account else None

    def settle_from(self, outcomes: Mapping[str, str], now: float) -> list:
        return [r for a in self.accounts.values() for r in a.settle_from(outcomes, now)]

    def summary(self, up_mids: Mapping[str, float] | None = None) -> dict[str, dict]:
        """Each length's summary, separately: {"5m": {...}, "15m": {...}}."""
        return {h: a.summary(up_mids) for h, a in self.accounts.items()}


# The research reports: one per window length

LENGTH_NAMES = {"5m": "5-minute", "15m": "15-minute"}


def add_length_arg(parser) -> None:
    """A report command's --length option."""
    parser.add_argument("--length", choices=(*LENGTHS, "both"), default="both",
                        help="the window length to study (default: each, in its own report)")


def lengths(arg: str) -> tuple[str, ...]:
    return LENGTHS if arg == "both" else (arg,)


def save_report(data: Path, name: str, summary: dict, text: str) -> Path:
    """Save a report for one window length as data/reports/<name>-<length>-DATE.txt and
    <name>-<length>-latest.json (the app reads the latter)."""
    from polybtc.calibrate import save

    h = summary.get("horizon")
    if h:
        text = f"{LENGTH_NAMES[h]} windows only (each window length has its own report)\n\n{text}"
    return save(data, f"{name}-{h}" if h else name, text, summary)


def run_reports(data: Path, which: Iterable[str], analyze: Callable[..., dict],
                render: Callable[[dict], str], name: str,
                say: Callable[[str], None] = print) -> None:
    """A report command: analyze, print and save each window length's report in turn."""
    for h in which:
        say(f"\n{LENGTH_NAMES[h]} windows")
        summary = analyze(data, say=say, horizon=h)
        text = render(summary)
        say("")
        say(text)
        say(f"\nSaved {save_report(data, name, summary, text)}")
