"""Market making on Polymarket US, simulated: resting bids and asks for Up around a fair value.

Makers pay no fee on Polymarket US (takers pay up to 2.4c a contract), so a maker earns the gap
between its prices and the fair value, if the traders who take its orders aren't simply
better informed. Kalshi's makers as a group earned about nothing (docs/STRATEGIES.md), so the
question is whether quoting around a *good* fair value, with care, does better. The 5- and
15-minute BTC windows have no liquidity rewards (polymarket.us/rewards, checked 2026-11-18),
so the spread is all a maker earns there.

The quoting rule (`desired_quotes`), for one window each second:
- the fair value is Kalshi's live midpoint for the 15-minute window (the same bet, far busier)
  and the live model's chance of Up otherwise (`maker_fair`)
- lean against what's held: the fair value moves by `skew` per contract of Up held, so a
  long position makes both quotes cheaper (keener to sell, less keen to buy)
- bid at least `edge` below it and ask at least `edge` above, on the 1c grid, never crossing
  the book (a bid below the best ask, an ask above the best bid): resting orders only. With
  `improve` off, never better than the market's own best bid or ask either: it joins the line
  there instead of stepping in front of it, where the first trader to arrive is often the
  one who knows the price is about to move
- no new quotes in the last `stop_before_end` seconds, or when the fair value is outside
  `band` (near-certain outcomes are where informed traders pick off resting orders), and no
  more buying past `max_position` contracts held (nor selling past -max_position)

How fills are simulated (`MakerWindow`), honestly:
- an order joins the back of the queue at its price: everything already resting there
  (from the live book) trades first. Later books can only shorten that line (people ahead
  cancel); newcomers join behind.
- it fills only when real trades from Polymarket's stream reach it. The prints of one taker
  order (same time, same side) are taken together: those at our price first use up the
  queue ahead, and if the order went through our price, our order was used up on the way.
- if the book later shows the other side at or through our price, someone crossed it: we're
  filled there, which is exactly when the price has moved against us
- orders and cancels take `latency` seconds to arrive, so an order being cancelled can still
  be filled in the meantime, as it would be for real
- a kept quote keeps its place; a moved quote is cancelled and goes to the back of the new line.
  With `keep_within`, an order close enough to the new price stays put: the front of a line is
  filled by small, ordinary trades, the back only by the big sweeps that know something

What it can't know: how other traders would react to our orders, and the exact queue (books
arrive about once a second). Selling Up without holding it is buying Down: on Polymarket US one
book serves both, so an ask for Up at p is a bid for Down at 1 - p, and holding it ties up 1 - p.

`MakerAccount` runs the rule over many windows. The recorder runs one live (data/paper-maker/)
and `makerlab.py` replays recorded days through another, so both use exactly this code.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from polybtc.api import Book

TICK = 0.01
EPS = 1e-9
SELL_HITS_BIDS = "ORDER_SIDE_SELL"  # a taker selling Up fills resting bids
BUY_LIFTS_ASKS = "ORDER_SIDE_BUY"  # a taker buying Up fills resting asks
START_BALANCE = 1000.0


@dataclass(frozen=True)
class MakerRules:
    edge: float = 0.01  # dollars: quotes at least this far from the fair value
    size: float = 10.0  # contracts per quote
    max_position: float = 50.0  # contracts of Up held, either way
    skew: float = 0.0005  # dollars the fair value leans per contract held
    stop_before_end: int = 30  # seconds: no quotes in a window's last seconds
    band: tuple[float, float] = (0.05, 0.95)  # quote only when the fair value is inside this
    latency: float = 0.3  # seconds before an order or a cancel reaches the exchange
    fair: str = "auto"  # the fair value quoted around (`maker_fair`): auto, model, market, blend
    improve: bool = True  # may step in front of the best price; False: only join it or wait
    keep_within: float = 0.0  # dollars: leave a resting order (and its place in line) while
    # it's this close to where the rule would put it and still on the right side of fair value
    mode: str = "spread"  # "spread": quote both sides around fair value; "late": `late_quotes`;
    # "reward": `reward_quotes`, resting at the best prices for the daily window's rewards
    late_left: int = 30  # late mode: seconds before the end when the bid goes in
    late_trigger: float = 0.98  # late mode: the market's own bid that makes a side the favourite
    late_price: float = 0.99  # late mode: what it bids for the favourite
    reward_ticks: int = 0  # reward mode: ticks behind the market's best bid and ask


MAKER_RULES = MakerRules()
# The late favourite bid: rest a 99c bid for the near-certain side in a window's last 30 s.
# Sellers into 99c bids are most of the late trades on the tape, and a 99c favourite there won
# 99.66% of the time over a month (tape.py); as a maker it pays no fee.
LATE_MAKER_RULES = MakerRules(mode="late", stop_before_end=2, band=(0.0, 1.0))
# The daily window's liquidity rewards (rewards.py): 1,000 contracts resting at the best bid and
# the best ask, so about $1,000 tied up, up to 3,000 held either way, nothing in the last half
# hour (when the price runs to 0 or 1), and only while the midpoint is between 10c and 90c.
REWARD_MAKER_RULES = MakerRules(mode="reward", size=1000.0, max_position=3000.0,
                                stop_before_end=1800, band=(0.10, 0.90), improve=False)


@dataclass(frozen=True)
class Quote:
    side: str  # "bid" (buy Up) or "ask" (sell Up)
    price: float
    size: float


def _floor_tick(x: float) -> float:
    return round(math.floor(round(x / TICK, 6)) * TICK, 2)


def _ceil_tick(x: float) -> float:
    return round(math.ceil(round(x / TICK, 6)) * TICK, 2)


def desired_quotes(fair: float | None, book: Book | None, position: float,
                   seconds_left: float, rules: MakerRules) -> list[Quote]:
    """The bid and ask to have resting now (either may be left out)."""
    if rules.mode == "late":
        return late_quotes(book, position, seconds_left, rules)
    if rules.mode == "reward":
        return reward_quotes(book, position, seconds_left, rules)
    if fair is None or book is None or seconds_left < rules.stop_before_end:
        return []
    if not rules.band[0] <= fair <= rules.band[1]:
        return []
    center = fair - rules.skew * position
    quotes = []
    if position < rules.max_position:
        bid = _floor_tick(center - rules.edge)
        if book.best_ask is not None:
            bid = min(bid, round(book.best_ask - TICK, 2))
        if not rules.improve and book.best_bid is not None:
            bid = min(bid, book.best_bid)
        if TICK <= bid <= 1 - TICK:
            quotes.append(Quote("bid", bid, min(rules.size, rules.max_position - position)))
    if position > -rules.max_position:
        ask = _ceil_tick(center + rules.edge)
        if book.best_bid is not None:
            ask = max(ask, round(book.best_bid + TICK, 2))
        if not rules.improve and book.best_ask is not None:
            ask = max(ask, book.best_ask)
        if TICK <= ask <= 1 - TICK:
            quotes.append(Quote("ask", ask, min(rules.size, rules.max_position + position)))
    return quotes


def late_quotes(book: Book | None, position: float, seconds_left: float,
                rules: MakerRules) -> list[Quote]:
    """The late favourite bid. In a window's last `late_left` seconds, when the market's best
    bid for a side is at least `late_trigger`, rest a bid for that side at `late_price` (for
    Down: an ask for Up at 1 - late_price, which is the same order). It joins the line already
    waiting there, and never crosses: if the favourite is offered at that price, a taker could
    buy it (`strategy.decide_late`), but this order only waits."""
    if book is None or not rules.stop_before_end <= seconds_left <= rules.late_left:
        return []
    if book.best_bid is not None and book.best_bid >= rules.late_trigger - EPS and \
            position < rules.max_position and \
            (book.best_ask is None or book.best_ask > rules.late_price + EPS):
        return [Quote("bid", rules.late_price, min(rules.size, rules.max_position - position))]
    low = round(1 - rules.late_price, 2)
    if book.best_ask is not None and book.best_ask <= 1 - rules.late_trigger + EPS and \
            position > -rules.max_position and \
            (book.best_bid is None or book.best_bid < low - EPS):
        return [Quote("ask", low, min(rules.size, rules.max_position + position))]
    return []


def reward_quotes(book: Book | None, position: float, seconds_left: float,
                  rules: MakerRules) -> list[Quote]:
    """Rest at the market's own best bid and best ask (or `reward_ticks` behind them), where
    the liquidity rewards score highest, without a fair value of our own: joining the line
    others already formed, never stepping in front. Up to `max_position` held either way."""
    if book is None or book.best_bid is None or book.best_ask is None or \
            seconds_left < rules.stop_before_end:
        return []
    if not rules.band[0] <= (book.best_bid + book.best_ask) / 2 <= rules.band[1]:
        return []
    quotes = []
    bid = round(book.best_bid - rules.reward_ticks * TICK, 2)
    ask = round(book.best_ask + rules.reward_ticks * TICK, 2)
    if position < rules.max_position and bid >= TICK:
        quotes.append(Quote("bid", bid, min(rules.size, rules.max_position - position)))
    if position > -rules.max_position and ask <= 1 - TICK:
        quotes.append(Quote("ask", ask, min(rules.size, rules.max_position + position)))
    return quotes


def queue_ahead(book: Book | None, side: str, price: float) -> float:
    """Contracts already resting at `price` on that side: they trade before a new order."""
    if book is None:
        return 0.0
    levels = book.bids if side == "bid" else book.asks
    return sum(lv.qty for lv in levels if abs(lv.price - price) < EPS)


def _beyond(side: str, price: float, ours: float) -> bool:
    """Whether a trade at `price` went through our order's price (worse for the taker)."""
    return price < ours - EPS if side == "bid" else price > ours + EPS


def _at(price: float, ours: float) -> bool:
    return abs(price - ours) < EPS


@dataclass
class Order:
    side: str
    price: float
    size: float
    queue: float  # contracts ahead of it at its price
    active_from: float  # when it reaches the exchange
    cancel_at: float | None = None  # when its cancel reaches the exchange
    filled: float = 0.0
    fair: float | None = None  # the fair value when it was placed

    @property
    def remaining(self) -> float:
        return self.size - self.filled

    def live(self, t: float) -> bool:
        return self.active_from <= t and (self.cancel_at is None or t < self.cancel_at) \
            and self.remaining > EPS


@dataclass(frozen=True)
class Fill:
    t: float
    slug: str
    side: str  # "buy" (Up, from our bid) or "sell" (Up, from our ask)
    price: float
    qty: float
    fair: float | None  # the fair value when the order was placed
    how: str = "trade"  # "trade" (a taker reached it) or "crossed" (the book went through it)

    @property
    def edge(self) -> float | None:
        """What it was worth by the fair value at placing, per contract."""
        if self.fair is None:
            return None
        return self.fair - self.price if self.side == "buy" else self.price - self.fair


@dataclass
class MakerWindow:
    """One window's simulated quoting: resting orders, fills, and what's held."""

    slug: str
    end: int
    rules: MakerRules = field(default_factory=MakerRules)
    orders: list[Order] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    position: float = 0.0  # net contracts of Up
    cash: float = 0.0  # paid and received for them
    volume: float = 0.0  # contracts traded

    def working(self, side: str) -> Order | None:
        """The order on that side that isn't being cancelled."""
        found = [o for o in self.orders if o.side == side and o.cancel_at is None
                 and o.remaining > EPS]
        return found[-1] if found else None

    def requote(self, now: float, quotes: list[Quote], book: Book | None,
                fair: float | None) -> None:
        wanted = {q.side: q for q in quotes}
        for side in ("bid", "ask"):
            current, want = self.working(side), wanted.get(side)
            if current and want and _at(current.price, want.price):
                continue  # same price: keep its place in the queue
            if current and want and abs(current.price - want.price) <= \
                    self.rules.keep_within + EPS and fair is not None and \
                    (current.price < fair if side == "bid" else current.price > fair):
                continue  # close enough, and still worth having: keep its place
            if current:
                current.cancel_at = now + self.rules.latency
            if want:
                self.orders.append(Order(side, want.price, want.size,
                                         queue_ahead(book, side, want.price),
                                         now + self.rules.latency, fair=fair))
        self.orders = [o for o in self.orders if o.remaining > EPS and
                       (o.cancel_at is None or o.cancel_at > now - 5)]

    def cancel_all(self, now: float) -> None:
        for order in self.orders:
            if order.cancel_at is None:
                order.cancel_at = now + self.rules.latency

    def _fill(self, t: float, order: Order, qty: float, how: str) -> Fill:
        order.filled += qty
        side = "buy" if order.side == "bid" else "sell"
        fill = Fill(t, self.slug, side, order.price, qty, order.fair, how)
        self.fills.append(fill)
        sign = 1 if side == "buy" else -1
        self.position += sign * qty
        self.cash -= sign * order.price * qty
        self.volume += qty
        return fill

    def on_taker(self, t: float, taker_side: str,
                 prints: Iterable[tuple[float, float]]) -> list[Fill]:
        """One taker order's prints on Polymarket ((price, qty) each): fill our resting
        orders it would have reached."""
        side = {SELL_HITS_BIDS: "bid", BUY_LIFTS_ASKS: "ask"}.get(taker_side)
        prints = list(prints)
        if side is None or not prints:
            return []
        made: list[Fill] = []
        taken = 0.0
        for order in sorted((o for o in self.orders if o.side == side and o.live(t)),
                            key=lambda o: -o.price if side == "bid" else o.price):
            at = sum(q for p, q in prints if _at(p, order.price))
            through = sum(q for p, q in prints if _beyond(side, p, order.price))
            if through > EPS:  # it went past our price: the line at our price was used up
                take = through + at - min(order.queue, at)
                order.queue = 0.0
            elif at > EPS:
                take = at - order.queue
                order.queue = max(0.0, order.queue - at)
            else:
                continue
            take = min(order.remaining, take, at + through - taken)
            if take > EPS:
                taken += take
                made.append(self._fill(t, order, take, "trade"))
        return made

    def on_trade(self, t: float, price: float, qty: float, taker_side: str) -> list[Fill]:
        """A single print: `on_taker` with one price."""
        return self.on_taker(t, taker_side, [(price, qty)])

    def on_book(self, t: float, book: Book | None) -> list[Fill]:
        """A new book: the line ahead of each order can only have shortened, and an order the
        other side now reaches was crossed (filled at its price)."""
        if book is None:
            return []
        made: list[Fill] = []
        for order in self.orders:
            if order.remaining <= EPS:
                continue
            order.queue = min(order.queue, queue_ahead(book, order.side, order.price))
            if not order.live(t):
                continue
            if order.side == "bid":  # an ask at or below our bid would have sold to us
                reach = sum(lv.qty for lv in book.asks if lv.price <= order.price + EPS)
            else:  # a bid at or above our ask would have bought from us
                reach = sum(lv.qty for lv in book.bids if lv.price >= order.price - EPS)
            if reach > EPS:
                made.append(self._fill(t, order, min(order.remaining, reach), "crossed"))
        return made

    def settle(self, outcome: str) -> float:
        """Profit or loss once the window settles: what's held pays $1 a contract if Up won."""
        return self.cash + self.position * (1.0 if outcome == "up" else 0.0)

    def value(self, up_mid: float | None) -> float:
        """What it's worth now, holding at the market's midpoint (at nothing if unknown)."""
        return self.cash + self.position * (up_mid if up_mid is not None else 0.5)


def microprice(book: Book | None) -> float | None:
    """The market's own fair price: the best bid and ask weighted by the size on the *other*
    side, so it leans toward the side about to give way."""
    if book is None or not book.bids or not book.asks:
        return None
    bid, ask = book.bids[0], book.asks[0]
    if bid.qty + ask.qty <= 0:
        return (bid.price + ask.price) / 2
    return (bid.price * ask.qty + ask.price * bid.qty) / (bid.qty + ask.qty)


def maker_fair(horizon: str, model_up: float | None, kalshi: dict | None,
               to_beat: float | None, source: str = "auto",
               book: Book | None = None) -> float | None:
    """The fair value to quote around.
    - "auto": Kalshi's midpoint for the 15-minute window when it's the same bet and has both
      prices, the live model's chance of Up otherwise
    - "model": the live model's chance of Up
    - "market": Polymarket's own microprice (quoting around it joins the best prices)
    - "blend": the average of "auto" and "market"
    """
    if source == "model":
        return model_up
    if source == "market":
        return microprice(book)
    auto = model_up
    if horizon == "15m" and kalshi and to_beat is not None \
            and kalshi.get("strike") is not None and abs(kalshi["strike"] - to_beat) < 0.005 \
            and kalshi.get("bid") is not None and kalshi.get("ask") is not None:
        auto = (kalshi["bid"] + kalshi["ask"]) / 2
    if source == "blend":
        market = microprice(book)
        return auto if market is None else market if auto is None else (auto + market) / 2
    return auto


def taker_orders(rows: Iterable[Mapping]) -> list[tuple[float, str, str, list]]:
    """Recorded or streamed trades grouped into taker orders: consecutive prints with the same
    market, exchange time and taker side. Each is (when received, slug, taker side,
    [(price, qty), ...])."""
    out: list[tuple[float, str, str, list]] = []
    key = None
    for r in rows:
        k = (r["slug"], r.get("time"), r.get("taker_side"))
        if k == key and out:
            out[-1][3].append((r["price"], r["qty"]))
        else:
            out.append((r["t"], r["slug"], r.get("taker_side", ""), [(r["price"], r["qty"])]))
            key = k
    return out


class MakerAccount:
    """The market maker over many windows, with what it made.

    With a folder it's the live paper account: fills and settlements are appended to
    folder/trades.jsonl and reloaded on start (resting orders aren't: they're placed again).
    Without one it's a replay's, kept in memory.

    Rows: {"type": "fill", "t", "slug", "h", "end", "side", "price", "qty", "fair", "how"}
          {"type": "settle", "t", "slug", "h", "end", "outcome", "position", "cash", "pnl",
           "fills", "volume"}
    """

    def __init__(self, folder: Path | None = None, rules: MakerRules = MAKER_RULES,
                 start: float = START_BALANCE, read_only: bool = False,
                 keep_fills: int | None = 2000):
        self.path = folder / "trades.jsonl" if folder else None
        self.rules = rules
        self.start = start
        self.read_only = read_only
        self.keep_fills = keep_fills  # recent fills kept for the app (None: all)
        self.windows: dict[str, MakerWindow] = {}
        self.meta: dict[str, tuple[str, int]] = {}  # slug -> (horizon, end)
        self.settled: dict[str, dict] = {}  # slug -> its settle row
        self.recent: list[dict] = []  # fill rows, oldest first
        self.fill_count = 0
        self.edge_sum = 0.0
        self.edge_count = 0
        self._load()

    # Saving

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        with self.path.open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a line cut off by a crash
                if row.get("type") == "fill" and row["slug"] not in self.settled:
                    w = self.window(row["slug"], row["h"], row["end"])
                    sign = 1 if row["side"] == "buy" else -1
                    w.position += sign * row["qty"]
                    w.cash -= sign * row["price"] * row["qty"]
                    w.volume += row["qty"]
                    w.fills.append(Fill(row["t"], row["slug"], row["side"], row["price"],
                                        row["qty"], row.get("fair"), row.get("how", "trade")))
                    self._count(row)
                elif row.get("type") == "settle":
                    self.settled[row["slug"]] = row
                    self.windows.pop(row["slug"], None)

    def _append(self, row: dict) -> None:
        if self.path is None or self.read_only:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")

    def _count(self, row: dict) -> None:
        self.fill_count += 1
        if row.get("fair") is not None:
            edge = (row["fair"] - row["price"]) if row["side"] == "buy" else \
                (row["price"] - row["fair"])
            self.edge_sum += edge * row["qty"]
            self.edge_count += row["qty"]
        self.recent.append(row)
        if self.keep_fills is not None and len(self.recent) > self.keep_fills:
            del self.recent[: len(self.recent) - self.keep_fills]

    def _record(self, fills: list[Fill]) -> list[Fill]:
        for f in fills:
            h, end = self.meta.get(f.slug, ("", 0))
            row = {"type": "fill", "t": round(f.t, 3), "slug": f.slug, "h": h, "end": end,
                   "side": f.side, "price": f.price, "qty": round(f.qty, 4),
                   "fair": None if f.fair is None else round(f.fair, 4), "how": f.how}
            self._count(row)
            self._append(row)
        return fills

    # What the recorder (or a replay) calls

    def window(self, slug: str, horizon: str, end: int) -> MakerWindow:
        if slug not in self.windows:
            self.windows[slug] = MakerWindow(slug, end, self.rules)
            self.meta[slug] = (horizon, end)
        return self.windows[slug]

    def on_trades(self, rows: Iterable[Mapping]) -> list[Fill]:
        """Trades seen on Polymarket (trades.jsonl rows, in order)."""
        made: list[Fill] = []
        for t, slug, taker_side, prints in taker_orders(rows):
            w = self.windows.get(slug)
            if w is not None:
                made += w.on_taker(t, taker_side, prints)
        return self._record(made)

    def quote(self, now: float, slug: str, horizon: str, end: int, fair: float | None,
              book: Book | None) -> list[Fill]:
        """This second's quotes for one window, given its fair value and its live book. Returns
        any fills the new book shows (orders it crossed)."""
        if slug in self.settled:
            return []
        w = self.window(slug, horizon, end)
        made = w.on_book(now, book)
        if book is None:
            w.cancel_all(now)  # no live book: don't leave orders resting blind
        else:
            w.requote(now, desired_quotes(fair, book, w.position, end - now, self.rules),
                      book, fair)
        return self._record(made)

    def settle(self, slug: str, outcome: str, now: float) -> dict | None:
        w = self.windows.pop(slug, None)
        if w is None or outcome not in ("up", "down") or slug in self.settled:
            if w is not None:
                self.windows[slug] = w
            return None
        h, end = self.meta.get(slug, ("", w.end))
        row = {"type": "settle", "t": round(now, 3), "slug": slug, "h": h, "end": end,
               "outcome": outcome, "position": round(w.position, 4), "cash": round(w.cash, 4),
               "pnl": round(w.settle(outcome), 4), "fills": len(w.fills),
               "volume": round(w.volume, 4)}
        row.update(self._settle_extra(slug, row))
        if not w.volume and not row.get("seconds"):
            return None  # never traded (nor quoted for rewards): nothing to keep
        self.settled[slug] = row
        self._append(row)
        return row

    def _settle_extra(self, slug: str, row: dict) -> dict:
        """More for a window's settle row (the rewards account adds its rewards)."""
        return {}

    def settle_from(self, outcomes: Mapping[str, str], now: float) -> list[dict]:
        """Settle windows whose outcomes are known (after a restart, say)."""
        return [r for slug in list(self.windows) if slug in outcomes
                if (r := self.settle(slug, outcomes[slug], now))]

    # What the app shows

    def working(self, slug: str) -> dict | None:
        """The window's quotes now and what it holds, for the live page."""
        w = self.windows.get(slug)
        if w is None:
            return None
        bid, ask = w.working("bid"), w.working("ask")
        return {"bid": bid.price if bid else None, "bid_size": bid.remaining if bid else None,
                "bid_queue": round(bid.queue, 2) if bid else None,
                "ask": ask.price if ask else None, "ask_size": ask.remaining if ask else None,
                "ask_queue": round(ask.queue, 2) if ask else None,
                "position": round(w.position, 4), "cash": round(w.cash, 4),
                "fills": len(w.fills), "volume": round(w.volume, 4)}

    def summary(self, up_mids: Mapping[str, float] | None = None) -> dict:
        up_mids = up_mids or {}
        rows = list(self.settled.values())
        realized = sum(r["pnl"] for r in rows)
        traded = [w for w in self.windows.values() if w.volume]
        unrealized = sum(w.value(up_mids.get(slug)) for slug, w in self.windows.items()
                         if w.volume)
        volume = sum(r["volume"] for r in rows) + sum(w.volume for w in traded)
        wins = sum(r["pnl"] > 0 for r in rows)
        return {
            "start": self.start,
            "equity": round(self.start + realized + unrealized, 2),
            "realized": round(realized, 2),
            "unrealized": round(unrealized, 2),
            "windows": len(rows),
            "open": len(traded),
            "wins": wins,
            "win_rate": wins / len(rows) if rows else None,
            "fills": self.fill_count,
            "volume": round(volume, 2),
            "per_contract": realized / sum(r["volume"] for r in rows) if rows and
            sum(r["volume"] for r in rows) else None,
            "avg_edge": self.edge_sum / self.edge_count if self.edge_count else None,
            "rules": {**asdict(self.rules), "band": list(self.rules.band)},
        }

    def history(self, limit: int = 200) -> list[dict]:
        """Windows traded, newest first: settled ones with their results, open ones without."""
        rows = [{"slug": slug, "h": self.meta.get(slug, ("", 0))[0], "end": w.end,
                 "status": "open", "position": round(w.position, 4), "cash": round(w.cash, 4),
                 "fills": len(w.fills), "volume": round(w.volume, 4)}
                for slug, w in self.windows.items() if w.volume]
        rows += [{**r, "status": "won" if r["pnl"] > 0 else "lost" if r["pnl"] < 0 else "flat"}
                 for r in self.settled.values()]
        rows.sort(key=lambda r: r["end"], reverse=True)
        return rows[:limit]

    def fills(self, limit: int = 200) -> list[dict]:
        return list(reversed(self.recent[-limit:]))

    def equity_curve(self) -> list[tuple[float, float]]:
        """(time, equity) after each settlement, starting from the start balance."""
        rows = sorted(self.settled.values(), key=lambda r: r["t"])
        if not rows:
            return []
        equity, points = self.start, [(rows[0]["end"] - 1, self.start)]
        for r in rows:
            equity += r["pnl"]
            points.append((r["t"], round(equity, 2)))
        return points
