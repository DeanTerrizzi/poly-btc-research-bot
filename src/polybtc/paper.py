"""Paper trading: what the trading rule would make on the live model, with simulated fills.

Nothing here sends an order: there is no account and no key. Each second the recorder asks
`Paper.consider` about each open window. When the rule (`strategy.decide`) buys, the account
sends a simulated order for that side at the price it saw (Up at the ask, Down at 1 - the bid),
at most one at a time and at most one fill per window. When the window settles, each winning
contract pays $1.

Orders arrive a second late (`delay`, ORDER_DELAY in the recorder). Each second the recorder
calls `arrive` with the open windows: an order sent a second ago fills at that second's price
if it's no worse than the price it saw (a limit order, so it may fill better), plus the taker
fee rounded as Polymarket charges it. Otherwise it's missed (a "miss" row), and the rule may try
again. A stop-loss sale (`stop_out`) also goes out a second late, at whatever the bid is then.
Until 2026-11-23 fills were at the price seen, that same second: the Kalshi-priced account
bought prices that other traders took within a quarter of a second, and paying a second later
turned its +2.2c a contract into -0.8c. Those fills are kept in trades-instant.jsonl
(`archive_instant`). We see the quotes once a second, so a second is the shortest delay we can
check; a real order from here would take a few hundred milliseconds.

What it still can't know: the size waiting at the price isn't checked. Treat a profit here as
a reason to look closer, not as money.

Saved in data/paper/<length>/trades.jsonl, one row per event:
  {"type": "fill", "t", "slug", "h", "side", "price", "contracts", "fee", "chance", "edge",
   "end", "sent", "seen"}   t: when it filled; sent: when the order went; seen: the price then
  {"type": "miss", "t", "slug", "h", "side", "seen", "price", "sent"}   price: what it was then
  {"type": "settle", "t", "slug", "outcome", "payout", "pnl"}
  {"type": "stop", "t", "slug", "price", "fee", "payout", "pnl"}   sold early (a stop-loss)
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from polybtc.api import WindowMarket
from polybtc.fees import split_fee
from polybtc.strategy import Decision, Rules, decide_late, decide_sides, decide_snap

START_BALANCE = 1000.0
RULES = Rules(threshold=0.05, contracts=10, min_left=10)
# The Kalshi-priced account: buy on Polymarket when Kalshi's bid for the same side of the same
# bet beats Polymarket's price plus fee by 0.5c (research.py, "Kalshi bid beats Polymarket")
KALSHI_RULES = Rules(threshold=0.005, contracts=10, min_left=10)
# The AI's account (ai.py): buy when its chance beats the price plus fee by 2c, set before any
# result was seen. Not in a window's last minute, which it never learned from.
AI_RULES = Rules(threshold=0.02, contracts=10, min_left=60)
ORDER_DELAY = 1.0  # seconds from a decision to its order reaching the exchange (the recorder's)
ARRIVE_EARLY = 0.25  # steps land a few milliseconds either side of the whole second
LATE_BY = 2.0  # an order checked later than this past its arrival (a slow step) is missed
INSTANT = "trades-instant.jsonl"


def archive_instant(folder: Path) -> list[Path]:
    """Keep an account's fills made at the price seen (before 2026-11-23) apart, once: each
    trades.jsonl under `folder` (the account's own and each length's) that holds such a fill (one
    without "sent") becomes trades-instant.jsonl, and the account starts again with orders that
    arrive a second late. A position open at that moment stays open in the kept file. Returns
    the kept files."""
    moved = []
    for sub in (folder, *sorted(p for p in folder.glob("*") if p.is_dir())):
        current, kept = sub / "trades.jsonl", sub / INSTANT
        if current.exists() and not kept.exists() and _has_instant_fill(current):
            current.rename(kept)
            moved.append(kept)
    return moved


def _has_instant_fill(path: Path) -> bool:
    with path.open() as f:
        for line in f:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("type") == "fill" and "sent" not in row:
                return True
    return False


def side_price(side: str, up_bid: float | None, up_ask: float | None) -> float | None:
    """What buying this side costs: Up at the ask, Down at 1 - Up's bid."""
    if side == "up":
        return up_ask
    return None if up_bid is None else round(1 - up_bid, 6)


def side_bid(side: str, up_bid: float | None, up_ask: float | None) -> float | None:
    """What selling this side gets: Up at the bid, Down at 1 - Up's ask."""
    if side == "up":
        return up_bid
    return None if up_ask is None else round(1 - up_ask, 6)


@dataclass
class Position:
    slug: str
    h: str
    side: str
    price: float
    contracts: float
    fee: float  # the whole fill's fee, as charged
    chance: float
    edge: float  # per contract, at entry
    t: float  # when it was bought
    end: int  # when its window settles

    @property
    def cost(self) -> float:
        return self.price * self.contracts + self.fee

    def value(self, up_mid: float | None) -> float:
        """What it's worth at the market's midpoint (at cost price if there's no quote)."""
        if up_mid is None:
            return self.price * self.contracts
        return self.contracts * (up_mid if self.side == "up" else 1 - up_mid)


@dataclass
class Order:
    """A buy on its way to the exchange: it fills on arrival at `seen` or better, or misses."""

    slug: str
    h: str
    side: str
    seen: float  # the price when it was sent: the order's limit
    chance: float
    edge: float
    sent: float
    end: int


@dataclass
class Closed:
    position: Position
    outcome: str
    payout: float
    pnl: float
    t: float

    @property
    def won(self) -> bool:
        return self.position.side == self.outcome


class Paper:
    def __init__(self, folder: Path, rules: Rules = RULES, start: float = START_BALANCE,
                 read_only: bool = False, delay: float = 0.0, file: str = "trades.jsonl"):
        """`delay`: seconds an order takes to arrive. 0 fills at the price seen, at once (the
        tests' default); the recorder uses ORDER_DELAY."""
        self.path = folder / file
        self.rules = rules
        self.start = start
        self.read_only = read_only
        self.delay = delay
        self.open: dict[str, Position] = {}
        self.closed: list[Closed] = []
        self.traded: set[str] = set()
        self.pending: dict[str, Order] = {}  # orders on their way, by window
        self.exits: dict[str, float] = {}  # stop-loss sales on their way: when they were sent
        self.missed = 0
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a line cut off by a crash
                if row.get("type") == "fill":
                    fields = {k: row[k] for k in Position.__dataclass_fields__}
                    self.open[row["slug"]] = Position(**fields)
                    self.traded.add(row["slug"])
                elif row.get("type") == "miss":
                    self.missed += 1
                elif row.get("type") in ("settle", "stop") and row["slug"] in self.open:
                    position = self.open.pop(row["slug"])
                    outcome = row["outcome"] if row["type"] == "settle" else "stopped"
                    self.closed.append(Closed(position, outcome, row["payout"], row["pnl"],
                                              row["t"]))

    def _append(self, row: dict) -> None:
        if self.read_only:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")

    def consider(self, now: float, market: WindowMarket, p_up: float | None = None,
                 chances: dict[str, float | None] | None = None) -> Position | None:
        """Buy into this window if the rule says so and it hasn't traded it yet. The fair
        value is `p_up` (Down's is 1 - p_up), or a separate chance for each side."""
        if self._busy(market):
            return None
        if chances is None:
            chances = {"up": p_up, "down": None if p_up is None else 1 - p_up}
        down_price = None if market.best_bid is None else round(1 - market.best_bid, 6)
        d = decide_sides(chances, market.best_ask, down_price, market.fee_coefficient,
                         self.rules, market.end - now)
        return self.take(now, market, d)

    def consider_late(self, now: float, market: WindowMarket) -> Position | None:
        """The late-favourite rule (`strategy.decide_late`, with this account's LateRules)."""
        if self._busy(market):
            return None
        d = decide_late(market.best_bid, market.best_ask, market.fee_coefficient, self.rules,
                        market.end - now)
        return self.take(now, market, d)

    def consider_snap(self, now: float, market: WindowMarket,
                      move: float | None) -> Position | None:
        """The 15-minute snap-back (`strategy.decide_snap`, with this account's SnapRules):
        `move` is how far the feed moved over the 15 minutes before the window, in standard
        deviations (`strategy.snap_move`)."""
        if self._busy(market):
            return None
        d = decide_snap(move, market.best_bid, market.best_ask, market.fee_coefficient,
                        self.rules, now - market.start)
        return self.take(now, market, d)

    def _busy(self, market: WindowMarket) -> bool:
        """Already traded, an order on its way, or no price to beat yet."""
        return market.slug in self.traded or market.slug in self.pending or \
            market.price_to_beat is None

    def take(self, now: float, market: WindowMarket, d: Decision | None) -> Position | None:
        """Act on a decision, at most once per window: with no delay, fill it now; otherwise
        send the order, and `arrive` fills it or misses."""
        if d is None or self._busy(market):
            return None
        if self.delay > 0:
            self.pending[market.slug] = Order(market.slug, market.horizon, d.side, d.price,
                                              d.chance, round(d.edge, 6), round(now, 3),
                                              market.end)
            return None
        return self._fill(now, market, d.side, d.price, d.chance, d.edge)

    def _fill(self, now: float, market: WindowMarket, side: str, price: float, chance: float,
              edge: float, order: Order | None = None) -> Position:
        contracts = self.rules.contracts
        fee = split_fee(price, contracts, market.fee_coefficient,
                        getattr(self.rules, "order_size", None))
        position = Position(market.slug, market.horizon, side, price, contracts, fee,
                            chance, round(edge, 6), round(now, 3), market.end)
        self.open[market.slug] = position
        self.traded.add(market.slug)
        late = {"sent": order.sent, "seen": order.seen} if order else {}
        self._append({"type": "fill", **asdict(position), **late})
        return position

    def arrive(self, now: float, markets: Iterable[WindowMarket]) -> list[tuple[str, object]]:
        """Orders sent a moment ago reach the exchange, at this second's prices for the open
        `markets`. A buy fills at the price now if it's no worse than the one it saw (better
        is fine: a limit order); else it's missed, as is one whose window has gone. A stop-loss
        sale sells at the bid now. Returns what happened: ("fill", Position), ("miss", the miss
        row) or ("stop", Closed)."""
        by_slug = {m.slug: m for m in markets}
        done: list[tuple[str, object]] = []
        for slug, order in list(self.pending.items()):
            due = order.sent + self.delay
            if now + ARRIVE_EARLY < due:
                continue
            del self.pending[slug]
            market = by_slug.get(slug)
            price = None if market is None else \
                side_price(order.side, market.best_bid, market.best_ask)
            if market is not None and now < market.end and now - due <= LATE_BY and \
                    price is not None and 0 < price <= order.seen + 1e-9:
                edge = order.edge + order.seen - price  # a better price is more edge
                done.append(("fill", self._fill(now, market, order.side, price, order.chance,
                                                edge, order)))
                continue
            self.missed += 1
            row = {"type": "miss", "t": round(now, 3), "slug": slug, "h": order.h,
                   "side": order.side, "seen": order.seen, "price": price, "sent": order.sent}
            self._append(row)
            done.append(("miss", row))
        for slug, sent in list(self.exits.items()):
            if now + ARRIVE_EARLY < sent + self.delay:
                continue
            position, market = self.open.get(slug), by_slug.get(slug)
            if position is None or market is None or now >= market.end:
                del self.exits[slug]  # gone, or its window ended: it settles
                continue
            bid = side_bid(position.side, market.best_bid, market.best_ask)
            if bid is None:
                continue  # no bid this second: it sells at the next one
            del self.exits[slug]
            closed = self._sell(now, slug, bid, market.fee_coefficient)
            if closed:
                done.append(("stop", closed))
        return done

    def stop_out(self, now: float, slug: str, price: float, theta: float) -> Closed | None:
        """Sell an open position before its window ends, as a taker: with no delay at `price`
        (the bid now); otherwise the sale goes out and `arrive` sells at the bid then."""
        if self.delay > 0:
            if slug in self.open:
                self.exits.setdefault(slug, round(now, 3))
            return None
        return self._sell(now, slug, price, theta)

    def _sell(self, now: float, slug: str, price: float, theta: float) -> Closed | None:
        position = self.open.pop(slug, None)
        if position is None:
            return None
        fee = split_fee(price, position.contracts, theta,
                        getattr(self.rules, "order_size", None))
        payout = round(price * position.contracts - fee, 6)
        closed = Closed(position, "stopped", payout, round(payout - position.cost, 6), now)
        self.closed.append(closed)
        self._append({"type": "stop", "t": round(now, 3), "slug": slug, "price": price,
                      "fee": fee, "payout": payout, "pnl": closed.pnl})
        return closed

    def settle(self, slug: str, outcome: str, now: float) -> Closed | None:
        self.exits.pop(slug, None)
        position = self.open.pop(slug, None)
        if position is None or outcome not in ("up", "down"):
            if position is not None:
                self.open[slug] = position
            return None
        payout = position.contracts if position.side == outcome else 0.0
        closed = Closed(position, outcome, payout, round(payout - position.cost, 6), now)
        self.closed.append(closed)
        self._append({"type": "settle", "t": round(now, 3), "slug": slug, "outcome": outcome,
                      "payout": payout, "pnl": closed.pnl})
        return closed

    def settle_from(self, outcomes: Mapping[str, str], now: float) -> list[Closed]:
        """Settle open positions whose windows' outcomes are known (after a restart, say)."""
        return [c for slug in list(self.open) if slug in outcomes
                if (c := self.settle(slug, outcomes[slug], now))]

    def summary(self, up_mids: Mapping[str, float] | None = None) -> dict:
        up_mids = up_mids or {}
        realized = sum(c.pnl for c in self.closed)
        open_cost = sum(p.cost for p in self.open.values())
        open_value = sum(p.value(up_mids.get(p.slug)) for p in self.open.values())
        fills = [c.position for c in self.closed] + list(self.open.values())
        wins = sum(c.won for c in self.closed)
        return {
            "start": self.start,
            "equity": round(self.start + realized - open_cost + open_value, 2),
            "realized": round(realized, 2),
            "unrealized": round(open_value - open_cost, 2),
            "trades": len(self.closed),
            "open": len(self.open),
            "wins": wins,
            "win_rate": wins / len(self.closed) if self.closed else None,
            "stopped": sum(c.outcome == "stopped" for c in self.closed),
            "missed": self.missed,  # orders that arrived to find the price gone
            "delay": self.delay,
            "fees": round(sum(p.fee for p in fills), 2),
            "avg_edge": sum(p.edge for p in fills) / len(fills) if fills else None,
            "rules": asdict(self.rules),
        }

    def history(self, limit: int = 200) -> list[dict]:
        """Trades, newest first: closed ones with their results, open ones without."""
        rows = [{**asdict(p), "status": "open"} for p in self.open.values()]
        rows += [{**asdict(c.position),
                  "status": "stopped" if c.outcome == "stopped" else "won" if c.won else "lost",
                  "outcome": c.outcome, "pnl": c.pnl, "settled": c.t} for c in self.closed]
        rows.sort(key=lambda r: r["t"], reverse=True)
        return rows[:limit]

    def equity_curve(self) -> list[tuple[float, float]]:
        """(time, equity) after each settlement, starting from the start balance."""
        equity, points = self.start, []
        if self.closed:
            points.append((min(c.position.t for c in self.closed), equity))
        for c in sorted(self.closed, key=lambda c: c.t):
            equity += c.pnl
            points.append((c.t, round(equity, 2)))
        return points
