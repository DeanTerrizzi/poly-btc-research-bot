"""polybtc-research: which ways of trading these markets would have made money?

Tests a list of strategies on the downloaded history (run polybtc-history first), all with the
same honest accounting: buy at the price that was on offer then (Up at its ask, Down at 1 - the
Up bid), pay the taker fee of that venue, hold to settlement. Polymarket US's prices are once
a minute; Kalshi's are each minute's last bid and ask. Days are split as in polybtc-calibrate:
rules with a choice in them are chosen on the first two thirds ("explore") and judged on the
rest ("check").

The strategies:

Structural (no forecast needed)
- Same-end pairs: two markets that settle at the same second on the same index. Up on the
  lower starting price plus Down on the higher (or on the same) pays at least $1 whatever
  happens, so a combined cost under $1 is a sure profit. Pairs: Polymarket against Kalshi
  (identical bets), and Polymarket's 5-minute, 15-minute and hourly windows ending together,
  on either venue.

Following prices
- Favourites and longshots: buying a side at each price level. Are favourites underpriced,
  longshots overpriced (the "favourite-longshot bias")?
- Late favourites: buy the side priced 80-99c (or 90-99c) a minute or two before the end.
- Longshots: buy the side priced under 10c a minute before the end.
- Follow Kalshi: Kalshi trades far more. Buy on Polymarket when Kalshi's midpoint says the
  side is worth more than its price plus the fee (and the reverse, following Polymarket on
  Kalshi): does one venue lead the other?

Patterns
- Streaks: does a window tend to end the way the one before it did?
- Time of day: hours (UTC) that ended Up unusually often on explore days, traded on check
  days.

Models
- Fair value: the default model's taker trades (as in polybtc-calibrate).

Who makes money on Kalshi (`--trades N` downloads the last N days of Kalshi's trades first)
- Every Kalshi trade has a maker (a resting order) and a taker. Settling each one shows
  whether makers or takers earned money, at which prices and when: whether market making
  could work where taking doesn't.

What this can't see: order sizes (whether the price was there for more than a few
contracts), the delay before an order lands, and, for pairs across venues, whether both
prices were there at the very same second. Anything that looks good here gets checked on the
recorder's second-by-second data before anyone trusts it.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from polybtc import kalshi
from polybtc.calibrate import MinuteVol, day_points, split_days
from polybtc.calibrate import trades as model_trades
from polybtc.fairvalue import DEFAULT_MODEL
from polybtc.fees import DEFAULT_THETA
from polybtc.fees import taker_fee as pm_fee
from polybtc.history import (
    DATA_DIR,
    day_start,
    days_with,
    history_dir,
    load_index,
    load_kind,
    load_windows,
    write_rows,
)
from polybtc.split import LENGTH_NAMES, add_length_arg, lengths, save_report

PRICE_BUCKETS = [(0.01, 0.05), (0.05, 0.10), (0.10, 0.20), (0.20, 0.35), (0.35, 0.50),
                 (0.50, 0.65), (0.65, 0.80), (0.80, 0.90), (0.90, 0.95), (0.95, 0.99)]


# One market, as research sees it ---------------------------------------------------------

@dataclass
class Instrument:
    """A market on some venue: what it settles on, and what each side cost (fee included)
    at each moment we have a price for."""

    venue: str  # "polymarket" or "kalshi"
    h: str  # "5m", "15m", "1h"
    key: str
    start: int
    end: int
    strike: float
    outcome: str  # "up" or "down"
    # moment (unix second) -> (Up price, Down price); None where that side had no offer
    prices: dict[int, tuple[float | None, float | None]] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{'PM' if self.venue == 'polymarket' else 'Kalshi'} {self.h}"

    def fee(self, price: float) -> float:
        return pm_fee(price, theta=DEFAULT_THETA) if self.venue == "polymarket" else \
            kalshi.taker_fee(price)

    def cost(self, side: str, moment: int) -> float | None:
        """Price plus fee of one contract of `side` at `moment`, if it was on offer."""
        up, down = self.prices.get(moment, (None, None))
        price = up if side == "up" else down
        if price is None or not 0 < price < 1:
            return None
        return price + self.fee(price)

    def price(self, side: str, moment: int) -> float | None:
        up, down = self.prices.get(moment, (None, None))
        return up if side == "up" else down


def polymarket(row: dict) -> Instrument | None:
    if not row.get("outcome") or row.get("to_beat") is None:
        return None
    inst = Instrument("polymarket", row["h"], row["slug"], row["start"], row["end"],
                      row["to_beat"], row["outcome"])
    for ts, up, down in row.get("prices") or []:
        moment = ts + 60  # a point labeled with a minute's start was taken near its end
        if moment < row["end"]:
            inst.prices[moment] = (up or None, down or None)
    return inst


def kalshi_market(row: dict) -> Instrument | None:
    if not row.get("outcome") or row.get("strike") is None:
        return None
    inst = Instrument("kalshi", "15m", row["ticker"], row["start"], row["end"], row["strike"],
                      row["outcome"])
    for end, bid, ask, _volume in row.get("candles") or []:
        if end < row["end"]:
            inst.prices[end] = (ask, None if bid is None else round(1 - bid, 6))
    return inst


# Results --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Bet:
    day: date
    key: str  # what it was in (for clustering: bets in one window aren't independent)
    cost: float  # paid, fees included
    payout: float  # received at settlement

    @property
    def pnl(self) -> float:
        return self.payout - self.cost


def stats(bets: Sequence[Bet]) -> dict | None:
    """Count, share that made money, average cost, mean P&L with two standard errors
    (clustered by window), and the total."""
    if not bets:
        return None
    n = len(bets)
    mean = sum(b.pnl for b in bets) / n
    clusters: dict[str, float] = defaultdict(float)
    for b in bets:
        clusters[b.key] += b.pnl - mean
    se = math.sqrt(sum(v * v for v in clusters.values())) / n
    return {"n": n, "won": sum(b.pnl > 0 for b in bets) / n,
            "cost": sum(b.cost for b in bets) / n, "mean": mean, "se2": 2 * se,
            "total": sum(b.pnl for b in bets), "windows": len(clusters)}


def by_split(bets: Iterable[Bet], explore: set[date]) -> dict:
    bets = list(bets)
    return {"explore": stats([b for b in bets if b.day in explore]),
            "check": stats([b for b in bets if b.day not in explore]),
            "all": stats(bets)}


def payout(side: str, outcome: str) -> float:
    return 1.0 if side == outcome else 0.0


# Strategies -----------------------------------------------------------------------------

def same_end_pairs(insts: Sequence[Instrument], day_of: Callable[[int], date]) -> dict:
    """Every pair of markets settling together: the cheapest sure-profit combination at each
    shared moment. Reports how often one was there, and buys the first per pair."""
    by_end: dict[int, list[Instrument]] = defaultdict(list)
    for inst in insts:
        by_end[inst.end].append(inst)
    out: dict[str, dict] = defaultdict(lambda: {"moments": 0, "sure": 0, "sure_1c": 0,
                                                "best": [], "bets": []})
    for group in by_end.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a.venue == b.venue and a.h == b.h:
                    continue
                kind = " vs ".join(sorted([a.label, b.label]))
                record = out[kind]
                low, high = (a, b) if a.strike <= b.strike else (b, a)
                legs = [(low, "up", high, "down")]
                if a.strike == b.strike:
                    legs.append((high, "up", low, "down"))  # identical bets: either way round
                bought = False
                for moment in sorted(set(a.prices) & set(b.prices)):
                    best = None
                    for x, xs, y, ys in legs:
                        cx, cy = x.cost(xs, moment), y.cost(ys, moment)
                        if cx is not None and cy is not None:
                            total = cx + cy
                            if best is None or total < best[0]:
                                best = (total, x, xs, y, ys)
                    if best is None:
                        continue
                    record["moments"] += 1
                    total, x, xs, y, ys = best
                    if total < 1:
                        record["sure"] += 1
                        record["best"].append(1 - total)
                        if total < 0.99:
                            record["sure_1c"] += 1
                        if not bought:
                            bought = True
                            pay = payout(xs, x.outcome) + payout(ys, y.outcome)
                            record["bets"].append(Bet(day_of(moment), f"{x.key}|{y.key}", total,
                                                      pay))
    return out


def price_levels(insts: Sequence[Instrument], explore: set[date],
                 day_of: Callable[[int], date]) -> list[dict]:
    """Buying either side at every quoted moment, grouped by its price: what it returned."""
    groups: dict[tuple, list[Bet]] = defaultdict(list)
    for inst in insts:
        length = inst.end - inst.start
        for moment in inst.prices:
            left = inst.end - moment
            phase = "last 2 min" if left <= 120 else "earlier" if left > length / 2 else "middle"
            for side in ("up", "down"):
                price = inst.price(side, moment)
                if price is None or not 0 < price < 1:
                    continue
                for lo, hi in PRICE_BUCKETS:
                    if lo <= price < hi:
                        bet = Bet(day_of(moment), inst.key, price + inst.fee(price),
                                  payout(side, inst.outcome))
                        groups[(inst.label, lo, hi, "all")].append(bet)
                        groups[(inst.label, lo, hi, phase)].append(bet)
    rows = []
    for (label, lo, hi, phase), bets in sorted(groups.items()):
        s = stats(bets)
        price = sum(b.cost for b in bets) / len(bets)
        rows.append({"market": label, "lo": lo, "hi": hi, "phase": phase,
                     "won": sum(b.payout > 0 for b in bets) / len(bets), "avg_cost": price,
                     **{k: s[k] for k in ("n", "mean", "se2", "windows")},
                     "check": stats([b for b in bets if b.day not in explore])})
    return rows


def at_left(inst: Instrument, seconds: int) -> int | None:
    moment = inst.end - seconds
    return moment if moment in inst.prices else None


def rule_late(insts, lo: float, hi: float, seconds: int, day_of) -> list[Bet]:
    """Buy the side priced in [lo, hi) `seconds` before the end (once per window)."""
    bets = []
    for inst in insts:
        moment = at_left(inst, seconds)
        if moment is None:
            continue
        for side in ("up", "down"):
            price = inst.price(side, moment)
            if price is not None and lo <= price < hi:
                bets.append(Bet(day_of(moment), inst.key, price + inst.fee(price),
                                payout(side, inst.outcome)))
                break
    return bets


def rule_follow(followers: Sequence[Instrument], leaders: dict[int, Instrument],
                threshold: float, day_of, fair_value: str = "mid",
                max_left: int | None = None) -> list[Bet]:
    """Buy on the follower's venue when the leader's price says a side is worth more than its
    price plus fee by `threshold`; the first time, once per window. The leader's price is its
    midpoint, or (`fair_value="bid"`) what its buyers pay for that side, which is the
    cautious choice. `max_left` keeps to a window's last seconds."""
    bets = []
    for inst in followers:
        lead = leaders.get(inst.end)
        if lead is None or lead.strike != inst.strike:
            continue
        for moment in sorted(set(inst.prices) & set(lead.prices)):
            if max_left is not None and inst.end - moment > max_left:
                continue
            up_ask, down_ask = lead.prices[moment]
            if up_ask is None or down_ask is None:
                continue
            up_bid = 1 - down_ask
            if fair_value == "bid":
                fairs = (("up", up_bid), ("down", 1 - up_ask))
            else:
                fair_up = (up_ask + up_bid) / 2
                fairs = (("up", fair_up), ("down", 1 - fair_up))
            choice = None
            for side, fair in fairs:
                cost = inst.cost(side, moment)
                if cost is not None and fair - cost > threshold and \
                        (choice is None or fair - cost > choice[0]):
                    choice = (fair - cost, side, cost)
            if choice:
                _, side, cost = choice
                bets.append(Bet(day_of(moment), inst.key, cost, payout(side, inst.outcome)))
                break
    return bets


def rule_streak(insts, follow: bool, day_of, max_price: float = 0.6) -> list[Bet]:
    """At a window's first price, buy the side the previous window (same length) ended on
    (or the other side), if it costs at most `max_price`."""
    by_h: dict[str, dict[int, Instrument]] = defaultdict(dict)
    for inst in insts:
        by_h[inst.h][inst.start] = inst
    bets = []
    for windows in by_h.values():
        for start, inst in windows.items():
            previous = windows.get(start - (inst.end - inst.start))
            if previous is None or not inst.prices:
                continue
            moment = min(inst.prices)
            side = previous.outcome if follow else ("down" if previous.outcome == "up" else "up")
            price = inst.price(side, moment)
            if price is not None and 0 < price <= max_price:
                bets.append(Bet(day_of(moment), inst.key, price + inst.fee(price),
                                payout(side, inst.outcome)))
    return bets


def hour_bias(insts, explore: set[date], day_of) -> tuple[dict[int, str], list[Bet]]:
    """Hours (UTC) whose windows ended Up (or Down) unusually often on explore days, by more
    than two standard errors; then buying that side at those hours' first prices."""
    counts: dict[int, list[int]] = defaultdict(list)
    for inst in insts:
        if day_of(inst.start) in explore:
            counts[datetime.fromtimestamp(inst.start, UTC).hour].append(inst.outcome == "up")
    chosen = {}
    for hour, ups in counts.items():
        n, share = len(ups), sum(ups) / len(ups)
        if abs(share - 0.5) > 2 * math.sqrt(0.25 / n):
            chosen[hour] = "up" if share > 0.5 else "down"
    bets = []
    for inst in insts:
        side = chosen.get(datetime.fromtimestamp(inst.start, UTC).hour)
        if side is None or not inst.prices:
            continue
        moment = min(inst.prices)
        price = inst.price(side, moment)
        if price is not None and 0 < price < 1:
            bets.append(Bet(day_of(moment), inst.key, price + inst.fee(price),
                            payout(side, inst.outcome)))
    return chosen, bets


def streak_rates(insts) -> dict[str, dict]:
    """How often a window ended the same way as the one before it."""
    by_h: dict[str, dict[int, Instrument]] = defaultdict(dict)
    for inst in insts:
        by_h[inst.h][inst.start] = inst
    out = {}
    for h, windows in by_h.items():
        same = [inst.outcome == windows[start - (inst.end - inst.start)].outcome
                for start, inst in windows.items() if start - (inst.end - inst.start) in windows]
        if same:
            out[h] = {"n": len(same), "same": sum(same) / len(same)}
    return out


def brier_venues(pm: Sequence[Instrument], ks: dict[int, Instrument]) -> dict | None:
    """At moments both venues quoted the same 15-minute window: whose midpoint forecast
    better?"""
    pairs = []
    for inst in pm:
        k = ks.get(inst.end)
        if k is None or k.strike != inst.strike:
            continue
        for moment in set(inst.prices) & set(k.prices):
            (pu, pd), (ku, kd) = inst.prices[moment], k.prices[moment]
            if None in (pu, pd, ku, kd):
                continue
            up = 1.0 if inst.outcome == "up" else 0.0
            pairs.append((((pu + 1 - pd) / 2 - up) ** 2, ((ku + 1 - kd) / 2 - up) ** 2))
    if not pairs:
        return None
    return {"n": len(pairs), "polymarket": sum(p for p, _ in pairs) / len(pairs),
            "kalshi": sum(k for _, k in pairs) / len(pairs)}


# Who makes money on Kalshi -----------------------------------------------------------------

TRADE_BUCKETS = [(0.0, 0.05), (0.05, 0.20), (0.20, 0.40), (0.40, 0.60), (0.60, 0.80),
                 (0.80, 0.95), (0.95, 1.0)]


def update_trades(data: Path, days: int, today: date, client: kalshi.KalshiClient,
                  say=print) -> None:
    """Download and add up Kalshi's 15-minute trades for the last `days` complete days."""
    folder = history_dir(data) / "kalshi-trades"
    for back in range(days, 0, -1):
        day = date.fromordinal(today.toordinal() - back)
        path = folder / f"{day}.jsonl"
        if path.exists():
            continue
        start = day_start(day)
        markets = [m for m in client.markets(start + 1, start + 86400 + 900)
                   if start <= m.start < start + 86400 and m.outcome]
        rows = [{"ticker": m.ticker, "end": m.end, "outcome": m.outcome,
                 "trades": client.trades(m)} for m in sorted(markets, key=lambda m: m.start)]
        if rows:
            write_rows(path, rows)
            say(f"  {day}: trades of {len(rows)} Kalshi windows")


@dataclass
class TradeGroup:
    """Kalshi trades in one group (phase and price range): contracts and the makers' P&L in
    each window (for clustered errors), and the takers' fees."""

    windows: dict[str, list[float]] = field(default_factory=lambda: defaultdict(lambda: [0.0, 0.0]))
    fees: float = 0.0

    def add(self, ticker: str, contracts: float, maker_pnl: float, fee: float) -> None:
        cell = self.windows[ticker]
        cell[0] += contracts
        cell[1] += maker_pnl
        self.fees += fee


def maker_returns(data: Path) -> dict | None:
    """Settle every Kalshi trade we have: what makers and takers earned per contract, by the
    taker's price and by phase. Takers pay 0.07 x p x (1 - p); makers pay nothing here."""
    folder = history_dir(data) / "kalshi-trades"
    if not folder.exists():
        return None
    groups: dict[tuple, TradeGroup] = defaultdict(TradeGroup)
    days = []
    for path in sorted(folder.glob("*.jsonl")):
        days.append(path.stem)
        for row in (json.loads(line) for line in path.read_text().splitlines() if line):
            won_side = "yes" if row["outcome"] == "up" else "no"
            for side, phases in row["trades"].items():
                for phase, prices in phases.items():
                    for key, contracts in prices.items():
                        p = float(key)
                        bucket = next((b for b in TRADE_BUCKETS if b[0] <= p < b[1]),
                                      TRADE_BUCKETS[-1])
                        payout = 1.0 if side == won_side else 0.0
                        maker = (p - payout) * contracts  # the maker sold that side at p
                        fee = kalshi.taker_fee(p) * contracts
                        for g in ((phase, bucket), ("all", bucket), (phase, "all"),
                                  ("all", "all")):
                            groups[g].add(row["ticker"], contracts, maker, fee)
    rows = []
    for (phase, bucket), group in groups.items():
        contracts = sum(c for c, _ in group.windows.values())
        if not contracts:
            continue
        mean = sum(m for _, m in group.windows.values()) / contracts
        se = math.sqrt(sum((m - mean * c) ** 2 for c, m in group.windows.values())) / contracts
        rows.append({"phase": phase,
                     "bucket": "all" if bucket == "all" else [bucket[0], bucket[1]],
                     "contracts": contracts, "windows": len(group.windows), "maker": mean,
                     "se2": 2 * se, "taker": -mean - group.fees / contracts,
                     "fee": group.fees / contracts})
    order = {"all": 0, "early": 1, "late": 2}
    rows.sort(key=lambda r: (order[r["phase"]], -1 if r["bucket"] == "all" else r["bucket"][0]))
    return {"days": days, "rows": rows}


# Putting it together ----------------------------------------------------------------------

def load(data: Path, days: int | None = None):
    have = sorted(set(days_with(data, "windows")))
    if days:
        have = have[-days:]
    pm, ks = [], []
    for day in have:
        for row in load_windows(data, day) + load_kind(data, "hourly", day):
            inst = polymarket(row)
            if inst:
                pm.append(inst)
        for row in load_kind(data, "kalshi", day):
            inst = kalshi_market(row)
            if inst:
                ks.append(inst)
    return have, pm, ks


def fair_value_bets(data: Path, days: Sequence[date], threshold: float = 0.05,
                    horizons: Sequence[str] = ("5m", "15m")) -> list[Bet]:
    bets = []
    for day in days:
        prints = {**load_index(data, date.fromordinal(day.toordinal() - 1)),
                  **load_index(data, day)}
        windows = load_windows(data, day)
        if not prints or not windows:
            continue
        vol = MinuteVol(prints, min(prints), max(prints))
        points = [p for p in day_points(day, windows, prints, vol, [DEFAULT_MODEL], horizons)
                  if p.market is not None]
        for t in model_trades(points, DEFAULT_MODEL.name, threshold):
            bets.append(Bet(day, t.slug, t.price + t.fee, 1.0 if t.won else 0.0))
    return bets


def analyze(data: Path, days: int | None = None, say=print,
            horizon: str | None = None) -> dict | None:
    """The report, for one window length (or both, when `horizon` is None). Kalshi lists only
    15-minute windows, so everything about Kalshi is in the 15-minute report."""
    have, pm, ks = load(data, days)
    if not have:
        return None
    horizons = (horizon,) if horizon else ("5m", "15m")
    with_kalshi = horizon in (None, "15m")
    explore_days, check_days = split_days(have)
    explore = set(explore_days)

    def day_of(t: int) -> date:
        return datetime.fromtimestamp(t, UTC).date()

    short = [i for i in pm if i.h in horizons]
    ks_by_end = {k.end: k for k in ks}
    pm15_by_end = {i.end: i for i in pm if i.h == "15m"}
    say(f"  {len(have)} days, {len(pm):,} Polymarket windows, {len(ks):,} Kalshi windows")

    strikes = [(i.strike, ks_by_end[i.end].strike) for i in pm if i.h == "15m"
               and i.end in ks_by_end]
    same_strike = sum(a == b for a, b in strikes)

    pairs = same_end_pairs(pm + ks, day_of)
    pair_rows = []
    for kind, r in sorted(pairs.items()):
        legs = kind.split(" vs ")
        if not any(leg == f"PM {h}" for leg in legs for h in horizons) or \
                (not with_kalshi and any(leg.startswith("Kalshi") for leg in legs)):
            continue  # a pair without this report's window length
        best = sorted(r["best"])
        pair_rows.append({
            "pair": kind, "moments": r["moments"], "sure": r["sure"], "sure_1c": r["sure_1c"],
            "median_profit": best[len(best) // 2] if best else None,
            "max_profit": best[-1] if best else None,
            "first_per_pair": by_split(r["bets"], explore)})

    rules = []

    def rule(name: str, description: str, bets: list[Bet], chosen_on_explore: bool = False):
        rules.append({"name": name, "description": description,
                      "chosen_on_explore": chosen_on_explore, **by_split(bets, explore)})

    for lo, hi, seconds in ((0.80, 0.99, 60), (0.90, 0.99, 60), (0.80, 0.99, 120)):
        rule(f"Late favourite {int(lo * 100)}-{int(hi * 100)}c, {seconds}s left",
             f"Buy the side priced {int(lo * 100)}-{int(hi * 100)}c {seconds} seconds before "
             "the end, on Polymarket.", rule_late(short, lo, hi, seconds, day_of))
        if with_kalshi:
            rule(f"Late favourite {int(lo * 100)}-{int(hi * 100)}c, {seconds}s left (Kalshi)",
                 "The same on Kalshi.", rule_late(ks, lo, hi, seconds, day_of))
    rule("Longshot under 10c, 60s left", "Buy the side priced under 10c a minute before the "
         "end, on Polymarket.", rule_late(short, 0.01, 0.10, 60, day_of))
    for threshold in ((0.02, 0.05) if with_kalshi else ()):
        rule(f"Follow Kalshi, {int(threshold * 100)}c edge",
             "Buy on Polymarket's 15m window when Kalshi's midpoint says a side is worth more "
             f"than its price plus the fee by {int(threshold * 100)}c.",
             rule_follow([i for i in pm if i.h == "15m"], ks_by_end, threshold, day_of))
        rule(f"Follow Polymarket, {int(threshold * 100)}c edge",
             "The reverse: buy on Kalshi when Polymarket's midpoint says so.",
             rule_follow(ks, pm15_by_end, threshold, day_of))
    pm15 = [i for i in pm if i.h == "15m"]
    kalshi_rules = rule if with_kalshi else (lambda *args, **kwargs: None)
    kalshi_rules("Kalshi bid beats Polymarket by 0.5c",
         "Polymarket only: buy on Polymarket's 15m window when Kalshi's buyers pay more for the "
         "same side of the same bet than Polymarket's price plus fee, by 0.5c (the paper-kalshi "
         "account's rule). An ordinary bet, not an arbitrage.",
         rule_follow(pm15, ks_by_end, 0.005, day_of, fair_value="bid"))
    kalshi_rules("Kalshi bid beats Polymarket, last 3 min",
         "The same at any margin, in the last 3 minutes only.",
         rule_follow(pm15, ks_by_end, 0.0, day_of, fair_value="bid", max_left=180))
    rule("Streak: follow", "At a window's first price, buy the side the previous window ended "
         "on (if it costs 60c or less).", rule_streak(short, True, day_of))
    rule("Streak: fade", "The same, but the other side.", rule_streak(short, False, day_of))
    hours, bets = hour_bias(short, explore, day_of)
    rule("Time of day", "Hours (UTC) that ended one way unusually often on explore days "
         f"({', '.join(f'{h}:00 {s}' for h, s in sorted(hours.items())) or 'none'}), "
         "traded at their first price.", bets, chosen_on_explore=True)
    say("  fair value...")
    rule(f"Fair value ({DEFAULT_MODEL.name}, 5c edge)", "The model's taker trades, as in "
         "polybtc-calibrate.", fair_value_bets(data, have, horizons=horizons))

    return {
        "kind": "research", "horizon": horizon,
        "made": datetime.now(UTC).isoformat(timespec="seconds"),
        "days": {"count": len(have), "first": str(have[0]), "last": str(have[-1]),
                 "explore": [str(explore_days[0]), str(explore_days[-1])] if check_days else None,
                 "check": [str(check_days[0]), str(check_days[-1])] if check_days else None},
        "markets": {"polymarket": {h: sum(i.h == h for i in pm) for h in horizons},
                    "kalshi": len(ks) if with_kalshi else None},
        "strikes_match": {"same": same_strike, "of": len(strikes)} if with_kalshi else None,
        "theta": DEFAULT_THETA,
        "pairs": pair_rows,
        "rules": rules,
        "price_levels": price_levels(short + (ks if with_kalshi else []), explore, day_of),
        "streaks": streak_rates(short),
        "brier_15m": brier_venues(pm15, ks_by_end) if with_kalshi else None,
        "makers": maker_returns(data) if with_kalshi else None,
    }


def _line(s: dict | None) -> str:
    if not s:
        return f"{0:>6}  {'-':>5}  {'-':>8}  {'-':>16}  {'-':>9}"
    return (f"{s['n']:>6,}  {s['won']:>5.0%}  {s['cost'] * 100:>7.1f}c  "
            f"{s['mean'] * 100:>+6.2f}c ±{s['se2'] * 100:>5.2f}c  ${s['total']:>+8.2f}")


def render(s: dict) -> str:
    d = s["days"]
    out = ["Strategy research: Polymarket US and Kalshi BTC Up or Down", "",
           f"History: {d['count']} days, {d['first']} to {d['last']}"
           + (f" (explore to {d['explore'][1]}, check from {d['check'][0]})" if d["check"] else ""),
           "Markets: Polymarket " + ", ".join(f"{n:,} {h}" for h, n in
                                              s["markets"]["polymarket"].items())
           + (f"; Kalshi {s['markets']['kalshi']:,} 15m" if s["markets"].get("kalshi") is not None
              else " (Kalshi lists only 15-minute windows: see the 15-minute report)"),
           (f"Kalshi and Polymarket 15m starting prices identical in "
            f"{s['strikes_match']['same']:,} of {s['strikes_match']['of']:,} windows"
            if s.get("strikes_match") else ""),
           f"Fees: Polymarket theta {s['theta']} (its first tier), Kalshi 0.07, takers both", ""]
    if s.get("brier_15m"):
        b = s["brier_15m"]
        out += [f"Whose price forecast better, same 15m windows and moments ({b['n']:,}): "
                f"Polymarket {b['polymarket']:.4f}, Kalshi {b['kalshi']:.4f} (Brier, lower is "
                "better)", ""]
    out.append("Sure-profit pairs (markets settling together; buy Up on the lower starting price "
               "and Down on the higher)")
    out.append(f"  {'pair':<28}{'moments':>9}{'sure':>7}{'>1c':>6}{'median':>9}{'max':>8}"
               f"   first per pair: {'n':>6}  {'won':>5}  {'avg cost':>8}  {'per pair':>16}  "
               f"{'total':>9}")
    for p in s["pairs"]:
        med = f"{p['median_profit'] * 100:.1f}c" if p["median_profit"] is not None else "-"
        mx = f"{p['max_profit'] * 100:.1f}c" if p["max_profit"] is not None else "-"
        out.append(f"  {p['pair']:<28}{p['moments']:>9,}{p['sure']:>7,}{p['sure_1c']:>6,}"
                   f"{med:>9}{mx:>8}   {'':>16}" + _line(p["first_per_pair"]["all"]))
    out.append("")
    out.append("Rules (one contract; ± is two standard errors, by window)")
    header = f"{'n':>6}  {'won':>5}  {'avg cost':>8}  {'per trade':>16}  {'total':>9}"
    out.append(f"  {'':<46}explore: {header}")
    out.append(f"  {'':<46}check:   {header}")
    for r in s["rules"]:
        out.append(f"  {r['name']:<46}explore: " + _line(r["explore"]))
        out.append(f"  {'':<46}check:   " + _line(r["check"]))
    out.append("")
    out.append("Buying a side at each price level, all moments (net per contract after the fee)")
    out.append(f"  {'market':<12}{'price':>10}{'quotes':>9}{'won':>7}{'cost':>8}"
               f"{'net':>16}   check days")
    for row in s["price_levels"]:
        if row["phase"] != "all":
            continue
        chk = row["check"]
        out.append(f"  {row['market']:<12}{f'{row['lo'] * 100:.0f}-{row['hi'] * 100:.0f}c':>10}"
                   f"{row['n']:>9,}{row['won']:>7.1%}{row['avg_cost'] * 100:>7.1f}c"
                   f"{row['mean'] * 100:>+8.2f}c ±{row['se2'] * 100:>4.2f}c   "
                   + (f"{chk['mean'] * 100:+.2f}c ±{chk['se2'] * 100:.2f}c" if chk else "-"))
    out.append("")
    streaks = ", ".join(f"{h}: {v['same']:.1%} of {v['n']:,}" for h, v in s["streaks"].items())
    out.append(f"Windows ending the same way as the one before: {streaks}")
    m = s.get("makers")
    if m and m["rows"]:
        out.append("")
        out.append(f"Kalshi trades settled ({len(m['days'])} days): what makers and takers earned "
                   "per contract, by the taker's price")
        out.append(f"  {'phase':<8}{'taker paid':>12}{'contracts':>13}{'windows':>9}"
                   f"{'maker':>18}{'taker, after fee':>18}")
        for row in m["rows"]:
            b = "all" if row["bucket"] == "all" else \
                f"{row['bucket'][0] * 100:.0f}-{row['bucket'][1] * 100:.0f}c"
            out.append(f"  {row['phase']:<8}{b:>12}{row['contracts']:>13,.0f}{row['windows']:>9,}"
                       f"{row['maker'] * 100:>+10.2f}c ±{row['se2'] * 100:>4.2f}c"
                       f"{row['taker'] * 100:>+15.2f}c")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--days", type=int, help="only the most recent N days")
    parser.add_argument("--trades", type=int, default=0,
                        help="first download the last N days of Kalshi's trades")
    add_length_arg(parser)
    args = parser.parse_args(argv)
    if args.trades:
        from polybtc.api import Pacer

        client = kalshi.KalshiClient(pacer=Pacer(2.5))
        try:
            update_trades(args.data, args.trades, datetime.now(UTC).date(), client,
                          say=lambda line: print(line, flush=True))
        finally:
            client.close()
    for h in lengths(args.length):
        print(f"\n{LENGTH_NAMES[h]} windows", flush=True)
        summary = analyze(args.data, args.days, say=lambda line: print(line, flush=True),
                          horizon=h)
        if summary is None:
            print("No history yet. Run: uv run polybtc-history")
            return
        text = render(summary)
        print()
        print(text)
        saved = save_report(args.data, "research", json.loads(json.dumps(summary)), text)
        print(f"\nSaved to {saved}")


if __name__ == "__main__":
    main()
