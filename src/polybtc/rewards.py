"""Liquidity rewards on the BTC 1-day window, and a paper maker that tries to earn them.

Polymarket US pays a pool for each daily BTC Up or Down window ($400 when checked on
2026-11-18; polymarket.us/rewards, and the public gateway.polymarket.us/v1/incentives), shared
among the orders resting near the best prices. The 5-minute, 15-minute and hourly windows have
none. How it's shared (docs.polymarket.us/incentives/liquidity.md), each second:

- on each side of the book, the exchange walks out from the best price adding up resting
  orders until their size reaches the target (10,000 contracts). Each of those orders scores
  its size x discount^(ticks from the best price) (discount 0.3: a tick back scores 30%, two
  ticks 9%); orders beyond the target score nothing. Each side's scores share 1.0.
- with a max spread (3c), both sides must reach the target, and the prices where they do must
  each be within the max spread of the midpoint of the two, or nobody is paid for that second
  (it isn't given to the other seconds either).
- every second weighs the same. Rewards under $1 aren't paid.

The page doesn't say how a second's money is split between the two sides, so this takes half
each: a second pays pool / seconds in the window x (bid share + ask share) / 2.

What it costs is being filled: an order at the best price is the first one a seller (or buyer)
reaches, and they're often selling because the price is about to fall. The taker fee helps
(2.3c a contract at 57c, so a taker needs the price to be well past ours to profit), but only
a recording can say. `RewardAccount` is the paper maker: `making.REWARD_MAKER_RULES` quotes
(1,000 contracts at the best bid and the best ask), `making.MakerWindow` simulates the fills
against the live stream's trades and books, and each second it's credited the share its
orders would have scored. The recorder runs it with the live stream (data/paper-rewards/), and
writes the book's top levels each second to data/DAY/rewards.jsonl.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from polybtc.api import Book
from polybtc.making import REWARD_MAKER_RULES, TICK, MakerAccount, MakerRules

NEW_YORK = ZoneInfo("America/New_York")
DAILY_CLOSE = time(17, 0)  # the daily window runs from 5 pm New York time to 5 pm the next day
PROGRAMS_PATH = "/v1/incentives"
PROGRAMS_QUERY = {"pageSize": "20", "query": "btc-updown-1d", "statuses": "active"}
DAY_SECONDS = 86400
FLUSH_EVERY = 60  # seconds of rewards added up into one saved row
MAX_SPAN = 5.0  # seconds one scoring may stand for, when the recorder skipped some
MIN_PAYOUT = 1.0  # dollars: a window's rewards below this aren't paid
EPS = 1e-9


@dataclass(frozen=True)
class Program:
    """One market's liquidity program, as the incentives endpoint gives it."""

    slug: str
    pool: float  # dollars for the whole event (the daily window)
    target: float  # contracts each side must reach
    max_spread: float | None  # dollars from the midpoint, or None for no such rule
    discount: float  # each tick back from the best price scores this much less
    period: str = ""

    def per_second(self, seconds: int = DAY_SECONDS) -> float:
        return self.pool / seconds


def parse_programs(data: Mapping) -> list[Program]:
    out = []
    for p in data.get("programs") or []:
        for period in p.get("timePeriods") or []:
            if period.get("status", "active") != "active":
                continue
            spread = period.get("maxSpread")
            out.append(Program(p["marketSlug"], float(period["rewardPool"]),
                               float(period["targetSize"]),
                               None if spread in (None, "") else float(spread),
                               float(period.get("discountFactor") or 0.3),
                               period.get("period", "")))
    return out


def daily_start(now: float) -> int:
    """When the daily window open at `now` began: the latest 5 pm in New York (22:00 UTC in
    winter, 21:00 in summer)."""
    local = datetime.fromtimestamp(now, NEW_YORK)
    start = datetime.combine(local.date(), DAILY_CLOSE, NEW_YORK)
    if start > local:
        start = datetime.combine(local.date() - timedelta(days=1), DAILY_CLOSE, NEW_YORK)
    return int(start.timestamp())


def daily_slug(start: int) -> str:
    return f"cpc-btc-updown-1d-{datetime.fromtimestamp(start, UTC):%Y-%m-%d-%H%M}z"


def daily_end(start: int) -> int:
    """5 pm New York the next day (23 or 25 hours on the days the clocks change)."""
    local = datetime.fromtimestamp(start, NEW_YORK)
    return int(datetime.combine(local.date() + timedelta(days=1), DAILY_CLOSE,
                                NEW_YORK).timestamp())


def start_of_daily(slug: str) -> int | None:
    """The start of the daily window a slug names, or None if it isn't one."""
    prefix = "cpc-btc-updown-1d-"
    if not slug.startswith(prefix) or not slug.endswith("z"):
        return None
    try:
        start = datetime.strptime(slug[len(prefix):-1], "%Y-%m-%d-%H%M").replace(tzinfo=UTC)
    except ValueError:
        return None
    return int(start.timestamp())


def levels(side: Iterable) -> list[tuple[float, float]]:
    return [(lv.price, lv.qty) for lv in side]


def reward_share(bids: list[tuple[float, float]], asks: list[tuple[float, float]],
                 target: float, max_spread: float | None, discount: float,
                 mine: Mapping[str, tuple[float, float]] | None = None,
                 tick: float = TICK) -> dict:
    """One second's scoring (see the module's notes). `bids` and `asks` are (price, size),
    best first, each level taken as one order. `mine`: side -> (price, size) of an extra order
    of ours, placed last in line at its price. Returns our share of each side's score
    ("bid", "ask"), whether the second paid anyone ("qualifies"), and where each side reached
    the target ("reached")."""
    mine = mine or {}
    out: dict = {"qualifies": True, "bid": 0.0, "ask": 0.0, "reached": {}}
    for side, book in (("bid", bids), ("ask", asks)):
        away = -1 if side == "bid" else 1
        orders = [(price, qty, False) for price, qty in book]
        if side in mine and mine[side][1] > EPS:
            orders.append((mine[side][0], mine[side][1], True))
        if not orders:
            out["qualifies"] = False
            continue
        orders.sort(key=lambda o: (away * o[0], o[2]))  # best first; ours last at its price
        best = orders[0][0]
        total = score = ours = 0.0
        for price, qty, is_mine in orders:
            if total >= target:
                break
            points = qty * discount ** round(abs(price - best) / tick)
            score += points
            ours += points if is_mine else 0.0
            total += qty
            if total >= target:
                out["reached"][side] = price
        if total < target:
            out["qualifies"] = False
        out[side] = ours / score if score else 0.0
    if out["qualifies"] and max_spread is not None:
        bid, ask = out["reached"]["bid"], out["reached"]["ask"]
        mid = (bid + ask) / 2
        if max(mid - bid, ask - mid) > max_spread + EPS:
            out["qualifies"] = False
    return out


class RewardAccount(MakerAccount):
    """The paper maker for the daily window's rewards: `MakerAccount`'s fills and settlement,
    plus the rewards its resting orders would have earned.

    Extra rows in folder/trades.jsonl, one a minute while quoting:
      {"type": "reward", "t", "slug", "seconds", "paid", "dollars", "bid", "ask"}
    (seconds counted, seconds that paid anyone, dollars earned, and the mean share of each
    side's score).
    """

    def __init__(self, folder: Path | None = None, rules: MakerRules = REWARD_MAKER_RULES,
                 start: float = 5000.0, read_only: bool = False, keep_fills: int | None = 2000):
        self.earned: dict[str, float] = {}  # slug -> dollars of rewards
        self.counted: dict[str, list[float]] = {}  # slug -> [seconds, paid, bid sum, ask sum]
        self.pending: dict | None = None  # this minute's sums, not yet saved
        self.last: dict | None = None  # the latest second's result, for the live page
        self.last_at: float | None = None  # when it was scored
        super().__init__(folder, rules, start, read_only, keep_fills)

    def _load(self) -> None:
        super()._load()
        if self.path is None or not self.path.exists():
            return
        with self.path.open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("type") == "reward":
                    self._add(row["slug"], row["seconds"], row["paid"], row["dollars"],
                              row["bid"] * row["seconds"], row["ask"] * row["seconds"])

    def _add(self, slug: str, seconds: float, paid: float, dollars: float, bid: float,
             ask: float) -> None:
        self.earned[slug] = self.earned.get(slug, 0.0) + dollars
        c = self.counted.setdefault(slug, [0.0, 0.0, 0.0, 0.0])
        c[0] += seconds
        c[1] += paid
        c[2] += bid
        c[3] += ask

    def accrue(self, now: float, slug: str, book: Book | None, program: Program | None,
               seconds: int = DAY_SECONDS) -> dict | None:
        """Credit this second's rewards for the orders resting now (those that have reached the
        exchange). The recorder skips a second now and then, when a step runs long; the orders
        rested through it, so a scoring stands for the time since the last one (up to
        `MAX_SPAN`). Returns this second's scoring, or None without a book or a program."""
        if book is None or program is None or program.slug != slug:
            self.last = self.last_at = None
            return None
        span = 1.0 if self.last_at is None else min(MAX_SPAN, max(0.0, now - self.last_at))
        self.last_at = now
        w = self.windows.get(slug)
        mine = {}
        for side in ("bid", "ask"):
            order = w.working(side) if w else None
            if order is not None and order.live(now):
                mine[side] = (order.price, order.remaining)
        share = reward_share(levels(book.bids), levels(book.asks), program.target,
                             program.max_spread, program.discount, mine)
        dollars = span * program.per_second(seconds) * (share["bid"] + share["ask"]) / 2 \
            if share["qualifies"] else 0.0
        self.last = {"t": round(now, 3), "slug": slug, "qualifies": share["qualifies"],
                     "bid": round(share["bid"], 4), "ask": round(share["ask"], 4),
                     "dollars": dollars, "reached": share["reached"]}
        if self.pending is None or self.pending["slug"] != slug:
            self._flush()
            self.pending = {"slug": slug, "from": now, "seconds": 0, "paid": 0, "dollars": 0.0,
                            "bid": 0.0, "ask": 0.0}
        p = self.pending
        p["seconds"] += span
        p["paid"] += span * share["qualifies"]
        p["dollars"] += dollars
        p["bid"] += span * share["bid"]
        p["ask"] += span * share["ask"]
        self._add(slug, span, span * share["qualifies"], dollars, span * share["bid"],
                  span * share["ask"])
        if now - p["from"] >= FLUSH_EVERY:
            self._flush(now)
        return self.last

    def _flush(self, now: float | None = None) -> None:
        p, self.pending = self.pending, None
        if not p or not p["seconds"]:
            return
        n = p["seconds"]
        self._append({"type": "reward", "t": round(now or p["from"], 3), "slug": p["slug"],
                      "seconds": round(n, 3), "paid": round(p["paid"], 3),
                      "dollars": round(p["dollars"], 6),
                      "bid": round(p["bid"] / n, 4), "ask": round(p["ask"] / n, 4)})

    def settle(self, slug: str, outcome: str, now: float) -> dict | None:
        self._flush(now)
        return super().settle(slug, outcome, now)

    def _settle_extra(self, slug: str, row: dict) -> dict:
        paid = self.paid_rewards(slug)
        return {"trading": row["pnl"], "rewards": round(paid, 4),
                "earned": round(self.earned.get(slug, 0.0), 4),
                "seconds": int(self.counted.get(slug, [0])[0]),
                "pnl": round(row["pnl"] + paid, 4)}

    def paid_rewards(self, slug: str) -> float:
        earned = self.earned.get(slug, 0.0)
        return earned if earned >= MIN_PAYOUT else 0.0

    def summary(self, up_mids: Mapping[str, float] | None = None) -> dict:
        """`MakerAccount.summary`, where settled windows' profit includes their rewards, plus
        the rewards still building up in the open window."""
        s = super().summary(up_mids)
        paid = sum(r.get("rewards", 0.0) for r in self.settled.values())
        accruing = sum(v for slug, v in self.earned.items() if slug not in self.settled)
        counts = list(self.counted.values())
        seconds = sum(c[0] for c in counts)
        s.update({
            "rewards": round(paid, 2),
            "rewards_accruing": round(accruing, 2),
            "trading": round(s["realized"] - paid, 2),
            "equity": round(s["equity"] + accruing, 2),
            "seconds": int(seconds),
            "paid_share": sum(c[1] for c in counts) / seconds if seconds else None,
            "bid_share": sum(c[2] for c in counts) / seconds if seconds else None,
            "ask_share": sum(c[3] for c in counts) / seconds if seconds else None,
            "per_day": sum(self.earned.values()) / seconds * DAY_SECONDS if seconds else None,
            "now": self.last,
        })
        return s

    def history(self, limit: int = 200) -> list[dict]:
        rows = super().history(limit)
        for r in rows:
            r.setdefault("rewards", round(self.earned.get(r["slug"], 0.0), 4))
        return rows


def book_row(now: float, book: Book, depth: int = 8) -> dict:
    """The book's top levels, for data/DAY/rewards.jsonl."""
    return {"t": round(now, 3), "slug": book.slug,
            "bids": [[lv.price, lv.qty] for lv in book.bids[:depth]],
            "asks": [[lv.price, lv.qty] for lv in book.asks[:depth]]}
