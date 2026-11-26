"""polybtc-record: saves the BTC Up or Down markets and the BTC index to data/, every second.

Backtests, the fair-value model's report card and paper trading all run on what this records,
so the longer it runs the better. It needs no account. Stop it with Ctrl+C.

Files, one folder per UTC day (data/2026-11-18/):
  index.jsonl    each second of the BTC index: {"t": unix second, "px": price, "n": ticks}
  quotes.jsonl   each open market's live best Up (Yes) bid and ask whenever they change:
                 {"t": time read, "slug", "h", "bid", "ask"}. Read every second.
  books.jsonl    each market's order book whenever it changes: {"t": time read, "slug", "h",
                 "state", "bids": [[price, qty], ...], "asks": [...], "x": exchange time},
                 the best `depth` levels a side, best first, quoted for Up (Yes). Public
                 books are cached up to 30 s, so "x" (when the exchange took the snapshot) is
                 the time that counts. Read every 5 seconds: for sizes, not for prices.
  windows.jsonl  each window once it settles: the price to beat, the settlement price, the
                 outcome, the fee rate, and the feed's values at those moments (which should
                 match them exactly)
  spot.jsonl     BTC's live price on the exchanges, every second (see spot.py):
                 {"t": time read, "est": the median midpoint, "q": {exchange: [bid, ask,
                 seconds since that quote arrived]}}
  fair.jsonl     each open window's fair chance of Up every second, from the live model, from
                 the feed alone and from the AI (ai.py; null outside the moments it learned
                 from), beside the quote: {"t", "5m": {"slug", "live", "feed", "ai", "bid",
                 "ask"}, "15m": {...}}
  trades.jsonl   every trade on the open windows, from Polymarket's live stream (only with API
                 keys): {"t", "slug", "h", "price", "qty", "time", "maker_side",
                 "maker_intent", "taker_side", "taker_intent"}. "price" is for Up (Yes).
  kalshi.jsonl   Kalshi's identical 15-minute market (kalshi.py): its best Yes bid and ask
                 with sizes, whenever they change: {"t", "ticker", "end", "strike", "bid",
                 "bid_size", "ask", "ask_size", "pm_to_beat"} (Polymarket's starting price)
  events.jsonl   starts, stops, errors and paper trades

And, outside the day folders:
  live.json      a snapshot of everything above, rewritten every second, for the app

Each paper account below keeps the 5-minute and the 15-minute windows apart, as two accounts
with their own balances, in <account>/5m/ and <account>/15m/ (split.py; the Kalshi-priced and
snap-back accounts trade only the 15-minute windows). The daily rewards account is one.
  paper/         the paper trader's simulated trades on the live model (paper.py)
  paper-kalshi/  a second paper account: buys on Polymarket's 15m window when Kalshi's live
                 bid for the same side beats Polymarket's price plus fee (paper.KALSHI_RULES)
  paper-maker/   the simulated market maker (making.py): resting bids and asks around the fair
                 value, filled only by real trades from the stream that reach it through the
                 queue (needs API keys)
  paper-late/    the late favourite, taken: buys the near-certain side when it's offered at
                 99c in a window's last 30 s (strategy.decide_late)
  paper-maker-late/  the late favourite, waited for: a resting 99c bid for the near-certain side
                 in the last 30 s, filled through the queue like the maker (needs API keys)
  paper-snap/    the 15-minute snap-back: at a 15m window's start, after the feed moved 2+
                 standard deviations over the 15 minutes before, buys the other way
                 (strategy.decide_snap)
  paper-rewards/ the daily window's liquidity rewards (rewards.py): 1,000 contracts resting at
                 the best bid and ask of the BTC 1-day window, filled through the queue like
                 the maker, credited the rewards they'd have scored (needs API keys). Stopped
                 on 2026-11-22: it lost $10,379 in three days for $33 of rewards. It places no
                 orders now and only settles the day it still holds.
  paper-ai/      the AI (ai.py): buys when its learned chance beats the price plus fee by 2c
                 (paper.AI_RULES), with each window length's own model, which the history job
                 trains each night (ai/model-5m.json, model-15m.json, reloaded when they
                 change; needs API keys for the trades)

With the rewards account, the day folders also get rewards.jsonl: the daily window's book each
second (top 8 levels a side) with whether that second paid anyone ("q") and the paper orders'
share of each side's score ("ours").

windows.jsonl rows also carry "marks": what the models and the market said at set moments
before the end (`CHECKPOINTS`), so a window's forecasts can be judged without replaying it.

With API keys in .env, quotes and books come from Polymarket's live stream (stream.py) while
it's connected: live, with sizes. Without them, or while it's down, from the public endpoints.

While it runs it shows, for each open window, the model's fair chance of Up beside the live
quote, and what buying either side would be worth after the fee. With live exchange prices
it uses the live model (`fairvalue.prob_up_live`); without them, the feed-only one.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import ChainMap
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import httpx

from polybtc.ai import Live as AiLive
from polybtc.ai import ai_dir
from polybtc.api import ApiError, Book, NotFound, PublicClient, WindowMarket
from polybtc.auth import load_keys
from polybtc.fairvalue import DEFAULT_MODEL, official_price, prob_up_live, taker_edges
from polybtc.feed import IndexFeed, fetch_index
from polybtc.history import load_windows, read_rows
from polybtc.kalshi import KalshiClient, KalshiMarket, pair_options
from polybtc.locking import AlreadyRunning, hold
from polybtc.making import LATE_MAKER_RULES, MakerAccount, maker_fair
from polybtc.nowcast import Nowcast
from polybtc.paper import AI_RULES, KALSHI_RULES, ORDER_DELAY, RULES, Paper, archive_instant
from polybtc.rewards import (
    PROGRAMS_QUERY,
    Program,
    RewardAccount,
    book_row,
    daily_end,
    daily_slug,
    daily_start,
    parse_programs,
    start_of_daily,
)
from polybtc.split import LENGTHS, ByHorizon, open_split, split_folder
from polybtc.spot import Spot, estimate, in_estimate
from polybtc.strategy import LATE_RULES, SNAP_RULES, late_exit, snap_move
from polybtc.stream import MarketStream
from polybtc.windows import HORIZONS, window_at

DATA_DIR = Path("data")
# Seconds of index history fetched at start and after a gap: enough for the 24-hour volatility
CATCH_UP = 24 * 3600 + 600
KEEP_PRINTS = CATCH_UP + 3600  # seconds of index history kept in memory
FINAL_AFTER = 2  # an index second is final this many seconds later; newer ones can change
SETTLE_EVERY = 5  # seconds between checks for an ended window's result
SETTLE_GIVE_UP = 1800
PROGRAM_EVERY = 3600  # seconds between reads of the reward program (300 while none is found)
DAILY_BOOK_FRESH = 120.0  # the daily book changes rarely, and the stream sends every change
DAILY_SETTLE_EVERY = 60
BOOK_EVERY = 5  # seconds between order book reads (they're cached 30 s anyway)
LIVE_STALE = 5  # seconds: a live estimate older than this isn't used
# The once-a-second reads: give up on a slow one quickly and don't retry within the step, so one
# slow or refused request can't stall everything else (seen before 2026-11-22: 5-17 s stalls,
# from Kalshi's client waiting 1 + 2 + 4 + 8 s between retries). The next second tries again.
LIVE_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
SLOW_STEP = 3.0  # seconds: a step this slow is logged with how long each part took
RESEED = 3600  # seconds of saved live prices reloaded at start, so the nowcast is ready at once
CHECKPOINTS = {"5m": (240, 120, 60, 30), "15m": (600, 300, 120, 60, 30)}  # seconds left


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


class Files:
    """Appends JSON lines to data/DAY/NAME.jsonl, a new folder each UTC day."""

    def __init__(self, root: Path):
        self.root = root
        self.handles: dict[tuple[str, str], object] = {}

    def write(self, name: str, ts: float, row: dict) -> None:
        key = (day_of(ts), name)
        handle = self.handles.get(key)
        if handle is None:
            for old in [k for k in self.handles if k[1] == name]:
                self.handles.pop(old).close()
            path = self.root / key[0] / f"{name}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.handles[key] = path.open("a")
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")
        handle.flush()

    def close(self) -> None:
        for handle in self.handles.values():
            handle.close()
        self.handles.clear()

    def last_row(self, name: str, now: float, days: int = 2) -> dict | None:
        """The newest row saved in NAME.jsonl over the last few days, if any."""
        for back in range(days):
            path = self.root / day_of(now - back * 86400) / f"{name}.jsonl"
            line = _last_line(path)
            if line:
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue  # a line cut off by a crash; the one before is fine too
        return None


def _last_line(path: Path) -> str | None:
    if not path.exists() or path.stat().st_size == 0:
        return None
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - 4096))
        lines = f.read().decode(errors="replace").splitlines()
    return lines[-1] if lines else None


def lock(data: Path):
    """Hold data/.recorder.lock while recording, so two recorders never write the same files."""
    return hold(data / ".recorder.lock")


class Recorder:
    def __init__(
        self,
        client: PublicClient,
        files: Files,
        horizons: tuple[str, ...] = ("5m", "15m"),
        depth: int = 15,
        clock=time.time,
        say=print,
        status_every: float = 5.0,
        spot: Spot | None = None,
        paper: ByHorizon | None = None,
        kalshi: KalshiClient | None = None,
        paper_kalshi: ByHorizon | None = None,
        stream: MarketStream | None = None,
        maker: ByHorizon | None = None,
        paper_late: ByHorizon | None = None,
        maker_late: ByHorizon | None = None,
        paper_snap: ByHorizon | None = None,
        rewards: RewardAccount | None = None,
        rewards_quoting: bool = True,
        ai: AiLive | None = None,
        paper_ai: ByHorizon | None = None,
        timer=time.monotonic,
        index_feed: IndexFeed | None = None,
    ):
        self.client = client
        self.spot = spot  # live exchange prices, or None to go without
        self.paper = paper  # the paper trader, or None to go without
        self.kalshi = kalshi  # Kalshi's public data, or None to go without
        self.paper_kalshi = paper_kalshi  # the account priced by Kalshi, or None
        self.stream = stream  # Polymarket's live market stream, or None without keys
        self.maker = maker  # the simulated market maker (needs the stream), or None
        self.paper_late = paper_late  # buys the late favourite at 99c, or None
        self.maker_late = maker_late  # bids 99c for the late favourite (needs the stream)
        self.paper_snap = paper_snap  # buys against a big move at a 15m window's start
        self.snap_moves: dict[str, float | None] = {}  # slug -> the move before it opened
        self.rewards = rewards  # rests at the daily window's best prices for its rewards
        # False: stopped (2026-11-22, it lost far more to fills than the rewards paid): no orders,
        # no rewards, no books saved; it only settles the days it still holds
        self.rewards_quoting = rewards_quoting
        self.ai = ai  # the learned model (ai.py), or None to go without
        self.paper_ai = paper_ai  # trades on the AI's chance
        self.ai_chance: dict[str, float | None] = {}  # horizon -> the AI's chance this second
        self.program: Program | None = None  # the daily window's reward program
        self.program_checked = 0.0
        self.daily_checked: dict[str, float] = {}  # slug -> when its result was last asked for
        self.daily_mid: float | None = None
        self.book_written: dict[str, float] = {}  # slug -> when its stream book was last saved
        self.kalshi_market: KalshiMarket | None = None  # its open 15-minute market
        self.kalshi_quote: dict | None = None  # its latest top of book
        self.started = clock()
        self.fair: dict[str, dict] = {}  # horizon -> {"slug", "live", "feed"} this second
        self.sigma: float | None = None
        self.marks: dict[str, dict[str, dict]] = {}  # slug -> checkpoint -> what was said
        self.nowcast = Nowcast()
        self.checked_until = 0  # the newest feed second compared with our live estimates
        self.files = files
        self.horizons = horizons
        self.depth = depth
        self.clock = clock
        self.say = say
        self.status_every = status_every
        self.prints: dict[int, float] = {}  # final index seconds
        self.live: dict[int, float] = {}  # the newest seconds, which can still change
        self.last_print = 0  # the newest final second in memory
        self.saved_until: int | None = None  # the newest second already in index.jsonl
        self.markets: dict[str, WindowMarket] = {}  # horizon -> its open window's market
        self.books: dict[str, Book] = {}  # horizon -> the open window's latest book
        self.book_read: dict[str, float] = {}  # horizon -> when its book was last read
        self.last_written: dict[str, tuple] = {}  # slug -> the last book row written
        self.last_quote: dict[str, tuple] = {}  # slug -> the last (bid, ask) written
        self.book_missing: set[str] = set()  # slugs whose book read "not found" (noted once)
        self.unsettled: dict[str, float] = {}  # ended window's slug -> when we saw it end
        self.settle_checked: dict[str, float] = {}
        self.next_status = 0.0
        self.timer = timer  # for timing each step's parts
        # reads the index in the background (its reply takes about a second); None: in the step
        self.index_feed = index_feed
        self.timings: dict[str, float] = {}

    # The index

    def _index(self, now: float) -> None:
        if self.saved_until is None:
            row = self.files.last_row("index", now)
            self.saved_until = row["t"] if row else 0
        start = max(self.last_print + 1, int(now) - CATCH_UP)
        if self.index_feed is None:
            self._take(fetch_index(self.client, start, now), now)
            return
        self.index_feed.want(start)
        batches, error = self.index_feed.drain()
        for prints in batches:
            self._take(prints, now)
        if error is not None:
            raise error  # logged as this step's index error

    def _take(self, prints, now: float) -> None:
        final = int(now) - FINAL_AFTER
        for p in prints:
            if p.ts > final:
                self.live[p.ts] = p.price
            elif p.ts > self.last_print:
                self.prints[p.ts] = p.price
                self.last_print = p.ts
                if p.ts > self.saved_until:
                    self.files.write("index", p.ts, {"t": p.ts, "px": p.price, "n": p.ticks})
                    self.saved_until = p.ts
        self.live = {t: px for t, px in self.live.items() if t > self.last_print}
        # Prune about once an hour: the oldest second comes first, since seconds arrive in order
        if self.prints and next(iter(self.prints)) < int(now) - KEEP_PRINTS - 3600:
            cutoff = int(now) - KEEP_PRINTS
            self.prints = {t: px for t, px in self.prints.items() if t >= cutoff}

    # Live exchange prices

    def _spot(self, now: float) -> None:
        if self.spot is None:
            return
        quotes = self.spot.quotes()
        guess = estimate(quotes, now)
        row = {"t": round(now, 3), "est": guess,
               "q": {name: [q.bid, q.ask, round(now - q.at, 2)]
                     for name, q in sorted(quotes.items())}}
        self.files.write("spot", now, row)
        if guess is not None:
            self.nowcast.add(int(now), guess)

    def _reseed(self, now: float) -> None:
        """Reload the last hour of saved live prices, so after a restart the nowcast's offset
        is known at once instead of after a few minutes."""
        for back in (1, 0):
            path = self.files.root / day_of(now - back * 86400) / "spot.jsonl"
            if not path.exists():
                continue
            with path.open() as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("est") is not None and row["t"] >= now - RESEED:
                        self.nowcast.add(int(row["t"]), row["est"])

    def _stream_step(self, now: float) -> None:
        """Tell the stream which markets are open, and save the trades it saw."""
        if self.stream is None:
            return
        slugs = [window_at(h, now).slug for h in self.horizons]
        if self.rewards is not None and (self.rewards_quoting or self.rewards.windows):
            slugs.append(daily_slug(daily_start(now)))  # stopped: only to mark what it holds
        self.stream.watch(slugs)
        rows = []
        for trade in self.stream.drain_trades():
            horizon = next((h for h in (*self.horizons, "1d") if f"-{h}-" in trade.slug), "")
            row = {"t": round(trade.received, 3), "slug": trade.slug, "h": horizon,
                   "price": trade.price, "qty": trade.qty, "time": trade.time,
                   "maker_side": trade.maker_side, "maker_intent": trade.maker_intent,
                   "taker_side": trade.taker_side, "taker_intent": trade.taker_intent}
            self.files.write("trades", trade.received, row)
            rows.append(row)
        if self.ai is not None and rows:
            self.ai.on_trades(rows)
        makers = self._makers() + ([("paper-rewards", self.rewards)] if self.rewards else [])
        for name, maker in makers:
            if not rows:
                break
            try:  # the trades since last second reach the orders the maker had resting
                maker.on_trades(rows)
            except Exception as e:  # noqa: BLE001 - a bug here mustn't stop the recording
                self._event(now, "error", part=f"{name} trades", error=repr(e)[:300])

    def _check_nowcast(self) -> None:
        """Compare each new final feed second with our live estimates' minute average (the
        first time, back over any reloaded hour)."""
        for second in range(max(self.checked_until + 1, self.last_print - RESEED - 100),
                            self.last_print + 1):
            self.nowcast.check(self.prints, second)
        self.checked_until = max(self.checked_until, self.last_print)

    def live_now(self, now: float) -> int | None:
        """The newest second with a live estimate, if it's recent enough to use."""
        last = self.nowcast.last
        return last if last is not None and now - last <= LIVE_STALE else None

    def seen(self) -> ChainMap:
        """Every index second we have, final or not."""
        return ChainMap(self.live, self.prints)

    def price_now(self) -> tuple[int, float] | None:
        newest = max(self.live) if self.live else self.last_print
        if not newest:
            return None
        return newest, self.seen()[newest]

    # The markets

    def _window(self, horizon: str, now: float) -> None:
        window = window_at(horizon, now)
        previous = self.markets.get(horizon)
        if previous is not None and previous.slug != window.slug:
            self.unsettled[previous.slug] = now
            del self.markets[horizon]
            self.books.pop(horizon, None)
            self.book_read.pop(horizon, None)
            self.last_quote.pop(previous.slug, None)
            self.last_written.pop(previous.slug, None)
            self.book_missing.discard(previous.slug)
        market = self.client.market(window.slug)
        live_book = self.stream.book(window.slug) if self.stream else None
        if live_book is not None:  # the stream's quote is live and has sizes
            market = replace(market, best_bid=live_book.best_bid, best_ask=live_book.best_ask)
            self.books[horizon] = live_book
            if now - self.book_written.get(window.slug, 0) >= 1:  # at most once a second
                self.book_written[window.slug] = now
                self._write_book(horizon, live_book, now)
        self.markets[horizon] = market
        quote = (market.best_bid, market.best_ask)
        if self.last_quote.get(market.slug) != quote:
            self.last_quote[market.slug] = quote
            self.files.write("quotes", now, {"t": round(now, 3), "slug": market.slug,
                                             "h": horizon, "bid": quote[0], "ask": quote[1]})
        if live_book is None and now - self.book_read.get(horizon, 0) >= BOOK_EVERY:
            self.book_read[horizon] = now
            try:
                book = self.client.book(window.slug)
            except NotFound:
                # The CDN can keep serving the "not found" cached before the window opened for
                # minutes (seen 2026-11-18: 117 s old with max-age 30). Books are only for
                # sizes, so note it once and carry on.
                if window.slug not in self.book_missing:
                    self.book_missing.add(window.slug)
                    self._event(now, "book not found yet", slug=window.slug)
                return
            self.books[horizon] = book
            self._write_book(horizon, book, now)

    def _write_book(self, horizon: str, book: Book, now: float) -> None:
        bids = [[lv.price, lv.qty] for lv in book.bids[: self.depth]]
        asks = [[lv.price, lv.qty] for lv in book.asks[: self.depth]]
        key = (book.state, json.dumps(bids), json.dumps(asks))
        if self.last_written.get(book.slug) == key:
            return
        self.last_written[book.slug] = key
        row = {"t": round(now, 3), "slug": book.slug, "h": horizon, "state": book.state,
               "bids": bids, "asks": asks, "x": book.exchange_time}
        self.files.write("books", now, row)

    def _settlements(self, now: float) -> None:
        for slug, ended in list(self.unsettled.items()):
            if now - self.settle_checked.get(slug, 0) < SETTLE_EVERY:
                continue
            self.settle_checked[slug] = now
            result = self.client.market(slug)
            if result.resolved:
                self._write_window(result, now)
            elif now - ended > SETTLE_GIVE_UP:
                self._event(now, "no settlement", slug=slug)
                self.marks.pop(slug, None)
            else:
                continue
            del self.unsettled[slug]
            self.settle_checked.pop(slug, None)

    def _write_window(self, m: WindowMarket, now: float) -> None:
        row = {"slug": m.slug, "h": m.horizon, "start": m.start, "end": m.end,
               "to_beat": m.price_to_beat, "settle": m.settlement_price, "outcome": m.outcome,
               "fee": m.fee_coefficient, "our_start": official_price(self.prints, m.start),
               "our_end": official_price(self.prints, m.end),
               "marks": self.marks.pop(m.slug, {})}
        self.files.write("windows", m.end, row)
        if m.outcome:
            self.say(f"  settled {m.slug}: {m.outcome} ({m.price_to_beat:,.2f} -> "
                     f"{m.settlement_price:,.2f})")
            for name, account in self._takers():
                closed = account.settle(m.slug, m.outcome, now)
                if closed:
                    self._event(now, f"{name} settle", slug=m.slug, outcome=m.outcome,
                                pnl=closed.pnl)
                    self.say(f"  {name}: {'won' if closed.won else 'lost'} {closed.pnl:+.2f} "
                             f"on {m.slug}")
            for name, maker in self._makers():
                made = maker.settle(m.slug, m.outcome, now)
                if made:
                    self._event(now, f"{name} settle", slug=m.slug, outcome=m.outcome,
                                pnl=made["pnl"], fills=made["fills"], volume=made["volume"])
                    self.say(f"  {name}: {made['pnl']:+.2f} on {m.slug} ({made['fills']} "
                             f"fills, {made['volume']:g} contracts, held {made['position']:+g})")

    def _takers(self) -> list[tuple[str, ByHorizon]]:
        """The paper accounts that buy at the market's price."""
        return [(name, a) for name, a in (("paper", self.paper),
                                          ("paper-kalshi", self.paper_kalshi),
                                          ("paper-late", self.paper_late),
                                          ("paper-snap", self.paper_snap),
                                          ("paper-ai", self.paper_ai)) if a is not None]

    def _arrive(self, now: float) -> None:
        """Orders the taker accounts sent a second ago reach the exchange at this second's
        prices: filled, missed (the price had gone), or a stop-loss sold (`Paper.arrive`)."""
        markets = list(self.markets.values())
        for name, account in self._takers():
            for kind, what in account.arrive(now, markets):
                if kind == "fill":
                    self._event(now, f"{name} fill", slug=what.slug, side=what.side,
                                price=what.price, contracts=what.contracts, edge=what.edge)
                    self.say(f"  {name}: bought {what.contracts:g} {what.side.title()} at "
                             f"{what.price * 100:.0f}c in {what.slug} (edge "
                             f"{what.edge * 100:+.1f}c)")
                elif kind == "miss":
                    self._event(now, f"{name} miss", slug=what["slug"], side=what["side"],
                                seen=what["seen"], price=what["price"])
                    then = "gone" if what["price"] is None else f"{what['price'] * 100:.0f}c"
                    self.say(f"  {name}: missed {what['side'].title()} at "
                             f"{what['seen'] * 100:.0f}c in {what['slug']} (a second later: "
                             f"{then})")
                elif kind == "stop":
                    self._event(now, f"{name} stop", slug=what.position.slug, pnl=what.pnl)
                    self.say(f"  {name}: stopped out of {what.position.slug} ({what.pnl:+.2f})")

    def _makers(self) -> list[tuple[str, ByHorizon]]:
        """The paper accounts that rest orders and wait."""
        return [(name, a) for name, a in (("paper-maker", self.maker),
                                          ("paper-maker-late", self.maker_late))
                if a is not None]

    # Kalshi's identical 15-minute market

    def _kalshi(self, now: float) -> None:
        end = window_at("15m", now).end
        if self.kalshi_market is None or self.kalshi_market.end != end:
            self.kalshi_quote = None
            self.kalshi_market = self.kalshi.open_market(end)
            if self.kalshi_market is None:
                return  # the list is cached up to 15 s; try again next second
        book = self.kalshi.book(self.kalshi_market.ticker)
        pm = self.markets.get("15m")
        quote = {"ticker": self.kalshi_market.ticker, "end": end,
                 "strike": self.kalshi_market.strike, "bid": book.bid,
                 "bid_size": book.bid_size, "ask": book.ask, "ask_size": book.ask_size,
                 # Polymarket's starting price for the same window, to check it's the same bet
                 "pm_to_beat": pm.price_to_beat if pm and pm.end == end else None}
        if quote != self.kalshi_quote:
            self.files.write("kalshi", now, {"t": round(now, 3), **quote})
        self.kalshi_quote = quote

    def pairs(self) -> list[dict]:
        """Both sure pairs between Polymarket's 15-minute window and Kalshi's identical market
        right now (`kalshi.pair_options`), if they're the same bet."""
        market, k = self.markets.get("15m"), self.kalshi_quote
        if market is None or k is None or market.price_to_beat is None:
            return []
        if k["strike"] is None or abs(k["strike"] - market.price_to_beat) > 0.005:
            return []  # not the same bet (yet)
        return pair_options(market.best_bid, market.best_ask, market.fee_coefficient, k["bid"],
                            k["ask"], k["bid_size"], k["ask_size"])

    def arbitrage(self) -> dict | None:
        """The cheaper of `pairs`."""
        options = self.pairs()
        return min(options, key=lambda o: o["cost"]) if options else None

    # Fair values, paper trades, and what the app reads

    def _fair(self, now: float) -> None:
        """Each open window's fair chance of Up this second: from the feed alone, and from
        the live model when its estimate is fresh."""
        self.fair = {}
        latest = self.price_now()
        self.sigma = DEFAULT_MODEL.sigma(self.prints, self.last_print) if latest else None
        if latest is None or self.sigma is None:
            return
        second, price = latest
        seen = self.seen()
        live_now = self.live_now(now)
        for horizon, market in self.markets.items():
            if market.price_to_beat is None or market.end <= now:
                continue
            feed_p = DEFAULT_MODEL.prob_up(market.end, second, price, market.price_to_beat,
                                           self.sigma, seen)
            live_p = None
            if live_now is not None:
                live_p = prob_up_live(market.end, second, seen, live_now, self.nowcast.raw,
                                      self.nowcast.bias, self.nowcast.error,
                                      market.price_to_beat, self.sigma)
            self.fair[horizon] = {"slug": market.slug, "live": live_p, "feed": feed_p}

    def _mark(self, now: float) -> None:
        """Keep what the models and the market said as each window passes its checkpoints."""
        for horizon, fair in self.fair.items():
            market = self.markets[horizon]
            left = market.end - now
            marks = self.marks.setdefault(market.slug, {})
            for checkpoint in CHECKPOINTS.get(horizon, ()):
                # only if we were watching at that moment, not seconds later
                if checkpoint - 5 < left <= checkpoint and str(checkpoint) not in marks:
                    marks[str(checkpoint)] = {"live": _round(fair["live"]),
                                              "feed": _round(fair["feed"]),
                                              "bid": market.best_bid, "ask": market.best_ask}

    def _trade(self, now: float) -> None:
        """Let the paper trader act on the live model, once the nowcast is trustworthy."""
        if self.paper is None or not self.nowcast.ready:
            return
        for horizon, fair in self.fair.items():
            if fair["live"] is None:
                continue
            position = self.paper.consider(now, self.markets[horizon], fair["live"])
            if position:
                self._event(now, "paper fill", slug=position.slug, side=position.side,
                            price=position.price, contracts=position.contracts,
                            edge=position.edge)
                self.say(f"  paper: bought {position.contracts:g} {position.side.title()} at "
                         f"{position.price * 100:.0f}c in {position.slug} "
                         f"(edge {position.edge * 100:+.1f}c)")

    def _trade_kalshi(self, now: float) -> None:
        """The Kalshi-priced account: Kalshi's bid for each side of the same bet is the fair
        value for buying that side on Polymarket's 15-minute window."""
        market, k = self.markets.get("15m"), self.kalshi_quote
        if self.paper_kalshi is None or market is None or k is None or not self.pairs():
            return  # no account, no quote, or not the same bet
        chances = {"up": k["bid"], "down": None if k["ask"] is None else round(1 - k["ask"], 6)}
        position = self.paper_kalshi.consider(now, market, chances=chances)
        if position:
            self._event(now, "paper-kalshi fill", slug=position.slug, side=position.side,
                        price=position.price, contracts=position.contracts, edge=position.edge)
            self.say(f"  paper-kalshi: bought {position.contracts:g} {position.side.title()} at "
                     f"{position.price * 100:.0f}c in {position.slug} "
                     f"(Kalshi says {position.chance * 100:.1f}c)")

    def _trade_late(self, now: float) -> None:
        """The late favourite, taken: buy the near-certain side when it's offered at 99c in a
        window's last 45 s (`strategy.decide_late`), and sell it if its bid falls to the stop
        before the end (`strategy.late_exit`)."""
        if self.paper_late is None:
            return
        for market in self.markets.values():
            held = self.paper_late.open.get(market.slug)
            if held is not None:
                price = late_exit(held.side, market.best_bid, market.best_ask,
                                  self.paper_late.rules) if market.end > now else None
                if price is not None:
                    closed = self.paper_late.stop_out(now, market.slug, price,
                                                      market.fee_coefficient)
                    if closed:
                        self._event(now, "paper-late stop", slug=market.slug, price=price,
                                    pnl=closed.pnl)
                        self.say(f"  paper-late: stopped out of {market.slug} at "
                                 f"{price * 100:.0f}c ({closed.pnl:+.2f})")
                continue
            position = self.paper_late.consider_late(now, market)
            if position:
                self._event(now, "paper-late fill", slug=position.slug, side=position.side,
                            price=position.price, contracts=position.contracts)
                self.say(f"  paper-late: bought {position.contracts:g} {position.side.title()} "
                         f"at {position.price * 100:.0f}c in {position.slug}")

    def _trade_snap(self, now: float) -> None:
        """The 15-minute snap-back: in a 15m window's first minute, after a big move in the 15
        minutes before it (`strategy.snap_move` on the feed), buy the other way if it's cheap
        enough (`Paper.consider_snap`)."""
        market = self.markets.get("15m")
        if self.paper_snap is None or market is None or market.slug in self.paper_snap.traded:
            return
        if now - market.start > self.paper_snap.rules.max_elapsed:
            return
        if market.slug not in self.snap_moves:
            seen = self.seen()
            if market.start - 1 not in seen:
                return  # the feed hasn't reached the window's start yet
            self.snap_moves = {market.slug: snap_move(seen, market.start,
                                                      self.paper_snap.rules.lookback)}
        move = self.snap_moves[market.slug]
        position = self.paper_snap.consider_snap(now, market, move)
        if position:
            self._event(now, "paper-snap fill", slug=position.slug, side=position.side,
                        price=position.price, contracts=position.contracts, move=round(move, 2))
            self.say(f"  paper-snap: bought {position.contracts:g} {position.side.title()} at "
                     f"{position.price * 100:.0f}c in {position.slug} (the 15 minutes before "
                     f"moved {move:+.1f} sd)")

    def _trade_ai(self, now: float) -> None:
        """The AI: its chance of Up for each open window (`ai.Live.chance`, from the model the
        history job trains each night), and the paper account buys when that beats the price
        plus fee by its threshold. Only with the live stream, whose trades it reads."""
        self.ai_chance = {}
        if self.ai is None:
            return
        self.ai.reload(now)
        latest = self.price_now()
        streaming = self.stream is not None and bool(self.stream.state().get("connected"))
        for horizon, market in self.markets.items():
            self.ai.on_quote(market.slug, now, market.best_bid, market.best_ask)
            if latest is None or not streaming:
                continue
            p = self.ai.chance(now, market, self.seen(), latest[0])
            self.ai_chance[horizon] = p
            if p is None or self.paper_ai is None:
                continue
            position = self.paper_ai.consider(now, market, p)
            if position:
                self._event(now, "paper-ai fill", slug=position.slug, side=position.side,
                            price=position.price, contracts=position.contracts,
                            chance=round(p, 4), edge=position.edge)
                self.say(f"  paper-ai: bought {position.contracts:g} {position.side.title()} at "
                         f"{position.price * 100:.0f}c in {position.slug} (the AI says "
                         f"{position.chance * 100:.1f}%, edge {position.edge * 100:+.1f}c)")

    def _make(self, now: float) -> None:
        """The simulated market makers requote each open window from its live book and fair
        value (`making.maker_fair`): Kalshi's midpoint for the 15-minute window, the live
        model's chance otherwise (the late bid needs only the book). Only with the live stream:
        the public book is up to 30 s old, and resting orders on an old book are just targets."""
        makers = self._makers()
        if not makers or self.stream is None:
            return
        at = self.clock()  # after this second's reads, which is when real quotes would go out
        for horizon, market in self.markets.items():
            if market.price_to_beat is None or market.end <= at:
                continue
            model = self.fair.get(horizon, {}).get("live") if self.nowcast.ready else None
            k = self.kalshi_quote if self.kalshi_quote and \
                self.kalshi_quote.get("end") == market.end else None
            book = self.stream.book(market.slug)
            for _, maker in makers:
                fair = maker_fair(horizon, model, k, market.price_to_beat, maker.rules.fair, book)
                maker.quote(at, market.slug, horizon, market.end, fair, book)

    def _rewards(self, now: float) -> None:
        """The daily window's reward maker: requote at its best prices from the live book,
        credit this second's share of the rewards, save the book, and settle ended days."""
        if self.rewards is None or self.stream is None:
            return
        start = daily_start(now)
        slug, end = daily_slug(start), daily_end(start)
        found = self.program is not None and self.program.slug == slug
        if now - self.program_checked >= (PROGRAM_EVERY if found else 300):
            self.program_checked = now
            try:
                programs = parse_programs(self.client.incentives(PROGRAMS_QUERY))
                self.program = next((p for p in programs if p.slug == slug), None)
            except (ApiError, httpx.HTTPError, KeyError, TypeError, ValueError) as e:
                self._event(now, "error", part="reward program", error=repr(e)[:300])
        at = self.clock()
        book = self.stream.book(slug, max_age=DAILY_BOOK_FRESH)
        self.daily_mid = (book.best_bid + book.best_ask) / 2 if book and \
            book.best_bid is not None and book.best_ask is not None else None
        if not self.rewards_quoting:
            for w in self.rewards.windows.values():
                w.cancel_all(at)  # its orders come out; what it holds waits for settlement
            self._settle_daily(now)
            return
        self.rewards.quote(at, slug, "1d", end, None, book)
        scored = self.rewards.accrue(at, slug, book, self.program, end - start)
        if book is not None:
            self.files.write("rewards", now, {
                **book_row(now, book), "q": scored["qualifies"] if scored else None,
                "ours": [scored["bid"], scored["ask"]] if scored else None})
        self._settle_daily(now)

    def _settle_daily(self, now: float) -> None:
        r = self.rewards
        slugs = set(r.windows) | {s for s in r.earned if s not in r.settled}
        for slug in sorted(slugs):
            start = start_of_daily(slug)
            if start is None or now < daily_end(start) + 30 or \
                    now - self.daily_checked.get(slug, 0) < DAILY_SETTLE_EVERY:
                continue
            self.daily_checked[slug] = now
            try:
                result = self.client.market(slug)
            except (ApiError, httpx.HTTPError) as e:
                self._event(now, "error", part="daily settlement", error=repr(e)[:300])
                continue
            if not result.outcome:
                continue
            r.window(slug, "1d", daily_end(start))  # one that only earned rewards, after a restart
            made = r.settle(slug, result.outcome, now)
            self.daily_checked.pop(slug, None)
            if made:
                self._event(now, "paper-rewards settle", slug=slug, outcome=result.outcome,
                            pnl=made["pnl"], rewards=made.get("rewards"), fills=made["fills"])
                self.say(f"  paper-rewards: {made['pnl']:+.2f} on {slug} (rewards "
                         f"{made.get('rewards', 0):+.2f}, {made['fills']} fills)")

    def _record_fair(self, now: float) -> None:
        if not self.fair:
            return
        row: dict = {"t": round(now, 3)}
        for horizon, fair in self.fair.items():
            market = self.markets[horizon]
            row[horizon] = {"slug": fair["slug"], "live": _round(fair["live"]),
                            "feed": _round(fair["feed"]),
                            "ai": _round(self.ai_chance.get(horizon)), "bid": market.best_bid,
                            "ask": market.best_ask}
        self.files.write("fair", now, row)

    def snapshot(self, now: float) -> dict:
        """Everything the app shows on its Live page, as of `now`."""
        latest = self.price_now()
        live_now = self.live_now(now)
        quotes = self.spot.quotes() if self.spot else {}
        used = in_estimate(quotes, now)
        windows, mids = {}, {}
        for horizon, market in self.markets.items():
            fair = self.fair.get(horizon, {})
            p = fair.get("live") if fair.get("live") is not None else fair.get("feed")
            edges = ([asdict(e) for e in taker_edges(p, market.best_bid, market.best_ask,
                                                     market.fee_coefficient)]
                     if p is not None else [])
            if market.best_bid is not None and market.best_ask is not None:
                mids[market.slug] = (market.best_bid + market.best_ask) / 2
            book = self.books.get(horizon)
            position = self.paper.open.get(market.slug) if self.paper else None
            kalshi_position = (self.paper_kalshi.open.get(market.slug)
                               if self.paper_kalshi else None)
            windows[horizon] = {
                "slug": market.slug, "start": market.start, "end": market.end,
                "to_beat": market.price_to_beat, "bid": market.best_bid,
                "ask": market.best_ask, "fee": market.fee_coefficient,
                "live": fair.get("live"), "feed": fair.get("feed"), "edges": edges,
                "book": {"bids": [[lv.price, lv.qty] for lv in book.bids[:6]],
                         "asks": [[lv.price, lv.qty] for lv in book.asks[:6]],
                         "x": book.exchange_time} if book else None,
                "paper": asdict(position) if position else None,
                "paper_kalshi": asdict(kalshi_position) if kalshi_position else None,
                "maker": self.maker.working(market.slug) if self.maker else None,
                "paper_late": asdict(late) if (late := self.paper_late and
                                               self.paper_late.open.get(market.slug)) else None,
                "maker_late": (self.maker_late.working(market.slug)
                               if self.maker_late else None),
                "paper_snap": asdict(snap) if (snap := self.paper_snap and
                                               self.paper_snap.open.get(market.slug)) else None,
                "snap_move": self.snap_moves.get(market.slug),
                "ai": self.ai_chance.get(horizon),
                "paper_ai": asdict(pa) if (pa := self.paper_ai and
                                           self.paper_ai.open.get(market.slug)) else None,
            }
        return {
            "t": round(now, 3), "started": round(self.started, 3), "pid": os.getpid(),
            "model": DEFAULT_MODEL.name,
            "btc": {
                "live": (self.nowcast.raw[live_now] + self.nowcast.bias
                         if live_now is not None else None),
                "live_t": live_now,
                "feed": latest[1] if latest else None,
                "feed_t": latest[0] if latest else None,
                "sigma": self.sigma,
            },
            "nowcast": {"bias": self.nowcast.bias, "error": self.nowcast.error,
                        "checks": len(self.nowcast.diffs), "ready": self.nowcast.ready},
            "exchanges": {name: {"bid": q.bid, "ask": q.ask,
                                 "age": round(max(0.0, self.clock() - q.at), 2),
                                 "used": name in used} for name, q in sorted(quotes.items())},
            "problems": dict(getattr(self.spot, "problems", {})) if self.spot else {},
            "windows": windows,
            "paper": self.paper.summary(mids) if self.paper else None,
            "paper_kalshi": self.paper_kalshi.summary(mids) if self.paper_kalshi else None,
            "maker": self.maker.summary(mids) if self.maker else None,
            "paper_late": self.paper_late.summary(mids) if self.paper_late else None,
            "maker_late": self.maker_late.summary(mids) if self.maker_late else None,
            "paper_snap": self.paper_snap.summary(mids) if self.paper_snap else None,
            "paper_ai": self.paper_ai.summary(mids) if self.paper_ai else None,
            "ai": ({h: {"trained": True, **info} for h, info in self.ai.info.items()}
                   if self.ai else None),  # each window length's model, as loaded
            "rewards": self._rewards_snapshot(now),
            "stream": self.stream.state() if self.stream else None,
            "kalshi": self.kalshi_quote,
            "arbitrage": self.arbitrage(),
            "pairs": self.pairs(),
        }

    def _rewards_snapshot(self, now: float) -> dict | None:
        if self.rewards is None:
            return None
        start = daily_start(now)
        slug = daily_slug(start)
        mids = {slug: self.daily_mid} if self.daily_mid is not None else {}
        return {"slug": slug, "start": start, "end": daily_end(start), "mid": self.daily_mid,
                "program": asdict(self.program) if self.program else None,
                "working": self.rewards.working(slug),
                "summary": self.rewards.summary(mids)}

    def _write_snapshot(self, now: float) -> None:
        path = self.files.root / "live.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.snapshot(now), separators=(",", ":")))
        os.replace(tmp, path)

    def _after(self, now: float) -> None:
        """Everything worked out from this second's reads. A bug here is logged, and never
        stops the recording."""
        for name, part in (("fair", self._fair), ("marks", self._mark),
                           ("orders", self._arrive), ("paper", self._trade),
                           ("paper-kalshi", self._trade_kalshi), ("paper-late", self._trade_late),
                           ("paper-snap", self._trade_snap), ("paper-ai", self._trade_ai),
                           ("maker", self._make), ("rewards", self._rewards),
                           ("fair file", self._record_fair), ("snapshot", self._write_snapshot)):
            try:
                self._timed(name, lambda part=part: part(now))
            except Exception as e:  # noqa: BLE001 - keep recording whatever goes wrong here
                self._event(now, "error", part=name, error=repr(e)[:300])
                self.say(f"  {name}: {e!r}"[:200])

    def _recent_outcomes(self, now: float) -> dict[str, str]:
        """Outcomes of the last two days' windows, from the recorder and from history."""
        outcomes: dict[str, str] = {}
        for back in (2, 1, 0):
            day = datetime.fromtimestamp(now - back * 86400, UTC).date()
            rows = load_windows(self.files.root, day)
            path = self.files.root / str(day) / "windows.jsonl"
            if path.exists():
                rows += read_rows(path)
            outcomes.update({r["slug"]: r["outcome"] for r in rows if r.get("outcome")})
        return outcomes

    # Running

    def _event(self, now: float, event: str, **detail) -> None:
        self.files.write("events", now, {"t": round(now, 3), "event": event, **detail})

    def _timed(self, name: str, part) -> None:
        began = self.timer()
        try:
            part()
        finally:
            self.timings[name] = self.timings.get(name, 0.0) + self.timer() - began

    def step(self, now: float) -> int:
        """One round of reading everything. Returns how many of its reads failed. A step that
        takes SLOW_STEP or longer is logged ("slow step") with how long each part took."""
        self.timings = {}
        began = self.timer()
        self._timed("spot", lambda: self._spot(now))  # first, so the live price is as of `now`
        self._timed("stream", lambda: self._stream_step(now))
        parts = [("index", lambda: self._index(now))]
        parts += [(h, lambda h=h: self._window(h, now)) for h in self.horizons]
        if self.kalshi is not None:
            parts.append(("kalshi", lambda: self._kalshi(now)))
        parts.append(("settlements", lambda: self._settlements(now)))
        failed = 0
        for name, part in parts:
            try:
                self._timed(name, part)
            except (httpx.HTTPError, ApiError) as e:
                failed += 1
                self._event(now, "error", part=name, error=repr(e)[:300])
                self.say(f"  {name}: {e!r}"[:200])
        self._timed("nowcast check", self._check_nowcast)
        self._after(now)
        took = self.timer() - began
        if took >= SLOW_STEP:
            self._event(now, "slow step", seconds=round(took, 2),
                        parts={k: round(v, 2) for k, v in sorted(self.timings.items(),
                                                                 key=lambda kv: -kv[1])
                               if v >= 0.05})
        if now >= self.next_status:
            self.next_status = now + self.status_every
            self.say(self.status(now))
        return failed

    def status(self, now: float) -> str:
        clock = datetime.fromtimestamp(now, UTC).strftime("%H:%M:%S UTC")
        latest = self.price_now()
        if latest is None:
            return f"{clock}  waiting for the BTC index"
        second, price = latest
        sigma = self.sigma
        vol = f"volatility {sigma:.1f} $/sqrt(s)" if sigma else "measuring volatility"
        live_now = self.live_now(now)
        head = f"{clock}  BTC "
        if live_now is not None:
            btc = self.nowcast.raw[live_now] + self.nowcast.bias
            count = len(in_estimate(self.spot.quotes(), now)) if self.spot else 0
            head += f"live {btc:,.2f} ({count} exchanges, +-{self.nowcast.error:.1f})  "
        lines = [head + f"1-min avg {price:,.2f}  {vol}"]
        for horizon in self.horizons:
            market = self.markets.get(horizon)
            if market is None:
                continue
            left = max(0, int(market.end - now))
            line = f"  {horizon:>3}  {left // 60}:{left % 60:02d} left"
            if market.price_to_beat is None:
                lines.append(line + "  waiting for the price to beat")
                continue
            line += f"  to beat {market.price_to_beat:,.2f} ({price - market.price_to_beat:+,.2f})"
            fair = self.fair.get(horizon)
            if fair:
                kind = "live" if fair["live"] is not None else "feed"
                p = fair[kind]
                line += f"  fair Up {p:.2f} ({kind})"
                bid = f"{market.best_bid:.2f}" if market.best_bid is not None else "-"
                ask = f"{market.best_ask:.2f}" if market.best_ask is not None else "-"
                line += f"  quote {bid}/{ask}"
                edges = taker_edges(p, market.best_bid, market.best_ask, market.fee_coefficient)
                line += "".join(f"  {e.side} {e.edge * 100:+.1f}c" for e in edges)
            lines.append(line)
        return "\n".join(lines)

    def run(self, interval: float = 1.0, sleep=time.sleep) -> None:
        now = self.clock()
        self._event(now, "start", horizons=list(self.horizons), depth=self.depth)
        self.say(f"Recording to {self.files.root.resolve()}  (Ctrl+C stops)")
        if self.spot is not None:
            self._reseed(now)
            self.spot.start()
        if self.stream is not None:
            self.stream.start()
        if self.index_feed is not None:
            self.index_feed.start()
        for horizon in self.horizons:  # windows that ended just before this start
            previous = window_at(horizon, now - HORIZONS[horizon])
            self.unsettled.setdefault(previous.slug, now)
        outcomes = self._recent_outcomes(now) if self._takers() or self._makers() else {}
        for name, account in self._takers():
            for closed in account.settle_from(outcomes, now):
                self._event(now, f"{name} settle", slug=closed.position.slug,
                            outcome=closed.outcome, pnl=closed.pnl)
        for name, maker in self._makers():
            for row in maker.settle_from(outcomes, now):
                self._event(now, f"{name} settle", slug=row["slug"], outcome=row["outcome"],
                            pnl=row["pnl"], fills=row["fills"], volume=row["volume"])
        failures = 0
        try:
            while True:
                began = self.clock()
                if self.step(began) == len(self.horizons) + 2 + (self.kalshi is not None):
                    failures += 1  # every read failed: likely offline, so back off
                else:
                    failures = 0
                if failures:
                    sleep(max(0.0, min(60.0, 2.0**failures) - (self.clock() - began)))
                else:
                    # Just after the next whole second, so each second gets its own step
                    sleep(max(0.0, next_tick(self.clock(), interval) - self.clock()))
        except KeyboardInterrupt:
            self.say("Stopped.")
        finally:
            if self.spot is not None:
                self.spot.stop()
            if self.stream is not None:
                self.stream.stop()
            if self.index_feed is not None:
                self.index_feed.stop()
            self._event(self.clock(), "stop")
            self.files.close()


def _round(p: float | None) -> float | None:
    return None if p is None else round(p, 4)


def next_tick(now: float, interval: float = 1.0, offset: float = 0.05) -> float:
    """The next whole multiple of `interval`, plus `offset`, after `now`."""
    tick = math.floor(now / interval) * interval + offset
    return tick if tick > now else tick + interval


def _stop(signum, frame):
    raise KeyboardInterrupt


def stay_awake(pid: int, which=shutil.which, start=subprocess.Popen):
    """Keep the Mac from sleeping while this recorder runs and the Mac is on mains power:
    macOS's `caffeinate -s` (system sleep is prevented on AC power only, so a laptop on battery
    still sleeps and saves its charge), ending by itself when process `pid` does (`-w`). It can't
    stop the sleep that closing a laptop's lid causes. None where there's no caffeinate."""
    path = which("caffeinate")
    if path is None:
        return None
    return start([path, "-s", "-w", str(pid)], stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="folder to save into")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between reads")
    parser.add_argument("--depth", type=int, default=15, help="book levels kept a side")
    parser.add_argument("--status-every", type=float, default=5.0,
                        help="seconds between status lines")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, _stop)  # the background service stops it this way
    try:
        held = lock(args.data)
    except AlreadyRunning:
        sys.exit("Already recording: another recorder, probably the background service, is "
                 "saving to this data folder.\nSee: uv run polybtc-service status")
    keys = load_keys(Path(__file__).resolve().parents[2])
    stay_awake(os.getpid())
    client = PublicClient(timeout=LIVE_TIMEOUT, attempts=1)

    def taker(name: str, rules, horizons: tuple[str, ...] = LENGTHS) -> ByHorizon:
        """A taker account whose orders arrive a second late; fills made at the price seen,
        before 2026-11-23, are kept apart once (`paper.archive_instant`)."""
        folder = args.data / name
        split_folder(folder, horizons)
        archive_instant(folder)
        return open_split(folder, lambda f: Paper(f, rules, delay=ORDER_DELAY), horizons)

    try:
        recorder = Recorder(client, Files(args.data), depth=args.depth,
                            status_every=args.status_every, spot=Spot(),
                            paper=taker("paper", RULES),
                            kalshi=KalshiClient(attempts=1, timeout=LIVE_TIMEOUT),
                            paper_kalshi=taker("paper-kalshi", KALSHI_RULES, ("15m",)),
                            stream=MarketStream(keys) if keys else None,
                            maker=open_split(args.data / "paper-maker", MakerAccount)
                            if keys else None,
                            paper_late=taker("paper-late", LATE_RULES),
                            maker_late=open_split(args.data / "paper-maker-late",
                                                  lambda f: MakerAccount(f, LATE_MAKER_RULES))
                            if keys else None,
                            paper_snap=taker("paper-snap", SNAP_RULES, ("15m",)),
                            rewards=RewardAccount(args.data / "paper-rewards") if keys else None,
                            rewards_quoting=False,  # stopped 2026-11-22: fills cost far more
                            ai=AiLive(ai_dir(args.data)) if keys else None,
                            paper_ai=taker("paper-ai", AI_RULES) if keys else None,
                            index_feed=IndexFeed(PublicClient(timeout=LIVE_TIMEOUT, attempts=1)))
        recorder.run(interval=args.interval)
    finally:
        client.close()
        held.close()


if __name__ == "__main__":
    main()
