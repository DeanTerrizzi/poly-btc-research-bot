"""polybtc-timing: when does buying pay? By the minute of the window, the price, the hour, the day.

Every purchase that could have been made in the downloaded history: each settled 5- and
15-minute window, each whole minute from one minute in to one minute before the end, either
side, at what buying it really cost then (minute prices, read as of the minute's end), plus
Polymarket's taker fee (as charged on 10 contracts), held to settlement. About 140,000 of them
over a month. Then each is sliced:

- by when in the window: minutes left (5m: 4 to 1; 15m: 14 to 1)
- by price paid: 1-5c, 5-10c, 10-20c, ... 90-95c, 95-99c
- by the hour of day and the day of the week, in New York time
- and the combinations: minutes left x price, time of day x price, day of week x price, time
  of day x part of the window

Inside the last minute, which minute prices can't see, the trade tape does: each window's first
trade at each price in each stretch of its last 60 seconds (as `tape.Marks`: whoever started the
trade, the market priced the side there). Whether that price could really be bought is a
separate question (see tape.py), so these are an upper bound.

With hundreds of slices, some look profitable by luck alone (about 1 in 40 per half at two
standard errors). So every slice is judged on explore days (the first two thirds) and again on
check days, and the report counts how many held up on both.

    uv run polybtc-timing     prints the report, saves data/reports/timing-DATE.txt and
                              timing-latest.json (the app's Research page)
"""

from __future__ import annotations

import argparse
import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from polybtc.calibrate import split_days
from polybtc.fees import charged_fee
from polybtc.history import days_with, load_windows
from polybtc.split import add_length_arg, lengths, run_reports

ET = ZoneInfo("America/New_York")
STUDY = ("5m", "15m")
CONTRACTS = 10
PRICE_EDGES = (0.0, 0.05, 0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95, 1.0)
GROUPS = {"long shot (under 20c)": (0.0, 0.20), "middle (20-80c)": (0.20, 0.80),
          "favourite (80c+)": (0.80, 1.0)}
BLOCKS = ((0, 4, "midnight-4 am"), (4, 8, "4-8 am"), (8, 12, "8 am-noon"),
          (12, 16, "noon-4 pm"), (16, 20, "4-8 pm"), (20, 24, "8 pm-midnight"))
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
PHASES = {"5m": ((3, 4, "first half (4-3 min left)"), (1, 2, "last half (2-1 min left)")),
          "15m": ((10, 14, "early (14-10 min left)"), (4, 9, "middle (9-4 min left)"),
                  (1, 3, "late (3-1 min left)"))}
MIN_BETS = 200  # a slice needs this many purchases on a half to be judged
MIN_WINDOWS = 50


def price_bucket(p: float) -> str:
    for lo, hi in zip(PRICE_EDGES, PRICE_EDGES[1:], strict=False):
        if lo <= p < hi:
            return f"{lo * 100:.0f}-{hi * 100:.0f}c"
    return f"{PRICE_EDGES[-2] * 100:.0f}-100c"


PRICE_LABELS = [f"{lo * 100:.0f}-{hi * 100:.0f}c"
                for lo, hi in zip(PRICE_EDGES, PRICE_EDGES[1:], strict=False)]


def group_of(p: float) -> str:
    return next(name for name, (lo, hi) in GROUPS.items() if lo <= p < hi or
                (hi == 1.0 and p >= lo))


def block_of(hour: int) -> str:
    return next(label for lo, hi, label in BLOCKS if lo <= hour < hi)


def phase_of(horizon: str, left: int) -> str:
    return next(label for lo, hi, label in PHASES[horizon] if lo <= left <= hi)


@dataclass(slots=True)
class Bet:
    half: str  # "explore" or "check"
    key: str  # the window (bets in one window aren't independent)
    horizon: str
    left: int  # minutes left when bought
    price: float
    pnl: float  # per contract, after the fee, held to settlement
    won: bool
    hour: int  # New York time
    weekday: int  # 0 = Monday, New York time


def build(data: Path, say: Callable[[str], None] = print,
          horizons: Sequence[str] = STUDY) -> tuple[list[Bet], dict]:
    days = days_with(data, "windows")
    if not days:
        return [], {"count": 0}
    explore_days, check_days = split_days(days)
    explore = set(explore_days)
    bets: list[Bet] = []
    for day in days:
        half = "explore" if day in explore else "check"
        count = 0
        for w in load_windows(data, day):
            if w.get("h") not in horizons or w.get("outcome") not in ("up", "down"):
                continue
            prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
            theta = w.get("fee") or 0.095
            for t in range(w["start"] + 60, w["end"], 60):
                up_price, down_price = prices.get(t - 60, (None, None))  # taken near moment t
                local = datetime.fromtimestamp(t, ET)
                left = (w["end"] - t) // 60
                for side, price in (("up", up_price), ("down", down_price)):
                    if price is None or not 0 < price < 1:
                        continue
                    won = w["outcome"] == side
                    cost = price + charged_fee(price, CONTRACTS, theta) / CONTRACTS
                    bets.append(Bet(half, w["slug"], w["h"], left, price,
                                    (1.0 if won else 0.0) - cost, won, local.hour,
                                    local.weekday()))
                    count += 1
        say(f"  {day}: {count:,} purchases")
    info = {"count": len(days), "first": str(days[0]), "last": str(days[-1]),
            "explore": [str(explore_days[0]), str(explore_days[-1])],
            "check": [str(check_days[0]), str(check_days[-1])] if check_days else None}
    return bets, info


class Cell:
    """Purchases in one slice: P&L a contract with two standard errors clustered by window."""

    __slots__ = ("pnl", "n", "won", "price")

    def __init__(self):
        self.pnl: dict[str, float] = defaultdict(float)
        self.n: dict[str, int] = defaultdict(int)
        self.won = 0
        self.price = 0.0

    def add(self, bet: Bet) -> None:
        self.pnl[bet.key] += bet.pnl
        self.n[bet.key] += 1
        self.won += bet.won
        self.price += bet.price

    def stats(self) -> dict | None:
        n = sum(self.n.values())
        if not n:
            return None
        mean = sum(self.pnl.values()) / n
        windows = len(self.n)
        se2 = None
        if windows > 1:
            resid = [self.pnl[k] - mean * self.n[k] for k in self.n]
            se2 = 2 * math.sqrt(sum(r * r for r in resid) * windows / (windows - 1)) / n
        return {"n": n, "windows": windows, "mean": mean, "se2": se2, "won": self.won / n,
                "price": self.price / n}


def role_of(price: float) -> str:
    """Which side was bought: the market's favourite or its underdog. A slice has to say, since
    buying both sides of a window always loses exactly the spread and the fees."""
    return "favourite" if price >= 0.5 else "underdog"


# The slices: name -> (the dimensions, a function from a bet to its labels)
TABLES: dict[str, tuple[list[str], Callable]] = {
    "left_role": (["minutes left", "side"], lambda b: (f"{b.left} min left",
                                                        role_of(b.price))),
    "price": (["price"], lambda b: (price_bucket(b.price),)),
    "hour_role": (["hour (New York)", "side"], lambda b: (f"{b.hour:02d}:00",
                                                           role_of(b.price))),
    "weekday_role": (["day of week", "side"], lambda b: (WEEKDAYS[b.weekday],
                                                          role_of(b.price))),
    "left_price": (["minutes left", "price"], lambda b: (f"{b.left} min left",
                                                          price_bucket(b.price))),
    "block_group": (["time of day", "price"], lambda b: (block_of(b.hour), group_of(b.price))),
    "weekday_group": (["day of week", "price"], lambda b: (WEEKDAYS[b.weekday],
                                                            group_of(b.price))),
    "block_phase_role": (["time of day", "part of the window", "side"],
                         lambda b: (block_of(b.hour), phase_of(b.horizon, b.left),
                                    role_of(b.price))),
}


def tables(bets: list[Bet], horizons: Sequence[str] = STUDY) -> dict:
    out: dict = {}
    for horizon in horizons:
        mine = [b for b in bets if b.horizon == horizon]
        cells: dict[tuple, dict[str, Cell]] = {}
        for name, (_, key_of) in TABLES.items():
            for b in mine:
                labels = (name, *key_of(b))
                halves = cells.setdefault(labels, {"explore": Cell(), "check": Cell(),
                                                   "all": Cell()})
                halves[b.half].add(b)
                halves["all"].add(b)
        out[horizon] = {name: {"dims": dims, "cells": []} for name, (dims, _) in TABLES.items()}
        for labels, halves in cells.items():
            out[horizon][labels[0]]["cells"].append({
                "labels": list(labels[1:]),
                **{half: c.stats() for half, c in halves.items()}})
        for name, table in out[horizon].items():
            table["cells"].sort(key=lambda c: _order(name, c["labels"]))
    return out


def _order(name: str, labels: list[str]) -> tuple:
    keys = []
    for label in labels:
        if label.endswith("min left"):
            keys.append(-int(label.split()[0]))
        elif label in PRICE_LABELS:
            keys.append(PRICE_LABELS.index(label))
        elif label in WEEKDAYS:
            keys.append(WEEKDAYS.index(label))
        elif any(label == b[2] for b in BLOCKS):
            keys.append([b[2] for b in BLOCKS].index(label))
        elif label in GROUPS:
            keys.append(list(GROUPS).index(label))
        elif label in ("favourite", "underdog"):
            keys.append(0 if label == "favourite" else 1)
        elif label.endswith(":00"):
            keys.append(int(label[:2]))
        elif any(label == ph[2] for phases in PHASES.values() for ph in phases):
            keys.append(next(i for phases in PHASES.values()
                             for i, ph in enumerate(phases) if ph[2] == label))
        else:
            keys.append(0)
    return tuple(keys)


def sure(s: dict | None) -> bool:
    """Positive beyond two standard errors, on enough purchases and windows to judge."""
    return bool(s and s["n"] >= MIN_BETS and s["windows"] >= MIN_WINDOWS and
                s["se2"] is not None and s["mean"] - s["se2"] > 0)


def judged(s: dict | None) -> bool:
    return bool(s and s["n"] >= MIN_BETS and s["windows"] >= MIN_WINDOWS)


def search(all_tables: dict) -> dict:
    """Every slice of every table: how many were surely positive on explore days, on check
    days, and on both; and the ones on both, as leads."""
    judged_n = sure_e = sure_c = 0
    leads = []
    for horizon, by_name in all_tables.items():
        for name, table in by_name.items():
            for c in table["cells"]:
                if not judged(c["explore"]):
                    continue
                judged_n += 1
                e, k = sure(c["explore"]), sure(c["check"])
                sure_e += e
                sure_c += k
                if e and k:
                    leads.append({"horizon": horizon, "table": name, "labels": c["labels"],
                                  "explore": c["explore"], "check": c["check"]})
    return {"slices": judged_n, "sure_explore": sure_e, "sure_check": sure_c,
            "sure_both": len(leads), "leads": leads,
            "by_chance": round(judged_n * 0.023, 1)}


# The last minute, from the trade tape

SECONDS = ((2, 10), (10, 20), (20, 30), (30, 45), (45, 60))
LAST_PRICES = (0.99, 0.98, 0.97, 0.95, 0.90, 0.80, 0.70, 0.60, 0.50)


def _seconds_label(lo: int, hi: int) -> str:
    return f"{lo}-{hi}s left"


def last_minute(data: Path, say: Callable[[str], None],
                horizons: Sequence[str] = STUDY) -> dict:
    """Each window's first trade at each price (either side, rounded to the cent) in each
    stretch of its last minute, held to settlement at that price plus the fee: by seconds left
    and price, and the 99c favourite in the last 30 s by time of day and day of week."""
    from polybtc import tape

    days = tape.tape_days(data)
    if not days:
        return {}
    explore = set(split_days(days)[0])
    cells: dict[tuple, dict[str, Cell]] = {}

    def add(labels: tuple, half: str, bet: Bet) -> None:
        halves = cells.setdefault(labels, {"explore": Cell(), "check": Cell(), "all": Cell()})
        halves[half].add(bet)
        halves["all"].add(bet)

    for day in days:
        half = "explore" if day in explore else "check"
        outcomes = tape.outcomes_for(data, [day])
        firsts: dict[tuple, Bet] = {}
        for pr in tape.read_tape(tape.tape_dir(data) / f"{day}.csv.gz"):
            if pr.horizon not in horizons:
                continue
            left = pr.end - pr.t
            if not 2 <= left < 60:
                continue
            w = outcomes.get(pr.key)
            if w is None:
                continue
            stretch = next((s for s in SECONDS if s[0] <= left < s[1]), None)
            for side, raw in (("up", pr.price), ("down", 1 - pr.price)):
                price = round(raw, 2)
                if price not in LAST_PRICES:
                    continue
                k = (pr.key, stretch, price)
                if k in firsts:
                    continue
                won = w["outcome"] == side
                cost = price + charged_fee(price, CONTRACTS, w.get("fee") or 0.095) / CONTRACTS
                local = datetime.fromtimestamp(pr.t, ET)
                firsts[k] = Bet(half, pr.key, pr.horizon, 0, price, (1.0 if won else 0.0) - cost,
                                won, local.hour, local.weekday())
        for (_, stretch, price), bet in firsts.items():
            add(("grid", bet.horizon, _seconds_label(*stretch), f"{price * 100:.0f}c"), half, bet)
            if price == 0.99 and stretch[1] <= 30:
                add(("late_block", bet.horizon, block_of(bet.hour)), half, bet)
                add(("late_weekday", bet.horizon, WEEKDAYS[bet.weekday]), half, bet)
        say(f"  tape {day}: last minutes read")
    out: dict = {"grid": [], "late_block": [], "late_weekday": []}
    for labels, halves in cells.items():
        out[labels[0]].append({"horizon": labels[1], "labels": list(labels[2:]),
                               **{h: c.stats() for h, c in halves.items()}})
    seconds_order = [_seconds_label(*s) for s in SECONDS]
    out["grid"].sort(key=lambda c: (c["horizon"] != "5m", -seconds_order.index(c["labels"][0]),
                                    -float(c["labels"][1][:-1])))
    blocks = [b[2] for b in BLOCKS]
    out["late_block"].sort(key=lambda c: (c["horizon"] != "5m", blocks.index(c["labels"][0])))
    out["late_weekday"].sort(key=lambda c: (c["horizon"] != "5m",
                                            WEEKDAYS.index(c["labels"][0])))
    return out


# The report


def analyze(data: Path, say: Callable[[str], None] = print, horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None)."""
    horizons = (horizon,) if horizon else STUDY
    bets, days = build(data, say, horizons)
    out: dict = {"kind": "timing", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds"),
                 "days": days, "bets": len(bets), "contracts": CONTRACTS,
                 "min_bets": MIN_BETS, "min_windows": MIN_WINDOWS,
                 "dims": {name: dims for name, (dims, _) in TABLES.items()}}
    if not bets:
        return out
    out["tables"] = tables(bets, horizons)
    out["search"] = search(out["tables"])
    out["last_minute"] = last_minute(data, say, horizons)
    return out


def _pm(s: dict | None) -> str:
    if not s:
        return "-"
    se = "" if s.get("se2") is None else f" ± {s['se2'] * 100:.2f}c"
    return f"{s['mean'] * 100:+.2f}c{se}"


def _row(c: dict, width: int = 34) -> str:
    label = " / ".join(c["labels"])
    a = c["all"]
    return (f"  {label:<{width}}{a['n'] if a else 0:>8,} {_pm(c['explore']):>18} "
            f"{_pm(c['check']):>18}  won {a['won'] if a else 0:>4.0%} at "
            f"{(a or {}).get('price', 0) * 100:>4.1f}c")


def render(s: dict) -> str:
    out = ["When does buying pay? Every purchase in the history, sliced", ""]
    d = s["days"]
    if not d.get("count"):
        return "\n".join(out + ["No history yet: uv run polybtc-history"])
    out.append(f"Days: {d['count']}, {d['first']} to {d['last']} (explore {d['explore'][0]} to "
               f"{d['explore'][1]}" + (f", check {d['check'][0]} to {d['check'][1]})"
                                      if d["check"] else ")"))
    out.append(f"Purchases: {s['bets']:,} (each whole minute of each window, either side, at the "
               f"price on offer, after the fee, held to settlement)")
    sr = s["search"]
    out.append(f"Slices judged: {sr['slices']}. Surely positive (beyond two errors, "
               f"{s['min_bets']}+ purchases, {s['min_windows']}+ windows): {sr['sure_explore']} "
               f"on explore days, {sr['sure_check']} on check days, {sr['sure_both']} on both "
               f"(about {sr['by_chance']} a half would by chance alone)")
    for lead in sr["leads"]:
        out.append(f"  lead: {lead['horizon']} {' / '.join(lead['labels'])}: explore "
                   f"{_pm(lead['explore'])}, check {_pm(lead['check'])}")
    names = {"left_role": "When in the window", "price": "Price paid",
             "hour_role": "Hour of day (New York)", "weekday_role": "Day of week",
             "left_price": "Minutes left x price", "block_group": "Time of day x price",
             "weekday_group": "Day of week x price",
             "block_phase_role": "Time of day x part of the window"}
    for horizon, by_name in s["tables"].items():
        for name, title in names.items():
            out.append("")
            out.append(f"{horizon} windows, {title}: per contract   {'explore':>14} "
                       f"{'check':>18}")
            for c in by_name[name]["cells"]:
                out.append(_row(c))
    lm = s.get("last_minute") or {}
    if lm.get("grid"):
        out.append("")
        out.append("The last minute (trade tape: each window's first trade at that price in "
                   "that stretch; an upper bound, since it may not have been offered)")
        for c in lm["grid"]:
            out.append(f"  {c['horizon']:<4}" + _row(c, 30))
        out.append("")
        out.append("The 99c favourite in the last 30 s, by time of day and day of week")
        for c in lm["late_block"] + lm["late_weekday"]:
            out.append(f"  {c['horizon']:<4}" + _row(c, 30))
    return "\n".join(out)


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "timing", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data"))
    add_length_arg(parser)
    args = parser.parse_args(argv)
    run_reports(args.data, lengths(args.length), analyze, render, "timing",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
