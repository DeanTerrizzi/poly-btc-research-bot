"""polybtc-making: is market making on Polymarket's BTC windows worth it? Two answers from the
recorder's live data (it needs API keys, for the stream's trades and books).

1. The real makers: every trade recorded from Polymarket's stream has a maker (whose order was
   resting) and a taker. Held to settlement, what did the maker make per contract, overall,
   by time left, by price, and on the trades where the maker's price beat our fair value by
   at least 1c? And what had the price done 10 s and 60 s later (the markout: whether the
   takers knew something)? If makers as a whole lose, a careful one has to be very selective.

2. Our maker, replayed (`making.MakerAccount`, the same code as the live paper account): each
   recorded second it requotes from what the recorder knew then (the live book, the fair
   value, Kalshi's quote), and each recorded trade fills it only if it would have reached our
   order through the queue. Run for a few variants of the rule, all on the same seconds.

3. Who moves first: each recorded second, how Polymarket's midpoint moved against how our live
   model, Kalshi's midpoint and each exchange's BTC price moved, a few seconds earlier or later.
   A maker quoting around a fair value that moves after Polymarket is quoting stale prices.

4. Every trade, and speed: the stream leaves out about 38% of the trades on Polymarket's public
   tape (tape.py), mostly fast sweeps, so 1. flatters the makers. On days with both, every tape
   trade with the stream's true side where it was sent and the tape's guessed side where it
   wasn't: what makers made on all of them. And by how long the price had been still before
   each trade (since the last trade at another price): would a maker fast enough to step aside
   after every price move keep the better fills?

    uv run polybtc-making           prints the report, saves data/reports/making-DATE.txt
                                    and making-latest.json (the app's Strategies page)

Judge on many windows: a day has 288 5-minute and 96 15-minute windows, and a few days of
fills still carry wide error bars (shown as ±, two standard errors, clustered by window).
"""

from __future__ import annotations

import argparse
import bisect
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path

from polybtc.api import Book, Level
from polybtc.app.data import slug_window
from polybtc.history import read_rows
from polybtc.making import (
    LATE_MAKER_RULES,
    MAKER_RULES,
    Fill,
    MakerAccount,
    MakerRules,
    maker_fair,
)
from polybtc.recorded import Quotes, load_outcomes, load_quotes
from polybtc.split import add_length_arg, lengths, run_reports

DECIDE_LAG = 0.5  # seconds from a recorder step's start to its quotes (the reads come first)
BOOK_MAX_AGE = 60.0  # seconds: an older book isn't quoted on (stream books are saved on change)
MARKOUTS = (10, 60)  # seconds after a fill
ENOUGH_WINDOWS = 100  # before a result is more than a first look
VARIANTS: dict[str, MakerRules] = {
    "default (1c, Kalshi for 15m)": MAKER_RULES,
    "2c from fair": replace(MAKER_RULES, edge=0.02),
    "3c from fair": replace(MAKER_RULES, edge=0.03),
    "model only (no Kalshi)": replace(MAKER_RULES, fair="model"),
    "stop 2 min before end": replace(MAKER_RULES, stop_before_end=120),
    "1 s latency": replace(MAKER_RULES, latency=1.0),
    "join the best, 1c": replace(MAKER_RULES, improve=False),
    "join the best, 2c": replace(MAKER_RULES, improve=False, edge=0.02),
    "Polymarket's own price, joined": replace(MAKER_RULES, fair="market", edge=0.005,
                                              improve=False),
    "blend of fair and Polymarket": replace(MAKER_RULES, fair="blend"),
    "keep its place within 1c": replace(MAKER_RULES, keep_within=0.01),
    "keep its place within 2c": replace(MAKER_RULES, keep_within=0.02),
    "Polymarket's price, keep place 1c": replace(MAKER_RULES, fair="market", edge=0.005,
                                                 improve=False, keep_within=0.01),
    # Long shots are overpriced on history (1-5c sides won 0.91% while selling for ~1.8c): quote
    # into the tails and the last seconds too, where that would show up
    "any price, to 5 s left": replace(MAKER_RULES, band=(0.0, 1.0), stop_before_end=5),
    # The late favourite bid (the paper-maker-late account): 99c for the near-certain side in
    # the last 30 s, nothing else
    "late favourite bid, 99c, last 30 s": LATE_MAKER_RULES,
}
LAGS = range(-3, 4)  # seconds: k > 0 means the source moved k seconds before Polymarket
SOURCES = ("model", "kalshi", "coinbase", "kraken", "cryptocom", "bitstamp")
LEFT = {"5m": [(0, 30), (30, 60), (60, 120), (120, 301)],
        "15m": [(0, 30), (30, 60), (60, 120), (120, 300), (300, 901)]}
PRICES = [(0.0, 0.10), (0.10, 0.30), (0.30, 0.70), (0.70, 0.90), (0.90, 1.01)]


def _rows(path: Path) -> list[dict]:
    return read_rows(path) if path.exists() else []


def streamed_days(data: Path) -> list[date]:
    """Recorded days with trades from the live stream."""
    return [date.fromisoformat(f.name) for f in sorted(data.glob("????-??-??"))
            if (f / "trades.jsonl").exists()]


# Statistics


def weighted(rows: Iterable[tuple[str, float, float]]) -> dict | None:
    """(window, contracts, P&L per contract) rows: the mean per contract, weighted by
    contracts, with two standard errors clustered by window."""
    rows = list(rows)
    qty = sum(q for _, q, _ in rows)
    if not rows or qty <= 0:
        return None
    mean = sum(q * x for _, q, x in rows) / qty
    clusters: dict[str, float] = defaultdict(float)
    for key, q, x in rows:
        clusters[key] += q * (x - mean)
    n = len(clusters)
    if n < 2:  # one window says nothing about the spread between windows
        return {"n": len(rows), "windows": n, "contracts": qty, "mean": mean, "se2": None,
                "total": mean * qty}
    se = math.sqrt(sum(v * v for v in clusters.values()) * n / (n - 1)) / qty
    return {"n": len(rows), "windows": n, "contracts": qty, "mean": mean, "se2": 2 * se,
            "total": mean * qty}


def per_window(pnls: Sequence[float]) -> dict | None:
    if not pnls:
        return None
    n = len(pnls)
    mean = sum(pnls) / n
    se2 = 2 * math.sqrt(sum((p - mean) ** 2 for p in pnls) / (n - 1) / n) if n > 1 else None
    return {"n": n, "mean": mean, "se2": se2, "total": sum(pnls),
            "won": sum(p > 0 for p in pnls) / n}


# What the recorder knew, second by second


@dataclass
class Day:
    day: date
    trades: list[dict]
    books: list[dict]
    fair: list[dict]
    kalshi: list[dict]
    quotes: dict[str, Quotes]
    spot: list[dict]


def load_day(data: Path, day: date) -> Day:
    folder = data / str(day)
    trades = sorted(_rows(folder / "trades.jsonl"), key=lambda r: r["t"])
    streamed = {r["slug"] for r in trades}
    books = [r for r in _rows(folder / "books.jsonl") if r["slug"] in streamed]
    return Day(day, trades, books, _rows(folder / "fair.jsonl"), _rows(folder / "kalshi.jsonl"),
               load_quotes(folder), _rows(folder / "spot.jsonl"))


class Lookup:
    """The newest row at or before a moment, for rows in time order."""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.times = [r["t"] for r in rows]

    def at(self, moment: float) -> dict | None:
        i = bisect.bisect_right(self.times, moment) - 1
        return self.rows[i] if i >= 0 else None


def _book(row: dict) -> Book:
    return Book(row["slug"], tuple(Level(p, q) for p, q in row["bids"]),
                tuple(Level(p, q) for p, q in row["asks"]), row.get("state", ""), row.get("x"))


def _mid(quotes: Quotes | None, moment: float) -> float | None:
    q = quotes.at(moment) if quotes else None
    if not q or q[0] is None or q[1] is None:
        return None
    return (q[0] + q[1]) / 2


# 1. The real makers


def flow(days: Sequence[Day], outcomes: dict[str, dict]) -> dict:
    """What the makers of every recorded trade made, held to settlement."""
    rows: dict[str, list] = defaultdict(list)
    marks: dict[int, list] = {s: [] for s in MARKOUTS}
    edges: list = []  # the maker's price against our fair value, where there was one
    intents: Counter = Counter()
    prints = 0
    for d in days:
        fair = {int(r["t"]): r for r in d.fair}
        kalshi = Lookup(d.kalshi)
        for r in d.trades:
            w = outcomes.get(r["slug"])
            found = slug_window(r["slug"])
            if not w or not found or r["qty"] <= 0:
                continue
            horizon, _, end = found
            up = 1.0 if w["outcome"] == "up" else 0.0
            bought = r.get("maker_side") == "ORDER_SIDE_BUY"  # the maker bought Up
            p, q, key = r["price"], r["qty"], r["slug"]
            pnl = (up - p) if bought else (p - up)
            prints += 1
            intents[r.get("taker_intent", "").replace("ORDER_INTENT_", "")] += q
            rows["all"].append((key, q, pnl))
            rows[horizon].append((key, q, pnl))
            left = end - r["t"]
            for lo, hi in LEFT[horizon]:
                if lo <= left < hi:
                    rows[f"{horizon} {lo}-{hi - 1 if hi in (301, 901) else hi}s left"].append(
                        (key, q, pnl))
            for lo, hi in PRICES:
                if lo <= p < hi:
                    rows[f"price {lo * 100:.0f}-{min(hi, 1) * 100:.0f}c"].append((key, q, pnl))
            f = fair.get(int(r["t"])) or fair.get(int(r["t"]) - 1)
            model = ((f or {}).get(horizon) or {}).get("live")
            if ((f or {}).get(horizon) or {}).get("slug") != r["slug"]:
                model = None
            k = kalshi.at(r["t"])
            to_beat = w.get("to_beat")
            fv = maker_fair(horizon, model, k if k and k.get("end") == end else None, to_beat)
            if fv is not None:
                edge = (fv - p) if bought else (p - fv)
                edges.append((key, q, edge))
                rows["maker beat fair by 1c+" if edge >= 0.01 else
                     "maker within 1c of fair or worse"].append((key, q, pnl))
            for s in MARKOUTS:
                if r["t"] + s < end - 1:
                    later = _mid(d.quotes.get(r["slug"]), r["t"] + s)
                    if later is not None:
                        marks[s].append((key, q, (later - p) if bought else (p - later)))
    order = ["all", "5m", "15m"] + [f"{h} {lo}-{hi - 1 if hi in (301, 901) else hi}s left"
                                    for h in ("5m", "15m") for lo, hi in LEFT[h]] + \
        [f"price {lo * 100:.0f}-{min(hi, 1) * 100:.0f}c" for lo, hi in PRICES] + \
        ["maker beat fair by 1c+", "maker within 1c of fair or worse"]
    total = sum(intents.values()) or 1
    return {"prints": prints,
            "groups": [{"name": name, **weighted(rows[name])} for name in order
                       if weighted(rows.get(name, []))],
            "markouts": {str(s): weighted(marks[s]) for s in MARKOUTS},
            "edge": weighted(edges),
            "taker_intents": {k: v / total for k, v in intents.most_common()}}


# 3. Who moves first


def _corr(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 30:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if not sx or not sy:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / (sx * sy)


def lead_lag(days: Sequence[Day], horizons: Sequence[str] = ("5m", "15m")) -> dict:
    """For each window length and source: the correlation of the source's change over one
    recorder step with Polymarket's midpoint change k steps later. Every value is from the same
    step (the step's start for prices, its reads for quotes), so k = 0 is "the same second".
    The peak's k is who moved first: positive, the source; negative, Polymarket."""
    out: dict = {"lags": list(LAGS), **{h: {} for h in horizons}}
    for horizon in horizons:
        pairs: dict[str, tuple[list, list]] = {s: ([], []) for s in SOURCES}
        for d in days:
            spot = {int(r["t"]): r for r in d.spot}
            kalshi = Lookup(d.kalshi)
            steps: dict[int, dict] = {}
            for r in d.fair:
                w = r.get(horizon)
                if not w or w.get("bid") is None or w.get("ask") is None:
                    continue
                mid = (w["bid"] + w["ask"]) / 2
                if not 0.05 <= mid <= 0.95:
                    continue
                sec = int(r["t"])
                values = {"pm": mid, "slug": w["slug"], "model": w.get("live")}
                k = kalshi.at(r["t"] + 0.5)
                if horizon == "15m" and k and k.get("bid") is not None and \
                        k.get("ask") is not None and k.get("pm_to_beat") is not None and \
                        abs(k["pm_to_beat"] - (k.get("strike") or 0)) < 0.005:
                    values["kalshi"] = (k["bid"] + k["ask"]) / 2
                for name, q in ((spot.get(sec) or {}).get("q") or {}).items():
                    if q[2] < 3:
                        values[name] = (q[0] + q[1]) / 2
                steps[sec] = values
            for sec, now in steps.items():
                before = steps.get(sec - 1)
                if not before or before["slug"] != now["slug"]:
                    continue
                for lag in LAGS:
                    a, b = steps.get(sec + lag - 1), steps.get(sec + lag)
                    if not a or not b or a["slug"] != now["slug"] or b["slug"] != now["slug"]:
                        continue
                    for source in SOURCES:
                        if now.get(source) is None or before.get(source) is None:
                            continue
                        xs, ys = pairs.setdefault(f"{source}@{lag}", ([], []))
                        xs.append(now[source] - before[source])
                        ys.append(b["pm"] - a["pm"])
        for source in SOURCES:
            row = [_corr(*pairs[f"{source}@{lag}"]) if f"{source}@{lag}" in pairs else None
                   for lag in LAGS]
            if any(c is not None for c in row):
                out[horizon][source] = row
    return out


# 2. Our maker, replayed


def replay(days: Sequence[Day], outcomes: dict[str, dict],
           variants: dict[str, MakerRules] = VARIANTS) -> list[dict]:
    """Every variant on the same recorded seconds, in step: books, trades and decisions in
    time order."""
    accounts = {name: MakerAccount(None, rules, keep_fills=None)
                for name, rules in variants.items()}
    quotes: dict[str, Quotes] = {}
    for d in days:
        quotes.update(d.quotes)
        kalshi = Lookup(d.kalshi)
        latest: dict[str, tuple[float, dict]] = {}  # slug -> (when, book row)
        events: list[tuple[float, int, object]] = []
        events += [(r["t"] + DECIDE_LAG, 0, ("book", r)) for r in d.books]
        events += [(r["t"], 1, ("trade", r)) for r in d.trades]
        events += [(r["t"] + DECIDE_LAG, 2, ("decide", r)) for r in d.fair]
        events.sort(key=lambda e: (e[0], e[1]))
        streamed = {r["slug"] for r in d.trades}
        batch: list[dict] = []
        for t, _, (kind, r) in events:
            if kind != "trade" and batch:  # one taker order's prints arrive together
                for account in accounts.values():
                    account.on_trades(batch)
                batch = []
            if kind == "trade":
                batch.append(r)
            elif kind == "book":
                latest[r["slug"]] = (t, r)
            else:
                k = kalshi.at(r["t"])
                for horizon in ("5m", "15m"):
                    w = r.get(horizon)
                    found = slug_window(w["slug"]) if w else None
                    if not found or w["slug"] not in streamed:
                        continue
                    end = found[2]
                    seen = latest.get(w["slug"])
                    if seen is None or t - seen[0] > BOOK_MAX_AGE:
                        continue
                    book = _book(seen[1])
                    to_beat = (outcomes.get(w["slug"]) or {}).get("to_beat")
                    if to_beat is None and k:
                        to_beat = k.get("pm_to_beat")
                    k_same = k if k and k.get("end") == end else None
                    for account in accounts.values():
                        fair = maker_fair(horizon, w.get("live"), k_same, to_beat,
                                          account.rules.fair, book)
                        account.quote(t, w["slug"], horizon, end, fair, book)
        if batch:
            for account in accounts.values():
                account.on_trades(batch)
    out = []
    for name, account in accounts.items():
        fills = [f for w in account.windows.values() for f in w.fills]
        for slug in list(account.windows):
            o = outcomes.get(slug)
            if o:
                account.settle(slug, o["outcome"], o["end"])
        out.append(_result(name, account, fills, quotes, outcomes))
    return out


def _result(name: str, account: MakerAccount, fills: list[Fill], quotes: dict[str, Quotes],
            outcomes: dict[str, dict]) -> dict:
    settled = list(account.settled.values())
    per_contract = [(r["slug"], r["volume"], r["pnl"] / r["volume"]) for r in settled
                    if r["volume"]]
    marks = {}
    for s in MARKOUTS:
        rows = []
        for f in fills:
            found = slug_window(f.slug)
            if found and f.t + s < found[2] - 1:
                later = _mid(quotes.get(f.slug), f.t + s)
                if later is not None:
                    rows.append((f.slug, f.qty, (later - f.price) if f.side == "buy"
                                 else (f.price - later)))
        marks[str(s)] = weighted(rows)
    edges = [(f.slug, f.qty, f.edge) for f in fills if f.edge is not None]
    by_horizon = {}
    for h in ("5m", "15m"):
        rows = [r for r in settled if r["h"] == h]
        by_horizon[h] = {"windows": per_window([r["pnl"] for r in rows]),
                         "per_contract": weighted((r["slug"], r["volume"],
                                                   r["pnl"] / r["volume"])
                                                  for r in rows if r["volume"])}
    crossed = sum(f.qty for f in fills if f.how == "crossed")
    volume = sum(f.qty for f in fills)
    # Each fill held to settlement, grouped: which fills lose?
    groups: dict[str, list] = defaultdict(list)
    for f in fills:
        o, found = outcomes.get(f.slug), slug_window(f.slug)
        if not o or not found:
            continue
        up = 1.0 if o["outcome"] == "up" else 0.0
        value = (up - f.price) if f.side == "buy" else (f.price - up)
        groups[f"{f.how}"].append((f.slug, f.qty, value))
        horizon, end = found[0], found[2]
        for lo, hi in LEFT[horizon]:
            if lo <= end - f.t < hi:
                groups[f"{horizon} {lo}-{hi - 1 if hi in (301, 901) else hi}s left"].append(
                    (f.slug, f.qty, value))
        for lo, hi in PRICES:
            if lo <= f.price < hi:
                groups[f"price {lo * 100:.0f}-{min(hi, 1) * 100:.0f}c"].append(
                    (f.slug, f.qty, value))
    return {"name": name, "rules": {**asdict(account.rules), "band": list(account.rules.band)},
            "windows": per_window([r["pnl"] for r in settled]),
            "per_contract": weighted(per_contract), "fills": len(fills), "volume": volume,
            "crossed_share": crossed / volume if volume else None,
            "fill_groups": [{"name": k, **weighted(v)} for k, v in sorted(groups.items())],
            "edge": weighted(edges), "markouts": marks, "by_horizon": by_horizon,
            "unsettled": len([s for s in account.windows if s not in outcomes])}


# The report


# 4. Every trade on the tape, and speed

STILL = [(0, 0.1), (0.1, 0.25), (0.25, 0.5), (0.5, 1), (1, 2), (2, 5), (5, 15), (15, None)]
STEP_ASIDE = (0, 0.1, 0.25, 0.5, 1, 2, 5)  # seconds a maker stays out after a price change


def _exchange_seconds(stamp: str) -> float:
    """'2026-11-18T18:00:00.386215393Z' -> unix seconds."""
    head, frac = stamp[:19], stamp[19:].rstrip("Z")
    return datetime.fromisoformat(head + "+00:00").timestamp() + \
        (float("0" + frac) if frac else 0.0)


def whole_tape(data: Path, say=print, horizons: Sequence[str] = ("5m", "15m")) -> dict | None:
    """What makers made on every trade, from the tape, with true sides where the stream sent
    them; and by how still the price had been. Only windows the stream watched from their
    first fifth to their last (a recorder restart would make sent trades look hidden)."""
    from datetime import timedelta

    from polybtc import tape

    groups: dict[str, list] = defaultdict(list)
    still: dict[int, list] = defaultdict(list)
    fills: list[tuple[str, float, float, float]] = []
    right = wrong = 0.0
    used = []
    for day in tape.tape_days(data):
        utc_days = [day - timedelta(days=1), day]
        sent: dict[str, dict[tuple, list]] = defaultdict(lambda: defaultdict(list))
        seen: dict[str, list[float]] = defaultdict(list)
        for d in utc_days:
            for r in _rows(data / str(d) / "trades.jsonl"):
                found = slug_window(r["slug"])
                if not found or found[0] not in horizons or not r.get("time"):
                    continue
                key = f"{found[0]}-{found[1]}"
                t = _exchange_seconds(r["time"])
                sent[key][(round(t, 3), r["price"], r["qty"])].append(
                    r.get("maker_side") == "ORDER_SIDE_BUY")
                seen[key].append(t)
        watched = set()
        for key, times in seen.items():
            horizon, start = key.split("-")
            length = 300 if horizon == "5m" else 900
            start = int(start)
            if min(times) < start + length / 5 and max(times) > start + length * 4 / 5:
                watched.add(key)
        if not watched:
            continue
        outcomes = tape.outcomes_for(data, utc_days)
        used.append(str(day))
        say(f"  tape {day}: {len(watched)} windows the stream watched")
        last: dict[str, tuple[float, float]] = {}  # key -> (last price, when it changed)
        for pr in tape.read_tape(tape.tape_dir(data) / f"{day}.csv.gz"):
            if pr.key not in watched or not pr.side:
                continue
            w = outcomes.get(pr.key)
            if not w:
                continue
            price, changed = last.get(pr.key, (None, -math.inf))
            if price is not None and pr.price != price:
                changed = pr.t
            last[pr.key] = (pr.price, changed)
            up = 1.0 if w["outcome"] == "up" else 0.0
            sides = sent[pr.key].get((round(pr.t, 3), pr.price, pr.qty))
            guess = pr.side == "s"  # the taker sold Up, so the maker bought it
            if sides:
                bought = sides.pop()
                group = "sent"
                if guess == bought:
                    right += pr.qty
                else:
                    wrong += pr.qty
            else:
                bought, group = guess, "hidden"
            pnl = (up - pr.price) if bought else (pr.price - up)
            groups[group].append((pr.key, pr.qty, pnl))
            groups["all"].append((pr.key, pr.qty, pnl))
            quiet = pr.t - changed
            fills.append((pr.key, pr.qty, pnl, quiet))
            for i, (lo, hi) in enumerate(STILL):
                if lo <= quiet and (hi is None or quiet < hi):
                    still[i].append((pr.key, pr.qty, pnl))
                    break
    if not fills:
        return None
    total = sum(q for _, q, _, _ in fills)
    return {
        "days": used,
        "groups": {k: weighted(v) for k, v in groups.items()},
        "guessed_right": right / (right + wrong) if right + wrong else None,
        "still": [{"lo": lo, "hi": hi, "share": sum(q for _, q, _ in still[i]) / total,
                   **(weighted(still[i]) or {})} for i, (lo, hi) in enumerate(STILL)
                  if still[i]],
        "step_aside": [{"seconds": s, "share": sum(q for _, q, _, quiet in fills
                                                   if quiet >= s) / total,
                        **(weighted((k, q, p) for k, q, p, quiet in fills if quiet >= s) or {})}
                       for s in STEP_ASIDE],
    }


def only(d: Day, horizon: str) -> Day:
    """A recorded day's data for one window length's windows only."""
    def mine(slug: str) -> bool:
        found = slug_window(slug)
        return bool(found) and found[0] == horizon

    return Day(d.day, [r for r in d.trades if mine(r["slug"])],
               [r for r in d.books if mine(r["slug"])],
               [{k: v for k, v in r.items() if k not in ("5m", "15m") or k == horizon}
                for r in d.fair],
               d.kalshi, {slug: q for slug, q in d.quotes.items() if mine(slug)}, d.spot)


def analyze(data: Path, say=print, horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None)."""
    horizons = (horizon,) if horizon else ("5m", "15m")
    days = streamed_days(data)
    loaded, outcomes = [], {}
    for day in days:
        d = load_day(data, day)
        if horizon:
            d = only(d, horizon)
        say(f"  {day}: {len(d.trades):,} trades, {len(d.books):,} live books")
        loaded.append(d)
        outcomes.update({w["slug"]: w for w in load_outcomes(data, day)})
    out: dict = {"kind": "making", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds"),
                 "days": {"count": len(days), "first": str(days[0]) if days else None,
                          "last": str(days[-1]) if days else None},
                 "enough": ENOUGH_WINDOWS, "flow": None, "replay": []}
    if not loaded:
        return out
    out["flow"] = flow(loaded, outcomes)
    out["replay"] = replay(loaded, outcomes)
    out["lead_lag"] = lead_lag(loaded, horizons)
    out["tape"] = whole_tape(data, say, horizons)
    return out


def _c(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x * 100:+.{digits}f}c"


def _stat(s: dict | None) -> str:
    if not s:
        return "-"
    if s["se2"] is None:
        return f"{s['mean'] * 100:+.2f}c (1 window)"
    return f"{s['mean'] * 100:+.2f}c ± {s['se2'] * 100:.2f}c"


def render(s: dict) -> str:
    out = ["Market making on Polymarket's BTC windows, from the live stream's trades", ""]
    if not s.get("flow"):
        return "\n".join(out + ["No streamed trades yet: the recorder saves them once API keys "
                                "are in .env (uv run polybtc-account check)."])
    d, f = s["days"], s["flow"]
    out.append(f"Days: {d['count']}, {d['first']} to {d['last']}. Trades with a known outcome: "
               f"{f['prints']:,}")
    out.append("")
    out.append("1. The real makers: what the resting side of each trade made per contract, held "
               "to settlement")
    out.append(f"  {'':<34}{'trades':>8}{'windows':>9}{'contracts':>11}  {'per contract':>17}")
    for g in f["groups"]:
        out.append(f"  {g['name']:<34}{g['n']:>8,}{g['windows']:>9,}{g['contracts']:>11,.0f}  "
                   f"{_stat(g):>17}")
    out.append("  Markouts (the midpoint later, from the maker's side; negative = the takers "
               "knew something):")
    for sec, m in f["markouts"].items():
        out.append(f"    after {sec:>2} s: {_stat(m)}")
    intents = ", ".join(f"{k.lower().replace('_', ' ')} {v:.0%}"
                        for k, v in f["taker_intents"].items())
    out.append(f"  Takers' intents, by contracts: {intents}")
    out.append("")
    out.append("2. Our maker, replayed on the same seconds (simulated fills through the queue; "
               "no fees for makers)")
    out.append(f"  {'variant':<30}{'windows':>8}{'fills':>7}{'contracts':>10}  "
               f"{'per contract':>17}  {'per window':>17}  {'edge at fill':>12}  "
               f"{'60 s markout':>12}")
    for r in s["replay"]:
        w = r["windows"]
        out.append(f"  {r['name']:<30}{(w or {}).get('n', 0):>8,}{r['fills']:>7,}"
                   f"{r['volume']:>10,.0f}  {_stat(r['per_contract']):>17}  "
                   f"{(_money(w) if w else '-'):>17}  "
                   f"{_c((r['edge'] or {}).get('mean')):>12}  "
                   f"{_c((r['markouts'].get('60') or {}).get('mean')):>12}")
    ll = s.get("lead_lag")
    if ll:
        out.append("")
        out.append("3. Who moves first: correlation of each source's move with Polymarket's "
                   "midpoint move k seconds later")
        out.append("   (peak at k > 0: the source moved first; k < 0: Polymarket did)")
        head = "".join(f"{k:>+8d}" for k in ll["lags"])
        for horizon in [h for h in ("5m", "15m") if h in ll]:
            out.append(f"  {horizon:<4}{'k =':>11}{head}")
            for source, row in ll[horizon].items():
                out.append(f"  {'':<4}{source:>11}" + "".join(
                    f"{c:>+8.3f}" if c is not None else f"{'-':>8}" for c in row))
    tp = s.get("tape")
    if tp:
        g = tp["groups"]
        out.append("")
        out.append(f"4. Every trade on the tape ({', '.join(tp['days'])}; the stream's true side "
                   "where it sent the trade, the tape's guess where it didn't)")
        for key, label in (("sent", "sent by the stream"), ("hidden", "hidden from the stream"),
                           ("all", "every trade")):
            st = g.get(key)
            if st:
                share = st["contracts"] / g["all"]["contracts"]
                out.append(f"  {label:<24}{share:>6.1%} of volume   makers made {_stat(st)} "
                           "a contract")
        if tp["guessed_right"] is not None:
            out.append(f"  (the guessed side was right on {tp['guessed_right']:.0%} of the sent "
                       "contracts, so the hidden row leans toward zero)")
        out.append("  By how long the price had been still before the trade:")
        for r in tp["still"]:
            span = f"{r['lo']:g}-{r['hi']:g} s" if r["hi"] is not None else f"{r['lo']:g}+ s"
            out.append(f"    {span:<10}{r['share']:>6.1%} of volume   {_stat(r)}")
        out.append("  A maker that steps aside for L seconds after every price change keeps:")
        for r in tp["step_aside"]:
            out.append(f"    L = {r['seconds']:<5g}{r['share']:>6.1%} of volume   {_stat(r)}")
    out.append("")
    most = max(((r["windows"] or {}).get("n", 0) for r in s["replay"]), default=0)
    if most < s["enough"]:
        out.append(f"Too few to tell: {most} windows traded, and {s['enough']} is the least worth "
                   "judging. Leave the recorder running; this report grows with it.")
    else:
        best = max(s["replay"], key=lambda r: (r["per_contract"] or {}).get("mean", -1))
        pc = best["per_contract"]
        se2 = pc["se2"] or 0.0
        verdict = "made money beyond the noise" if pc["mean"] - se2 > 0 else \
            "lost beyond the noise" if pc["mean"] + se2 < 0 else "is within the noise"
        out.append(f"Best variant: {best['name']}, which {verdict} ({_stat(pc)} a contract). "
                   "Several variants were tried, so the best one flatters itself: confirm it on "
                   "later days before trusting it.")
    return "\n".join(out)


def _money(w: dict) -> str:
    if w["se2"] is None:
        return f"${w['mean']:+.2f}"
    return f"${w['mean']:+.2f} ± ${w['se2']:.2f}"


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "making", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data"))
    add_length_arg(parser)
    args = parser.parse_args(argv)
    run_reports(args.data, lengths(args.length), analyze, render, "making",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
