"""polybtc-scalp: is there an edge in scalping BTC's windows, in and out before they settle?

A scalp buys a contract and sells it again minutes or seconds later, for a move in its price.
On Polymarket US that costs the spread (buying at the ask, selling at the bid) plus the taker
fee twice, theta x p x (1 - p) on each leg (2.4c a contract at 50c with theta 0.095), unless a
leg rests as a maker (no fee) and waits to be filled. So a scalp needs a move in its favour
bigger than about 2-6c, and something that says when one is coming. Four ways of looking:

1. Costs: the spread and the round trip (spread plus both fees) at each price, from the
   recorder's live quotes (each second) and from a month of minute prices.
2. Minute scalps, on the downloaded history (30 days, about 10,000 windows): each window's
   whole minutes give what buying and selling each side cost (`calibrate.day_points`'s
   reading of the minute prices). Enter on a signal at the ask, leave 1-5 minutes later at the
   bid (paying the fee again), or rest a sell order at a profit target (no fee) with a time stop.
   Signals: none (the pure cost), the market's own last-minute move (followed or faded), the
   fair-value model against the price, BTC moving while the market didn't, Kalshi's price for
   the same bet against Polymarket's, and the favourite's drift as time runs out. Every rule
   trades at most once a window, and is chosen on explore days, confirmed on check days.
3. Second scalps, on the recorder's days (exact best bid and ask each second): enter one second
   after a signal (the order's trip), hold 5-60 s. Signals: the market's last two seconds,
   BTC's live price on the exchanges, Kalshi's midpoint, the order book's lean (the stream's
   sizes at the best prices), and bursts of buying or selling on the stream.
4. Sweeps, on the trade tape (30 days): a taker order that eats through several prices (its
   side is certain from its prints). Does the price come back afterwards, by more than a round
   trip costs? If it does, fading sweeps would pay.

    uv run polybtc-scalp     prints the report, saves data/reports/scalp-DATE.txt and
                             scalp-latest.json (the app's Research page)
"""

from __future__ import annotations

import argparse
import bisect
import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from polybtc.calibrate import MinuteVol, split_days
from polybtc.fairvalue import DEFAULT_MODEL
from polybtc.fees import charged_fee
from polybtc.history import days_with, load_index, load_kind, load_windows, read_rows
from polybtc.split import add_length_arg, lengths, run_reports

STUDY = ("5m", "15m")
CONTRACTS = 10  # per order, for the fee's rounding
ENOUGH = 100  # trades before a result is more than a first look
PRICE_BAND = (0.05, 0.95)  # only scalp contracts priced in here
BUCKETS = [(0.0, 0.1), (0.1, 0.3), (0.3, 0.7), (0.7, 0.9), (0.9, 1.0)]


def fee(price: float, theta: float = 0.095, size: int = CONTRACTS) -> float:
    """The taker fee a contract, as charged on an order of `size` contracts (rounded to the
    cent per order, so a 1-contract order at 95c or more, or 5c or less, pays nothing)."""
    return charged_fee(price, size, theta) / size


TAIL_BAND = (0.95, 0.98)  # the "tail" scalp buys a favourite priced in here, 1 contract an order


@dataclass(frozen=True)
class Rule:
    signal: str
    level: float  # the signal's threshold, in its own units
    hold: int  # minutes (minute scalps) or seconds (second scalps)
    target: float | None  # None: leave at the bid; else rest a sell this far above the entry
    unit: str = "min"  # what `hold` counts: "min" or "s"
    size: int = CONTRACTS  # contracts an order (the fee is rounded per order)
    stop: float | None = None  # sell (as a taker) once the bid is this far below the entry

    @property
    def name(self) -> str:
        exit_ = "sell at the bid" if self.target is None else \
            f"target +{self.target * 100:.0f}c"
        size = "" if self.size == CONTRACTS else f", {self.size}-contract orders"
        if self.stop is not None:
            exit_ = (f"stop -{self.stop * 100:.0f}c, target +{(self.target or 0) * 100:.0f}c "
                     f"(R:R 1:{(self.target or 0) / self.stop:g})")
        return f"{self.signal} {self.level:g}, hold {self.hold} {self.unit}, {exit_}{size}"

    @property
    def band(self) -> tuple[float, float]:
        return TAIL_BAND if self.signal == "tail" else PRICE_BAND


def result(trades: list[tuple[str, float]]) -> dict | None:
    """(window, P&L a contract) trades: count, mean with two standard errors clustered by
    window, share won, total."""
    if not trades:
        return None
    n = len(trades)
    mean = sum(p for _, p in trades) / n
    clusters: dict[str, float] = defaultdict(float)
    for key, p in trades:
        clusters[key] += p - mean
    k = len(clusters)
    se = math.sqrt(sum(v * v for v in clusters.values()) * k / max(1, k - 1)) / n
    return {"n": n, "windows": k, "mean": mean, "se2": 2 * se if n > 1 else None,
            "won": sum(p > 0 for _, p in trades) / n, "total": sum(p for _, p in trades)}


def _lower(s: dict | None) -> float:
    return -9.0 if not s or s["n"] < ENOUGH else s["mean"] - (s["se2"] or 0)


def judge(rules: Sequence[Rule], explore: dict[Rule, list], check: dict[Rule, list]) -> dict:
    """Every rule on both halves; the surest on explore days (its mean less two errors) and how
    it did on check days; how many rules were surely positive on each half."""
    rows = []
    for rule in rules:
        e, c = result(explore.get(rule, [])), result(check.get(rule, []))
        rows.append({"name": rule.name, "signal": rule.signal, "level": rule.level,
                     "hold": rule.hold, "target": rule.target, "stop": rule.stop,
                     "explore": e, "check": c})
    best = max(rows, key=lambda r: _lower(r["explore"]), default=None)
    sure_e = sum(_lower(r["explore"]) > 0 for r in rows)
    sure_c = sum(_lower(r["check"]) > 0 for r in rows)
    both = sum(_lower(r["explore"]) > 0 and _lower(r["check"]) > 0 for r in rows)
    return {"rules": rows, "best": best["name"] if best and _lower(best["explore"]) > -9 else None,
            "sure_explore": sure_e, "sure_check": sure_c, "sure_both": both}


# 2. Minute scalps


MINUTE_SIGNALS = {
    "always": "buy Up at every chance (the pure cost of a round trip)",
    "follow": "the market moved this many dollars of probability in the last minute: buy that way",
    "fade": "the market moved this much in the last minute: buy the other way",
    "fair": "the fair-value model's chance is this far from the market's midpoint: buy that way",
    "btc_lag": "BTC moved this many standard deviations in the last minute but the market "
               "didn't: buy BTC's way",
    "kalshi": "Kalshi's midpoint for the same bet is this far from Polymarket's: buy Kalshi's "
              "way (15m only)",
    "drift": "the favourite's midpoint is at least this, with 3+ minutes left: buy it",
    "tail": "the favourite is offered at 95-98c: buy it in 1-contract orders (no fee at these "
            "prices) and sell before the end",
}
MINUTE_RULES = (
    [("always", 0.0)] + [("follow", x) for x in (0.03, 0.05, 0.10)] +
    [("fade", x) for x in (0.03, 0.05, 0.10)] + [("fair", x) for x in (0.03, 0.05, 0.10)] +
    [("btc_lag", x) for x in (1.5, 2.5)] + [("kalshi", x) for x in (0.02, 0.04, 0.08)] +
    [("drift", x) for x in (0.65, 0.8)] + [("tail", 0.0)])
HOLDS = (1, 2, 3, 5)  # minutes
TARGETS = (None, 0.02, 0.05)
STOPS = (0.01, 0.02, 0.03, 0.05)  # dollars below the entry
REWARDS = (1, 2, 3)  # target = this many times the stop (risk:reward 1:1, 1:2, 1:3)
STOP_HOLDS = (3, 5)  # minutes: the time stop, for rules with a stop and a target


@dataclass
class Moment:
    key: str
    day: date
    horizon: str
    t: int
    end: int
    up_bid: float
    up_ask: float
    model: float | None
    btc_z: float | None
    kalshi: float | None  # Kalshi's midpoint for the same bet (15m)
    fee: float
    up: int = 0  # 1 if the window settled Up

    @property
    def mid(self) -> float:
        return (self.up_bid + self.up_ask) / 2


def _kalshi_mids(data: Path, day: date) -> dict[int, tuple[float, dict[int, float]]]:
    """Kalshi's 15m markets by end: (strike, {minute end: midpoint})."""
    out = {}
    for d in (day - timedelta(days=1), day, day + timedelta(days=1)):
        for row in load_kind(data, "kalshi", d):
            mids = {c[0]: (c[1] + c[2]) / 2 for c in row.get("candles") or []
                    if c[1] is not None and c[2] is not None}
            out[row["end"]] = (row.get("strike"), mids)
    return out


def day_moments(data: Path, day: date, prints: dict[int, float], vol: MinuteVol,
                horizons: Sequence[str] = STUDY) -> list[Moment]:
    """Each settled 5m and 15m window's whole minutes on the day, with the bid and ask, the
    fair-value model, BTC's last-minute move and Kalshi's midpoint."""
    model = DEFAULT_MODEL
    kalshi = _kalshi_mids(data, day)
    out = []
    for w in load_windows(data, day):
        if w.get("h") not in horizons or not w.get("outcome") or w.get("to_beat") is None:
            continue
        prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
        k = kalshi.get(w["end"]) if w["h"] == "15m" else None
        same_bet = k is not None and k[0] is not None and abs(k[0] - w["to_beat"]) < 0.005
        for t in range(w["start"] + 60, w["end"], 60):
            up_price, down_price = prices.get(t - 60, (None, None))  # taken near moment t
            if up_price is None or down_price is None:
                continue
            up_ask, up_bid = up_price, round(1 - down_price, 6)
            if not 0 < up_bid <= up_ask < 1:
                continue
            now = t - 1
            p_model = btc_z = None
            sigmas = {lb: vol.sigma(now, lb) for lb in model.lookbacks}
            sigma = model.combine(sigmas.get)
            if sigma and prints.get(now) is not None:
                p_model = model.prob_up(w["end"], now, prints[now], w["to_beat"], sigma, prints)
                before = prints.get(now - 60)
                if before is not None:
                    btc_z = (prints[now] - before) / (sigma * math.sqrt(60))
            out.append(Moment(f"{w['h']}-{w['start']}", day, w["h"], t, w["end"], up_bid, up_ask,
                              p_model, btc_z, k[1].get(t) if same_bet else None,
                              w.get("fee", 0.095), int(w["outcome"] == "up")))
    return out


def minute_side(signal: str, level: float, m: Moment, prev: Moment | None) -> str | None:
    """Which side the signal says to buy at this moment, if any."""
    if signal == "always":
        return "up"
    if signal in ("follow", "fade"):
        if prev is None:
            return None
        move = m.mid - prev.mid
        if abs(move) < level:
            return None
        way = "up" if move > 0 else "down"
        return way if signal == "follow" else ("down" if way == "up" else "up")
    if signal == "fair":
        if m.model is None or abs(m.model - m.mid) < level:
            return None
        return "up" if m.model > m.mid else "down"
    if signal == "btc_lag":
        if m.btc_z is None or prev is None or abs(m.btc_z) < level:
            return None
        if m.btc_z > 0 and m.mid <= prev.mid:
            return "up"
        if m.btc_z < 0 and m.mid >= prev.mid:
            return "down"
        return None
    if signal == "kalshi":
        if m.kalshi is None or abs(m.kalshi - m.mid) < level:
            return None
        return "up" if m.kalshi > m.mid else "down"
    if signal == "drift":
        if m.end - m.t < 180:
            return None
        if m.mid >= level:
            return "up"
        if m.mid <= 1 - level:
            return "down"
    if signal == "tail":
        return _tail_side(m.up_bid, m.up_ask)
    return None


def _tail_side(up_bid: float, up_ask: float) -> str | None:
    if up_bid >= 0.5 and TAIL_BAND[0] - 1e-9 <= up_ask <= TAIL_BAND[1] + 1e-9:
        return "up"
    if up_ask <= 0.5 and TAIL_BAND[0] - 1e-9 <= 1 - up_bid <= TAIL_BAND[1] + 1e-9:
        return "down"
    return None


def _buy(side: str, m: Moment) -> float:
    return m.up_ask if side == "up" else round(1 - m.up_bid, 6)


def _sell(side: str, m: Moment) -> float:
    return m.up_bid if side == "up" else round(1 - m.up_ask, 6)


def scalp_pnl(side: str, entry: Moment, path: Sequence[Moment], target: float | None,
              size: int = CONTRACTS, stop: float | None = None) -> float:
    """One scalp's P&L a contract: bought at entry's ask (with the fee), then along the path:
    sold at the target once the bid reaches it (a resting sell: no fee), or at the bid once it
    falls `stop` below the entry (a stop: a taker, so with the fee, and at whatever the bid is
    by then), else at the last moment's bid (with the fee)."""
    price = _buy(side, entry)
    return _exit(price, price + fee(price, entry.fee, size), [_sell(side, m) for m in path],
                 target, stop, entry.fee, size)


def _exit(price: float, cost: float, bids: Sequence[float], target: float | None,
          stop: float | None, theta: float, size: int) -> float:
    goal = None if target is None else round(price + target, 6)
    floor = None if stop is None else round(price - stop, 6)
    for bid in bids:
        if goal is not None and bid >= goal - 1e-9:
            return goal - cost
        if floor is not None and bid <= floor + 1e-9:
            return bid - fee(bid, theta, size) - cost
    out = bids[-1]
    return out - fee(out, theta, size) - cost


def minute_scalps(moments: Sequence[Moment]) -> dict[Rule, list[tuple[str, float]]]:
    """Each rule's trades: at most one a window, at its first signal with an exit before the
    window's last minute."""
    rules = [Rule(s, lv, hold, tgt, "min", 1 if s == "tail" else CONTRACTS)
             for s, lv in MINUTE_RULES for hold in HOLDS for tgt in TARGETS]
    rules += [Rule(s, lv, hold, round(rr * stop, 4), "min", 1 if s == "tail" else CONTRACTS,
                   stop) for s, lv in MINUTE_RULES for hold in STOP_HOLDS for stop in STOPS
              for rr in REWARDS]
    trades: dict[Rule, list] = defaultdict(list)
    by_window: dict[str, list[Moment]] = defaultdict(list)
    for m in moments:
        by_window[m.key].append(m)
    for key, ms in by_window.items():
        ms.sort(key=lambda m: m.t)
        at = {m.t: i for i, m in enumerate(ms)}
        done: set[Rule] = set()
        for i, m in enumerate(ms):
            prev = ms[i - 1] if i and ms[i - 1].t == m.t - 60 else None
            sides = {(s, lv): minute_side(s, lv, m, prev) for s, lv in MINUTE_RULES}
            for rule in rules:
                if rule in done:
                    continue
                side = sides[(rule.signal, rule.level)]
                if side is None or not rule.band[0] - 1e-9 <= _buy(side, m) <= rule.band[1] + 1e-9:
                    continue
                last = m.t + 60 * rule.hold
                if last > m.end - 60 or last not in at:
                    continue
                path = [x for x in ms[i + 1:at[last] + 1]]
                if len(path) != rule.hold:
                    continue  # a minute's price is missing
                done.add(rule)
                trades[rule].append((key, scalp_pnl(side, m, path, rule.target, rule.size,
                                                    rule.stop)))
    return trades


# 3. Second scalps (recorded days)


SECOND_SIGNALS = {
    "always": "buy Up at every chance",
    "follow": "the midpoint moved at least this much in the last 2 s: buy that way",
    "fade": "the midpoint moved at least this much in the last 2 s: buy the other way",
    "spot": "BTC's live price moved this many standard deviations in the last 2 s: buy its way",
    "kalshi": "Kalshi's midpoint moved at least this much in the last 2 s: buy its way (15m)",
    "lean": "the book leans this much to one side (bid size against ask size): buy that way",
    "flow": "takers bought (or sold) at least this many more contracts in the last 5 s: buy "
            "that way",
    "fair": "the live model's chance is this far from the midpoint: buy that way",
    "tail": "the favourite is offered at 95-98c: buy it in 1-contract orders (no fee) and sell "
            "before the end",
}
SECOND_RULES = ([("always", 0.0)] + [("follow", x) for x in (0.01, 0.02)] +
                [("fade", x) for x in (0.01, 0.02)] + [("spot", x) for x in (1.5, 3.0)] +
                [("kalshi", x) for x in (0.01, 0.02)] + [("lean", x) for x in (0.5, 0.8)] +
                [("flow", x) for x in (200, 1000)] + [("fair", x) for x in (0.03, 0.05)] +
                [("tail", 0.0)])
SECOND_HOLDS = (5, 15, 30, 60)
SECOND_TARGETS = (None, 0.01, 0.02)
SECOND_STOPS = (0.01, 0.02, 0.03)
SECOND_STOP_HOLDS = (30, 60)
LATENCY = 1  # seconds from a signal to the order's arrival


def _series(rows: list[tuple[float, object]], start: int, end: int) -> list:
    """Each second's latest value in [start, end], from (time, value) rows in time order."""
    out, i, value = [], 0, None
    for second in range(start, end + 1):
        while i < len(rows) and rows[i][0] <= second + 0.999:
            value = rows[i][1]
            i += 1
        out.append(value)
    return out


def second_scalps(data: Path, say: Callable[[str], None],
                  horizons: Sequence[str] = STUDY) -> tuple[dict, dict, int]:
    """Each rule's trades on the recorder's days, split into explore (the first two thirds of
    windows) and check. Several trades a window, one at a time."""
    rules = [Rule(s, lv, hold, tgt, "s", 1 if s == "tail" else CONTRACTS)
             for s, lv in SECOND_RULES for hold in SECOND_HOLDS for tgt in SECOND_TARGETS]
    rules += [Rule(s, lv, hold, round(rr * stop, 4), "s", 1 if s == "tail" else CONTRACTS, stop)
              for s, lv in SECOND_RULES for hold in SECOND_STOP_HOLDS for stop in SECOND_STOPS
              for rr in REWARDS]
    windows = []
    for folder in sorted(data.glob("????-??-??")):
        if not (folder / "quotes.jsonl").exists():
            continue
        day = date.fromisoformat(folder.name)
        outcomes = {}
        for d in (day, day + timedelta(days=1)):
            for name in ("windows.jsonl",):
                path = data / str(d) / name
                if path.exists():
                    outcomes.update({w["slug"]: w for w in read_rows(path)})
        quotes: dict[str, list] = defaultdict(list)
        for r in read_rows(folder / "quotes.jsonl"):
            if r.get("bid") is not None and r.get("ask") is not None:
                quotes[r["slug"]].append((r["t"], (r["bid"], r["ask"])))
        spot = [(r["t"], r["est"]) for r in _rows(folder / "spot.jsonl") if r.get("est")]
        kalshi = [(r["t"], ((r["bid"] + r["ask"]) / 2, r.get("end"))) for r in
                  _rows(folder / "kalshi.jsonl") if r.get("bid") is not None and
                  r.get("ask") is not None and r.get("pm_to_beat") is not None and
                  abs(r["pm_to_beat"] - (r.get("strike") or 0)) < 0.005]
        books: dict[str, list] = defaultdict(list)
        for r in _rows(folder / "books.jsonl"):
            if r["bids"] and r["asks"]:
                b, a = r["bids"][0][1], r["asks"][0][1]
                books[r["slug"]].append((r["t"], (b - a) / (b + a) if b + a else 0.0))
        fair: dict[str, list] = defaultdict(list)
        for r in _rows(folder / "fair.jsonl"):
            for h in horizons:
                w = r.get(h)
                if w and w.get("live") is not None:
                    fair[w["slug"]].append((r["t"], w["live"]))
        trades: dict[str, list] = defaultdict(list)
        for r in _rows(folder / "trades.jsonl"):
            sign = {"ORDER_SIDE_BUY": 1, "ORDER_SIDE_SELL": -1}.get(r.get("taker_side"), 0)
            trades[r["slug"]].append((r["t"], sign * r["qty"]))
        prints = {**{r["t"]: r["px"] for r in _rows(data / str(day - timedelta(days=1)) /
                                                     "index.jsonl")},
                  **{r["t"]: r["px"] for r in _rows(folder / "index.jsonl")}}
        vol = MinuteVol(prints, min(prints), max(prints)) if prints else None
        for slug, rows in quotes.items():
            w = outcomes.get(slug)
            if not w or w.get("h") not in horizons or not w.get("outcome"):
                continue
            start, end = w["start"], w["end"]
            q = _series(rows, start, end)
            if sum(v is not None for v in q) < (end - start) * 0.8:
                continue  # not watched through
            sigma = vol.sigma(start, 3600) if vol else None
            windows.append({
                "key": slug, "start": start, "end": end, "h": w["h"],
                "fee": w.get("fee", 0.095), "quotes": q,
                "spot": _series(spot, start, end), "sigma": sigma,
                "kalshi": _series([(t, m) for t, (m, e) in kalshi if e == end], start, end)
                if w["h"] == "15m" else None,
                "lean": _series(books.get(slug, []), start, end) if books.get(slug) else None,
                "fair": _series(fair.get(slug, []), start, end) if fair.get(slug) else None,
                "flow": trades.get(slug, [])})
        say(f"  recorded {day}: {sum(1 for x in windows if x['key'] in quotes):,} windows")
    windows.sort(key=lambda x: x["start"])
    cut = math.ceil(len(windows) * 2 / 3)
    explore: dict[Rule, list] = defaultdict(list)
    check: dict[Rule, list] = defaultdict(list)
    for i, win in enumerate(windows):
        found = _window_seconds(win, rules)
        target = explore if i < cut else check
        for rule, got in found.items():
            target[rule] += got
    return explore, check, len(windows)


def _window_seconds(win: dict, rules: list[Rule]) -> dict[Rule, list]:
    q, start, end = win["quotes"], win["start"], win["end"]
    gap_at = [len(q)] * (len(q) + 1)  # the first missing quote at or after each second
    for k in range(len(q) - 1, -1, -1):
        gap_at[k] = k if q[k] is None else gap_at[k + 1]
    flows = win["flow"]
    flow_times = [t for t, _ in flows]
    out: dict[Rule, list] = defaultdict(list)
    free_from = {rule: 0 for rule in rules}  # the next second a rule may enter
    for i in range(2, len(q) - LATENCY - 1):
        second = start + i
        left = end - second
        if q[i] is None or q[i - 2] is None:
            continue
        mid = (q[i][0] + q[i][1]) / 2
        move = mid - (q[i - 2][0] + q[i - 2][1]) / 2
        sides: dict[tuple[str, float], str | None] = {}
        for signal, level in SECOND_RULES:
            side = None
            if signal == "always":
                side = "up"
            elif signal in ("follow", "fade") and abs(move) >= level - 1e-9:
                way = "up" if move > 0 else "down"
                side = way if signal == "follow" else ("down" if way == "up" else "up")
            elif signal == "spot" and win["sigma"]:
                a, b = win["spot"][i], win["spot"][i - 2]
                if a is not None and b is not None:
                    z = (a - b) / (win["sigma"] * math.sqrt(2))
                    side = ("up" if z > 0 else "down") if abs(z) >= level else None
            elif signal == "kalshi" and win["kalshi"]:
                a, b = win["kalshi"][i], win["kalshi"][i - 2]
                if a is not None and b is not None and abs(a - b) >= level - 1e-9:
                    side = "up" if a > b else "down"
            elif signal == "lean" and win["lean"] and win["lean"][i] is not None:
                lean = win["lean"][i]
                side = ("up" if lean > 0 else "down") if abs(lean) >= level else None
            elif signal == "flow" and flows:
                lo = bisect.bisect_left(flow_times, second - 4)
                hi = bisect.bisect_right(flow_times, second + 0.999)
                net = sum(v for _, v in flows[lo:hi])
                side = ("up" if net > 0 else "down") if abs(net) >= level else None
            elif signal == "fair" and win["fair"] and win["fair"][i] is not None:
                gap = win["fair"][i] - mid
                side = ("up" if gap > 0 else "down") if abs(gap) >= level - 1e-9 else None
            elif signal == "tail":
                side = _tail_side(q[i][0], q[i][1])
            sides[(signal, level)] = side
        for rule in rules:
            if second < free_from[rule] or left < rule.hold + 5:
                continue
            side = sides[(rule.signal, rule.level)]
            if side is None:
                continue
            j = i + LATENCY  # the order arrives a second later
            last = j + rule.hold
            if last >= len(q) or gap_at[j] <= last:
                continue
            entry = q[j]
            price = entry[1] if side == "up" else round(1 - entry[0], 6)
            if not rule.band[0] - 1e-9 <= price <= rule.band[1] + 1e-9:
                continue
            pnl = _second_pnl(side, price, q[j + 1:last + 1], rule.target, win["fee"],
                              rule.size, rule.stop)
            out[rule].append((win["key"], pnl))
            free_from[rule] = start + last + 1
    return out


def _second_pnl(side: str, price: float, path: Sequence[tuple[float, float]],
                target: float | None, theta: float, size: int = CONTRACTS,
                stop: float | None = None) -> float:
    bids = [x[0] if side == "up" else round(1 - x[1], 6) for x in path]
    return _exit(price, price + fee(price, theta, size), bids, target, stop, theta, size)


def _rows(path: Path) -> list[dict]:
    return read_rows(path) if path.exists() else []


# 1. Costs


def costs(data: Path, moments: Sequence[Moment], horizons: Sequence[str] = STUDY) -> dict:
    """The spread and a taker round trip (spread plus both fees), by price: from the recorder's
    quotes (each second the recorder read them) and from the month's minute prices."""
    def table(pairs: Iterable[tuple[float, float]]) -> list[dict]:
        groups: dict[int, list[float]] = defaultdict(list)
        for mid, spread in pairs:
            for i, (lo, hi) in enumerate(BUCKETS):
                if lo <= mid < hi:
                    groups[i].append(spread)
        out = []
        for i, (lo, hi) in enumerate(BUCKETS):
            spreads = sorted(groups.get(i, []))
            if not spreads:
                continue
            mid = (lo + hi) / 2
            median = spreads[len(spreads) // 2]
            out.append({"lo": lo, "hi": hi, "n": len(spreads), "median_spread": median,
                        "mean_spread": sum(spreads) / len(spreads),
                        "round_trip": median + 2 * fee(round(mid, 2))})
        return out

    recorded = []
    for folder in sorted(data.glob("????-??-??")):
        for r in _rows(folder / "quotes.jsonl"):
            if r.get("bid") is not None and r.get("ask") is not None and \
                    r.get("h") in horizons:
                recorded.append(((r["bid"] + r["ask"]) / 2, r["ask"] - r["bid"]))
    rounding = [{"price": p, "per_contract": {str(n): fee(p, 0.095, n) for n in ORDER_SIZES},
                 "exact": 0.095 * p * (1 - p)} for p in ROUNDING_PRICES]
    return {"recorded": table(recorded),
            "minutes": table((m.mid, m.up_ask - m.up_bid) for m in moments),
            "rounding": rounding}


ORDER_SIZES = (1, 2, 5, 10, 100)
ROUNDING_PRICES = (0.01, 0.05, 0.10, 0.30, 0.50, 0.70, 0.90, 0.95, 0.99)


# 4. Sweeps (trade tape)


SWEEP_SIZES = (100, 500, 2000)
SWEEP_AFTER = (5, 30, 60)


def _sweep_window(key: str, prints: list[tuple], found: dict) -> None:
    """One window's prints (time, price, qty, end) in order: each sweep's later prices."""
    times = [p[0] for p in prints]
    i = 0
    while i < len(prints):
        j = i
        while j + 1 < len(prints) and prints[j + 1][0] == prints[i][0]:
            j += 1  # prints of one taker order share a time
        first, last = prints[i][1], prints[j][1]
        size = sum(p[2] for p in prints[i:j + 1])
        if abs(last - first) >= 0.02 - 1e-9 and 0.1 <= last <= 0.9 and \
                prints[i][3] - prints[i][0] >= 90:
            way = 1 if last > first else -1
            for after in SWEEP_AFTER:
                k = bisect.bisect_left(times, prints[i][0] + after)
                if k < len(prints):
                    moved = way * (prints[k][1] - last)
                    for lo in SWEEP_SIZES:
                        if size >= lo:
                            found[(lo, after)].append((key, moved))
        i = j + 1


LATE_STOPS = (None, 0.97, 0.95, 0.90, 0.80, 0.50)  # sell the late favourite if it trades this low


def _late_stop_window(prints: list[tuple], outcome: str, theta: float) -> dict | None:
    """The late favourite in one window (bought at the first trade at 99c in its last 30 s),
    held to settlement or sold once it trades at or below each stop. The sale reaches the
    market a second later (`LATENCY`): it sells, as a taker, a cent under the first trade by
    then (the bid). If nothing trades in time, it's held to settlement. Returns stop -> (P&L,
    whether it was stopped, and whether the favourite won)."""
    for i, (t, price, _, end) in enumerate(prints):
        left = end - t
        if not 2 <= left <= 30 or round(max(price, 1 - price), 2) != 0.99:
            continue
        side = "up" if price >= 0.5 else "down"
        cost = 0.99 + fee(0.99, theta)
        won = outcome == side
        later = [(tt, p if side == "up" else 1 - p) for tt, p, _, _ in prints[i + 1:] if tt > t]
        out = {}
        for stop in LATE_STOPS:
            trigger = None if stop is None else next(
                (tt for tt, x in later if x <= stop + 1e-9), None)
            fill = None if trigger is None else next(
                (x for tt, x in later if tt >= trigger + LATENCY), None)
            if fill is None:
                out[stop] = ((1.0 if won else 0.0) - cost, False, won)
            else:
                bid = max(0.01, round(fill - 0.01, 2))
                out[stop] = (bid - fee(bid, theta) - cost, True, won)
        return out
    return None


def tape_studies(data: Path, say: Callable[[str], None],
                 horizons: Sequence[str] = STUDY) -> tuple[dict, dict]:
    """One pass over the trade tape: sweeps (`_sweep_window`) and the late favourite with stops
    (`_late_stop_window`)."""
    from polybtc import tape

    found: dict[tuple[int, int], list] = defaultdict(list)  # (size, after) -> (window, move)
    stops: dict = defaultdict(list)  # (stop, half) -> (window, pnl, stopped, won)
    days = tape.tape_days(data)
    explore = set(split_days(days)[0]) if days else set()
    count = 0

    def finish(day, key, prints):
        _sweep_window(key, prints, found)
        w = outcomes.get(key)
        if w:
            got = _late_stop_window(prints, w["outcome"], w.get("fee") or 0.095)
            for stop, (pnl, stopped, won) in (got or {}).items():
                half = "explore" if day in explore else "check"
                stops[(stop, half)].append((key, pnl, stopped, won))

    for day in days:
        outcomes = tape.outcomes_for(data, [day])
        open_windows: dict[str, list] = {}
        for pr in tape.read_tape(tape.tape_dir(data) / f"{day}.csv.gz"):
            if pr.horizon not in horizons:
                continue
            for key in [k for k, v in open_windows.items() if v[0][3] < pr.t]:
                finish(day, key, open_windows.pop(key))
            open_windows.setdefault(pr.key, []).append((pr.t, pr.price, pr.qty, pr.end))
            count += 1
        for key in list(open_windows):
            finish(day, key, open_windows.pop(key))
        say(f"  tape {day}: read")
    rows = []
    for lo in SWEEP_SIZES:
        cells = {}
        for after in SWEEP_AFTER:
            cells[str(after)] = result(found.get((lo, after), []))
        rows.append({"size": lo, "after": cells})
    late = []
    for stop in LATE_STOPS:
        row = {"stop": stop}
        for half in ("explore", "check"):
            got = stops.get((stop, half), [])
            r = result([(k, p) for k, p, _, _ in got])
            if r:
                r["stopped"] = sum(s for _, _, s, _ in got)
                r["stopped_winners"] = sum(s and w for _, _, s, w in got)
                r["losses"] = sum((not s) and (not w) for _, _, s, w in got)
            row[half] = r
        late.append(row)
    return {"trades": count, "rows": rows}, {"stops": late}


MODEL_STOPS = (None, 0.05, 0.10, 0.20)  # the fair-value bet: sell once the bid falls this far


def model_stops(moments: Sequence[Moment], explore: set[date]) -> list[dict]:
    """The fair-value bet (the paper trader's rule at a 5c edge, `strategy.decide`), held to
    settlement or sold once its bid falls `stop` below the entry (checked each minute; a taker
    sale with the fee)."""
    from polybtc.strategy import Rules, decide

    rules = Rules(threshold=0.05)
    by_window: dict[str, list[Moment]] = defaultdict(list)
    for m in moments:
        by_window[m.key].append(m)
    trades: dict = defaultdict(list)
    for key, ms in by_window.items():
        ms.sort(key=lambda m: m.t)
        for i, m in enumerate(ms):
            if m.model is None:
                continue
            d = decide(m.model, m.up_ask, round(1 - m.up_bid, 6), m.fee, rules, m.end - m.t)
            if d is None:
                continue
            price = d.price
            cost = price + fee(price, m.fee)
            won = (m.up == 1) == (d.side == "up")
            bids = [_sell(d.side, x) for x in ms[i + 1:]]
            for stop in MODEL_STOPS:
                hit = None if stop is None else next(
                    (b for b in bids if b <= price - stop + 1e-9), None)
                pnl = (1.0 if won else 0.0) - cost if hit is None else \
                    hit - fee(hit, m.fee) - cost
                trades[(stop, "explore" if m.day in explore else "check")].append((key, pnl))
            break
    return [{"stop": stop, "explore": result(trades.get((stop, "explore"), [])),
             "check": result(trades.get((stop, "check"), []))} for stop in MODEL_STOPS]


# The report


def analyze(data: Path, say: Callable[[str], None] = print, horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None)."""
    horizons = (horizon,) if horizon else STUDY
    have = sorted(set(days_with(data, "index")) & set(days_with(data, "windows")))
    out: dict = {"kind": "scalp", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds"),
                 "days": {"count": len(have)}, "enough": ENOUGH, "contracts": CONTRACTS,
                 "minute_signals": MINUTE_SIGNALS, "second_signals": SECOND_SIGNALS}
    moments: list[Moment] = []
    for day in have:
        prints = {**load_index(data, day - timedelta(days=1)), **load_index(data, day)}
        if not prints:
            continue
        vol = MinuteVol(prints, min(prints), max(prints))
        got = day_moments(data, day, prints, vol, horizons)
        moments += got
        say(f"  {day}: {len(got):,} minutes")
    out["costs"] = costs(data, moments, horizons)
    if moments:
        days = sorted({m.day for m in moments})
        explore_days, check_days = split_days(days)
        explore = set(explore_days)
        out["days"].update({"first": str(days[0]), "last": str(days[-1]),
                            "explore": [str(explore_days[0]), str(explore_days[-1])],
                            "check": [str(check_days[0]), str(check_days[-1])] if check_days
                            else None})
        out["minute"] = {}
        for length in horizons:
            mine = [m for m in moments if m.horizon == length]
            e = minute_scalps([m for m in mine if m.day in explore])
            c = minute_scalps([m for m in mine if m.day not in explore])
            rules = sorted(set(e) | set(c), key=lambda r: (list(MINUTE_SIGNALS).index(r.signal),
                                                            r.level, r.hold, r.target or 0,
                                                            r.stop or 0))
            out["minute"][length] = judge([r for r in rules if r.stop is None], e, c)
            out.setdefault("minute_stops", {})[length] = stop_summary(
                [r for r in rules if r.stop is not None], e, c)
            say(f"  minute scalps {length}: {len(rules)} rules")
        out["model_stops"] = model_stops(moments, explore)
    e, c, n = second_scalps(data, say, horizons)
    rules = sorted(set(e) | set(c), key=lambda r: (list(SECOND_SIGNALS).index(r.signal),
                                                    r.level, r.hold, r.target or 0,
                                                    r.stop or 0))
    out["second"] = {"windows": n, **judge([r for r in rules if r.stop is None], e, c)}
    out["second_stops"] = {"windows": n, **stop_summary([r for r in rules if r.stop is not None],
                                                        e, c)}
    out["sweeps"], out["late"] = tape_studies(data, say, horizons)
    return out


def stop_summary(rules: Sequence[Rule], explore: dict, check: dict) -> dict:
    """The rules with a stop and a target: judged like the others, plus each risk:reward
    ratio's best rule (chosen on explore days), and what no signal at all does at each ratio
    (its win rate climbs as the target nears, but it loses the same)."""
    j = judge(rules, explore, check)
    by_ratio = {}
    for r in j["rules"]:
        ratio = round((r["target"] or 0) / r["stop"], 2) if r.get("target") is not None else None
        r["ratio"] = ratio
        best = by_ratio.get(ratio)
        if _lower(r["explore"]) > -9 and (best is None or
                                          _lower(r["explore"]) > _lower(best["explore"])):
            by_ratio[ratio] = r
    baseline = [r for r in j["rules"] if r["signal"] == "always"]
    return {**j, "by_ratio": [by_ratio[k] for k in sorted(by_ratio)], "baseline": baseline}


def _pm(s: dict | None) -> str:
    if not s:
        return "-"
    se = "" if s.get("se2") is None else f" ± {s['se2'] * 100:.2f}c"
    return f"{s['n']:>5,} {s['mean'] * 100:+.2f}c{se}"


def _summary(name: str, j: dict) -> list[str]:
    rows = j["rules"]
    out = [f"{name}: {len(rows)} rules. Surely positive (mean less two errors above zero, "
           f"{ENOUGH}+ trades): {j['sure_explore']} on explore, {j['sure_check']} on check, "
           f"{j['sure_both']} on both."]
    if j.get("best"):
        r = next(x for x in rows if x["name"] == j["best"])
        out.append(f"  Surest on explore: {r['name']}: explore {_pm(r['explore'])}, check "
                   f"{_pm(r['check'])}")
    # the best few by signal, to see each idea's best shot
    by_signal: dict[str, dict] = {}
    for r in rows:
        if r["explore"] and r["explore"]["n"] >= ENOUGH and (
                r["signal"] not in by_signal or
                _lower(r["explore"]) > _lower(by_signal[r["signal"]]["explore"])):
            by_signal[r["signal"]] = r
    for signal, r in by_signal.items():
        out.append(f"    best {signal:<8} {r['name']:<46} explore {_pm(r['explore']):>22}  "
                   f"check {_pm(r['check']):>22}")
    return out


def render(s: dict) -> str:
    out = ["Scalping BTC's windows: in and out before settlement", ""]
    c = s.get("costs") or {}
    out.append("1. What a round trip costs (taker both ways, 10 contracts an order): spread + "
               "2 fees")
    for name, label in (("recorded", "recorded quotes, each second"),
                        ("minutes", "a month of minute prices")):
        if c.get(name):
            out.append(f"  {label}:")
            for r in c[name]:
                out.append(f"    {r['lo'] * 100:>3.0f}-{r['hi'] * 100:<3.0f}c  spread median "
                           f"{r['median_spread'] * 100:.1f}c (mean {r['mean_spread'] * 100:.1f}c)"
                           f"  round trip {r['round_trip'] * 100:.1f}c  ({r['n']:,} readings)")
    if c.get("rounding"):
        out.append("  The fee a contract by order size (rounded to the cent per order, half to "
                   "even; theta 0.095):")
        out.append("    price  exact   " + "  ".join(f"{n:>5}" for n in ORDER_SIZES))
        for r in c["rounding"]:
            out.append(f"    {r['price'] * 100:>4.0f}c  {r['exact'] * 100:.2f}c  " + "  ".join(
                f"{r['per_contract'][str(n)] * 100:>4.2f}c" for n in ORDER_SIZES))
    for horizon, j in (s.get("minute") or {}).items():
        out.append("")
        out.append("\n".join(_summary(f"2. Minute scalps, {horizon} windows (30 days)", j)))
    sec = s.get("second")
    if sec:
        out.append("")
        out.append("\n".join(_summary(f"3. Second scalps, recorded days ({sec['windows']} "
                                      "windows)", sec)))
    sw = s.get("sweeps")
    if sw and sw["rows"]:
        out.append("")
        out.append("4. Sweeps (2c+ through several levels, 10-90c): the price afterwards, in the "
                   "sweep's direction")
        for r in sw["rows"]:
            cells = "  ".join(f"+{a} s {_pm(v)}" for a, v in r["after"].items())
            out.append(f"  {r['size']:>5,}+ contracts:  {cells}")
        out.append("  Negative: the price came back. Fading a sweep pays only if it comes back by "
                   "more than a round trip (above).")
    stops = [(f"minute scalps, {h} windows", j) for h, j in (s.get("minute_stops") or {}).items()]
    if s.get("second_stops") and s["second_stops"]["rules"]:
        stops.append(("second scalps, recorded days", s["second_stops"]))
    if stops:
        out.append("")
        out.append("5. Risk:reward and stop-losses on scalps: a stop below the entry (sold as a "
                   "taker at the bid), a target 1, 2 or 3 times as far above")
        out.append("  (On minute prices a stop is checked once a minute, so it sells well past its "
                   "level: the second-by-second results are the fair test.)")
        for name, j in stops:
            out.append(f"  {name}: {len(j['rules'])} rules, surely positive {j['sure_explore']} "
                       f"on explore, {j['sure_check']} on check, {j['sure_both']} on both")
            for r in j["by_ratio"]:
                out.append(f"    best at R:R 1:{r['ratio']:g}: {r['name']:<58} explore "
                           f"{_pm(r['explore']):>22}  check {_pm(r['check']):>22}")
            base = [r for r in j["baseline"] if r["explore"] and r["hold"] == max(
                x["hold"] for x in j["baseline"])]
            if base:
                out.append("    no signal at all (longest hold): the win rate moves with the "
                           "ratio, the loss doesn't")
                for r in base:
                    e = r["explore"]
                    out.append(f"      stop -{r['stop'] * 100:.0f}c, R:R 1:{r['ratio']:g}: won "
                               f"{e['won']:.0%}, {_pm(e)}")
    late = (s.get("late") or {}).get("stops")
    if late:
        out.append("")
        out.append("6. Stop-losses on bets held to settlement")
        out.append("  The late favourite (bought at 99c in the last 30 s; 30 days of the tape), "
                   "sold if it trades this low:")
        for r in late:
            label = "no stop" if r["stop"] is None else f"stop at {r['stop'] * 100:.0f}c"
            cells = []
            for half in ("explore", "check"):
                x = r.get(half)
                cells.append("-" if not x else f"{half} {_pm(x)}, stopped {x['stopped']} "
                             f"({x['stopped_winners']} would have won), lost {x['losses']}")
            out.append(f"    {label:<12} " + "   ".join(cells))
    model = s.get("model_stops")
    if model:
        out.append("  The fair-value bet (5c edge, the paper trader's rule; minute prices), sold "
                   "if its bid falls this far:")
        for r in model:
            label = "no stop" if r["stop"] is None else f"stop -{r['stop'] * 100:.0f}c"
            out.append(f"    {label:<12} explore {_pm(r['explore'])}   check {_pm(r['check'])}")
    return "\n".join(out)


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "scalp", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data"))
    add_length_arg(parser)
    args = parser.parse_args(argv)
    run_reports(args.data, lengths(args.length), analyze, render, "scalp",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
