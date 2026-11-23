"""polybtc-tape: Polymarket US's public trade tape for the BTC windows, and what it says.

Polymarket US publishes every trade on the exchange, one file a trading day (Time & Sales:
www.polymarketexchange.com/time-and-sales.html, docs.polymarket.us/faqs/execution-tape.md):
the time to the nanosecond, the market, the price and the quantity. A file covers a trading day
from 5 pm New York time, and BTC's windows are 40% of it (about 2 million trades a day).

The tape doesn't say which side crossed the spread (the taker). It's guessed (`SideGuesser`):
prints of one order share a time, and an order whose prints climb was a buyer, one whose prints
fall a seller; otherwise the tick rule (a price above the market's last one was a buyer). On
444,000 trades from Polymarket's live stream, which do carry the side, that was right for 79%
of orders and 84% of contracts. The report checks it again on every recorded day.

Minute prices (history.py) can't see a window's last minute in any detail. The tape can:
- late favourites: each window's first trade with the favourite at 99c (98, 97, 95) in its last
  N seconds, and how often the favourite then won. Prices stop at 99c, so a favourite whose
  real chance is 99.9% still costs at most 99c, and the taker fee there is about 0.1c. This
  doesn't depend on who started the trade. Judged on explore days, confirmed on check days.
- whether the favourite could be bought there: that needs the live ask, which the tape doesn't
  have. The recorder's quotes.jsonl does, second by second (`recorded_asks`). Guessed sides
  can't stand in for it: in the last seconds most trades at 99c are sales into a 99c bid, which
  the tick rule reads as purchases (on recorded stream trades, guessing found a buyable
  favourite in 70 windows' last 10 s, and the true sides in 3).
- long shots (a side at 5c or less): how often they won against what they cost, by time left
- the real makers: what the resting side made per contract, by time left (guessed sides)

    uv run polybtc-tape download   fetch the days not saved yet (the hourly history job does
                                   this too)
    uv run polybtc-tape            the report: data/reports/tape-DATE.txt, tape-latest.json
                                   (the app's Research page)

Saved: data/history/tape/DAY.csv.gz, DAY the file's trading day, one row per trade:
    t (unix seconds), horizon, window start (unix seconds), price of Up, quantity, side
where side is the guessed taker's: "b" bought Up, "s" sold Up, "" unknown. A file that exists
is complete (written to a temporary name, then renamed).
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from polybtc.fees import charged_fee
from polybtc.history import history_dir, load_windows, read_rows
from polybtc.split import add_length_arg, lengths, run_reports
from polybtc.windows import HORIZONS

SITE = "https://www.polymarketexchange.com"
MANIFEST = "/files/time-and-sales/manifest.json"
FILES = "/files/time-and-sales/"
SINCE = date(2026, 10, 19)  # the first day with BTC's 15-minute windows on Polymarket US
KEEP = ("5m", "15m", "1h")
PREFIX = "cpc-btc-updown-"
STUDY = ("5m", "15m")  # the windows the report studies


def tape_dir(data: Path) -> Path:
    return history_dir(data) / "tape"


# Reading the published files


_bases: dict[str, float] = {}


def parse_time(s: str) -> float:
    """'2026-11-16T17:00:00.090557745-05:00' -> unix seconds. Python's parser stops at
    microseconds, and a day has ~86,000 distinct seconds, so each second is parsed once."""
    head, zone = s[:19], s[-6:]
    key = head + zone
    base = _bases.get(key)
    if base is None:
        if len(_bases) > 200_000:
            _bases.clear()
        base = _bases[key] = datetime.fromisoformat(key).timestamp()
    frac = s[19:-6]
    return base + float("0" + frac) if frac.startswith(".") else base


def window_of(slug: str) -> tuple[str, int] | None:
    """(horizon, start) from 'cpc-btc-updown-5m-2026-11-16-2200z'."""
    if not slug.startswith(PREFIX):
        return None
    rest = slug[len(PREFIX):]
    horizon, _, stamp = rest.partition("-")
    if horizon not in KEEP or len(stamp) != 16:
        return None
    try:
        start = datetime.strptime(stamp, "%Y-%m-%d-%H%Mz").replace(tzinfo=UTC)
    except ValueError:
        return None
    return horizon, int(start.timestamp())


@dataclass(slots=True)
class Print:
    t: float
    horizon: str
    start: int
    price: float  # of Up
    qty: float
    side: str  # the taker's guessed side: "b" bought Up, "s" sold Up, "" unknown

    @property
    def end(self) -> int:
        return self.start + HORIZONS[self.horizon]

    @property
    def key(self) -> str:
        return f"{self.horizon}-{self.start}"


class SideGuesser:
    """Guesses the taker's side of each print, fed in time order. Prints of one taker order
    share a market and a time, so they're held until the order is complete."""

    def __init__(self):
        self.last: dict[str, tuple[float, str]] = {}  # market -> (last price, last side)
        self.group: list = []
        self.group_key: tuple | None = None

    def feed(self, market: str, stamp, price: float, item) -> list[tuple[object, str]]:
        """Add one print; returns (item, side) for the prints of any order now complete."""
        out = []
        if self.group and (market, stamp) != self.group_key:
            out = self.flush()
        self.group_key = (market, stamp)
        self.group.append((item, price))
        return out

    def flush(self) -> list[tuple[object, str]]:
        if not self.group:
            return []
        market = self.group_key[0]
        prices = [p for _, p in self.group]
        sweep = "b" if prices[-1] > prices[0] else "s" if prices[-1] < prices[0] else ""
        last_price, last_side = self.last.get(market, (None, ""))
        tick = "" if last_price is None else "b" if prices[0] > last_price else \
            "s" if prices[0] < last_price else last_side
        side = sweep or tick
        self.last[market] = (prices[-1], side or last_side)
        out = [(item, side) for item, _ in self.group]
        self.group = []
        return out


def _qty(text: str) -> str:
    return text.rstrip("0").rstrip(".") if "." in text else text


def filter_lines(lines: Iterable[str]) -> Iterator[str]:
    """The published CSV's lines -> our rows, BTC windows only, each with its guessed side."""
    guesser = SideGuesser()
    for line in lines:
        if PREFIX not in line:
            continue
        parts = line.rstrip("\r\n").split(",")
        if len(parts) != 4:
            continue
        stamp, slug, price, qty = parts
        found = window_of(slug)
        if found is None:
            continue
        try:
            p, t = float(price), parse_time(stamp)
        except ValueError:
            continue
        row = (f"{t:.3f}", found[0], str(found[1]), price, _qty(qty))
        for done, side in guesser.feed(slug, stamp, p, row):
            yield ",".join((*done, side)) + "\n"
    for done, side in guesser.flush():
        yield ",".join((*done, side)) + "\n"


def read_tape(path: Path) -> Iterator[Print]:
    with gzip.open(path, "rt") as f:
        for line in f:
            t, horizon, start, price, qty, side = line.rstrip("\n").split(",")
            yield Print(float(t), horizon, int(start), float(price), float(qty), side)


def tape_days(data: Path) -> list[date]:
    folder = tape_dir(data)
    if not folder.exists():
        return []
    return sorted(date.fromisoformat(p.name[:10]) for p in folder.glob("????-??-??.csv.gz"))


# Downloading


class TapeClient:
    def __init__(self, http: httpx.Client | None = None):
        self.http = http or httpx.Client(base_url=SITE, timeout=httpx.Timeout(60.0, read=120.0),
                                         headers={"User-Agent": "polybtc/0.1"},
                                         follow_redirects=True)

    def manifest(self) -> dict[date, dict]:
        """The published days: trading day -> {"filename", "size", "eTag", ...}."""
        response = self.http.get(MANIFEST)
        response.raise_for_status()
        out = {}
        for f in response.json().get("files", []):
            name = f.get("filename", "")
            try:
                day = datetime.strptime(name[:8], "%Y%m%d").date()
            except ValueError:
                continue
            out[day] = f
        return out

    def lines(self, filename: str) -> Iterator[str]:
        with self.http.stream("GET", FILES + filename) as response:
            response.raise_for_status()
            yield from response.iter_lines()

    def close(self) -> None:
        self.http.close()


def save_day(client: TapeClient, data: Path, day: date, filename: str) -> int:
    """Download one day's file and save its BTC rows. Returns how many."""
    folder = tape_dir(data)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.csv.gz"
    tmp = path.with_suffix(".tmp")
    count = 0
    with gzip.open(tmp, "wt", compresslevel=6) as out:
        for row in filter_lines(client.lines(filename)):
            out.write(row)
            count += 1
    os.replace(tmp, path)
    return count


def _seen(data: Path) -> dict[str, str]:
    path = tape_dir(data) / "index.json"
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def update(data: Path, client: TapeClient | None = None, since: date = SINCE,
           say: Callable[[str], None] = print, limit: int | None = None) -> int:
    """Fetch every published day since `since` not saved yet (or republished since). Returns
    days fetched. A day that fails is reported and left for the next run. Holds
    data/.tape.lock, so the hourly job and a download by hand don't write the same file."""
    from polybtc.locking import AlreadyRunning, hold

    try:
        held = hold(data / ".tape.lock")
    except AlreadyRunning:
        say("tape: already downloading elsewhere")
        return 0
    try:
        return _update(data, client, since, say, limit)
    finally:
        held.close()


def _update(data: Path, client: TapeClient | None, since: date,
            say: Callable[[str], None], limit: int | None) -> int:
    own = client is None
    client = client or TapeClient()
    fetched = 0
    try:
        try:
            published = client.manifest()
        except (httpx.HTTPError, ValueError) as e:
            say(f"tape: couldn't read the list of files: {e!r}"[:300])
            return 0
        seen = _seen(data)
        for day in sorted(d for d in published if d >= since):
            f = published[day]
            path = tape_dir(data) / f"{day}.csv.gz"
            if path.exists() and seen.get(str(day)) == f.get("eTag"):
                continue
            if limit is not None and fetched >= limit:
                break
            try:
                count = save_day(client, data, day, f["filename"])
            except (httpx.HTTPError, OSError) as e:
                say(f"tape {day}  failed, will retry next run: {e!r}"[:300])
                continue
            seen[str(day)] = f.get("eTag", "")
            (tape_dir(data) / "index.json").write_text(json.dumps(seen, indent=0))
            fetched += 1
            say(f"tape {day}  {count:,} BTC trades")
    finally:
        if own:
            client.close()
    return fetched


# The report

LEFTS = (10, 30, 60, 120)  # seconds left in the window
PRICES = (0.99, 0.98, 0.97, 0.95)  # the favourite's price
MIN_LEFT = 2  # seconds: closer to the end than this, an order couldn't arrive in time
CONTRACTS = 10  # per order, for the fee's rounding
BUCKETS = [(0, 10), (10, 30), (30, 60), (60, 120), (120, 300), (300, 901)]
ENOUGH = 100  # check-day windows before a result is more than a first look


def outcomes_for(data: Path, days: Iterable[date]) -> dict[str, dict]:
    """Settled windows, keyed "h-start", from history and the recorder."""
    out: dict[str, dict] = {}
    for day in days:
        for d in (day - timedelta(days=1), day, day + timedelta(days=1)):
            rows = load_windows(data, d)
            recorded = data / str(d) / "windows.jsonl"
            if recorded.exists():
                rows = rows + read_rows(recorded)
            for w in rows:
                if w.get("outcome") and w.get("to_beat") is not None:
                    out[f"{w['h']}-{w['start']}"] = w
    return out


def _bucket(left: float) -> str | None:
    for lo, hi in BUCKETS:
        if lo <= left < hi:
            return f"{lo}-{min(hi, 900)}s"
    return None


class Totals:
    """Per-window sums for a contract-weighted mean with errors clustered by window."""

    def __init__(self):
        self.qty: dict[str, float] = defaultdict(float)
        self.pnl: dict[str, float] = defaultdict(float)
        self.won: dict[str, float] = defaultdict(float)
        self.price: dict[str, float] = defaultdict(float)

    def add(self, key: str, qty: float, pnl: float, won: float = 0.0, price: float = 0.0):
        self.qty[key] += qty
        self.pnl[key] += qty * pnl
        self.won[key] += qty * won
        self.price[key] += qty * price

    def stats(self) -> dict | None:
        qty = sum(self.qty.values())
        if qty <= 0:
            return None
        mean = sum(self.pnl.values()) / qty
        n = len(self.qty)
        se2 = None
        if n > 1:
            resid = [self.pnl[k] - mean * self.qty[k] for k in self.qty]
            se2 = 2 * (sum(r * r for r in resid) * n / (n - 1)) ** 0.5 / qty
        return {"contracts": qty, "windows": n, "mean": mean, "se2": se2,
                "won": sum(self.won.values()) / qty, "price": sum(self.price.values()) / qty,
                "per_window": qty / n}


def bet_stats(bets: list[tuple[str, float, float]]) -> dict | None:
    """One bet a window: (window, cost per contract with the fee, payout). Count, share won,
    average cost, mean P&L a contract with two standard errors, total, and losses."""
    if not bets:
        return None
    n = len(bets)
    pnls = [pay - cost for _, cost, pay in bets]
    mean = sum(pnls) / n
    sd = (sum((x - mean) ** 2 for x in pnls) / (n - 1)) ** 0.5 if n > 1 else 0.0
    return {"n": n, "won": sum(pay > 0 for _, _, pay in bets) / n,
            "cost": sum(c for _, c, _ in bets) / n, "mean": mean,
            "se2": 2 * sd / n ** 0.5 if n > 1 else None, "total": sum(pnls),
            "losses": sum(pay == 0 for _, _, pay in bets)}


def favourite(price_up: float) -> tuple[str, float]:
    """The side the market favours, and its price, from a price of Up."""
    return ("up", round(price_up, 2)) if price_up >= 0.5 else ("down", round(1 - price_up, 2))


def _cost(price: float, window: dict) -> float:
    """What buying the favourite costs a contract, with the taker fee as charged on an order of
    CONTRACTS (about 0.1c at 99c)."""
    return price + charged_fee(price, CONTRACTS, window.get("fee") or 0.095) / CONTRACTS


class Marks:
    """Each window's first trade at each favourite price in its last N seconds: the market then
    gave the favourite that chance. Who started the trade doesn't matter here. `found`:
    (seconds, price) -> window -> (cost a contract to buy there, payout, horizon)."""

    def __init__(self, outcomes: dict[str, dict]):
        self.outcomes = outcomes
        self.found: dict[tuple[int, float], dict[str, tuple]] = defaultdict(dict)

    def add(self, pr: Print) -> None:
        if pr.horizon not in STUDY:
            return
        left = pr.end - pr.t
        if not MIN_LEFT <= left <= LEFTS[-1]:
            return
        side, price = favourite(pr.price)
        if price not in PRICES:
            return
        w = self.outcomes.get(pr.key)
        if w is None:
            return
        for n in LEFTS:
            if left <= n and pr.key not in self.found[(n, price)]:
                self.found[(n, price)][pr.key] = (_cost(price, w),
                                                  1.0 if w["outcome"] == side else 0.0,
                                                  pr.horizon)


def tally_one(pr: Print, outcomes: dict[str, dict], longshots: dict, makers: dict) -> None:
    """Long shots (whoever bought them) and makers (by the guessed side), by window length and
    time left, into the given dicts."""
    if pr.horizon not in STUDY:
        return
    w = outcomes.get(pr.key)
    if w is None:
        return
    bucket = _bucket(pr.end - pr.t)
    if bucket is None:
        return
    up = 1.0 if w["outcome"] == "up" else 0.0
    if pr.price <= 0.05 or pr.price >= 0.95:
        price, won = (pr.price, up) if pr.price <= 0.05 else (round(1 - pr.price, 4), 1 - up)
        longshots.setdefault((pr.horizon, bucket), Totals()).add(
            pr.key, pr.qty, won - price, won, price)
    if pr.side:  # the maker took the other side of the taker's
        maker = (pr.price - up) if pr.side == "b" else (up - pr.price)
        makers.setdefault((pr.horizon, bucket), Totals()).add(pr.key, pr.qty, maker)


TRUE_SIDE = {"ORDER_SIDE_BUY": "b", "ORDER_SIDE_SELL": "s"}


def stream_trades(data: Path) -> Iterator[tuple[dict, str, bool]]:
    """The trades the recorder saved from Polymarket's live stream, which carry the taker's
    true side, each with the side guessed as for the tape, and whether it's the first print of
    its order: (row, guessed side, first)."""
    for path in sorted(data.glob("????-??-??/trades.jsonl")):
        rows = sorted(read_rows(path), key=lambda r: (r.get("time", ""), r["t"]))
        guesser = SideGuesser()
        previous = None
        for r in rows:
            first = (r["slug"], r.get("time")) != previous
            previous = (r["slug"], r.get("time"))
            for (row, was_first), side in guesser.feed(r["slug"], r.get("time"), r["price"],
                                                       (r, first)):
                yield row, side, was_first
        for (row, was_first), side in guesser.flush():
            yield row, side, was_first


def check_sides(data: Path) -> dict | None:
    """The guessed sides against the true ones, on the recorder's stream trades."""
    orders = right = 0
    qty = qty_right = 0.0
    for r, side, first in stream_trades(data):
        truth = TRUE_SIDE.get(r.get("taker_side"))
        if not truth or not side:
            continue
        if first:
            orders += 1
            right += side == truth
        qty += r["qty"]
        qty_right += r["qty"] * (side == truth)
    if not orders:
        return None
    return {"orders": orders, "orders_right": right / orders, "contracts_right": qty_right / qty}


def recorded_asks(data: Path, horizons: Iterable[str] = STUDY) -> dict:
    """Could the favourite be bought? On the days the recorder saved Polymarket's live best bid
    and ask each second (quotes.jsonl), each window's first second in its last N seconds when
    `strategy.decide_late` would have bought the favourite at each price (the rule the
    `paper-late` account trades live), and how that turned out."""
    from polybtc.strategy import LateRules, decide_late

    grid = {(n, price): LateRules(min_price=price, max_price=price, max_left=n,
                                  min_left=MIN_LEFT, contracts=CONTRACTS)
            for n in LEFTS for price in PRICES}
    found: dict[tuple[int, float], dict[str, tuple]] = defaultdict(dict)
    windows = 0
    for folder in sorted(data.glob("????-??-??")):
        path = folder / "quotes.jsonl"
        if not path.exists():
            continue
        day = date.fromisoformat(folder.name)
        outcomes = outcomes_for(data, [day])
        quotes: dict[str, list] = defaultdict(list)
        for r in read_rows(path):
            quotes[r["slug"]].append((r["t"], r.get("bid"), r.get("ask")))
        for slug, rows in quotes.items():
            found_window = window_of(slug)
            if found_window is None or found_window[0] not in horizons:
                continue
            horizon, start = found_window
            w = outcomes.get(f"{horizon}-{start}")
            end = start + HORIZONS[horizon]
            if w is None or rows[-1][0] < end - LEFTS[-1]:
                continue  # unsettled, or not watched near its end
            windows += 1
            theta = w.get("fee") or 0.095
            times = [r[0] for r in rows]
            i = 0
            for second in range(end - LEFTS[-1], end - MIN_LEFT + 1):
                while i + 1 < len(times) and times[i + 1] <= second + 0.999:
                    i += 1
                if times[i] > second + 0.999:
                    continue
                _, bid, ask = rows[i]
                for key, rules in grid.items():
                    if slug in found[key]:
                        continue
                    d = decide_late(bid, ask, theta, rules, end - second)
                    if d is not None:
                        found[key][slug] = (_cost(d.price, w),
                                            1.0 if w["outcome"] == d.side else 0.0, horizon)
    rows_out = []
    for n in LEFTS:
        for price in PRICES:
            bets = found.get((n, price), {})
            stats = bet_stats([(k, c, p) for k, (c, p, _) in bets.items()])
            rows_out.append({"left": n, "price": price, "stats": stats,
                             "share": len(bets) / windows if windows else None})
    return {"windows": windows, "rows": rows_out}


TAPE_WIN_RATE = 0.9966  # a 99c favourite in the last 30 s on a month of the tape (LateRules.chance)


def _tail(n: int, k: int, p: float) -> float:
    """The chance of k or more losses in n windows if each loses with chance p."""
    from math import comb

    return sum(comb(n, j) * p ** j * (1 - p) ** (n - j) for j in range(k, n + 1))


def late_capacity(data: Path, horizons: Iterable[str] = STUDY) -> dict:
    """How much of the late favourite was really for sale, and how it turned out. From the
    recorder's order books (books.jsonl, from the live stream, at most one a second): in each
    window watched through its end, the first book in the last 45 s where the paper account's
    rule (`strategy.decide_late`, LATE_RULES) would buy, the contracts offered at that price
    then, and what buying all of them made: held to settlement, and with the account's stop
    (`strategy.late_exit`, sold at the bid on a later book). Also: whether the favourite lost
    more often than the tape's win rate says, since an offer at 99c this late may come from
    someone who sees the price about to turn."""
    from polybtc.fees import taker_fee
    from polybtc.strategy import LATE_RULES, decide_late, late_exit

    rules = LATE_RULES
    bets = []
    watched = 0
    first_t, last_t = None, None
    for folder in sorted(data.glob("????-??-??")):
        path = folder / "books.jsonl"
        if not path.exists():
            continue
        outcomes = outcomes_for(data, [date.fromisoformat(folder.name)])
        books: dict[str, list] = defaultdict(list)
        times = []  # when any book was saved: was the recorder running then?
        for r in read_rows(path):
            books[r["slug"]].append(r)
            times.append(r["t"])
        if not times:
            continue
        times.sort()
        first_t = times[0] if first_t is None else min(first_t, times[0])
        last_t = times[-1] if last_t is None else max(last_t, times[-1])
        for slug, rows in books.items():
            found_window = window_of(slug)
            if found_window is None or found_window[0] not in horizons:
                continue
            horizon, start = found_window
            w = outcomes.get(f"{horizon}-{start}")
            end = start + HORIZONS[horizon]
            i = bisect_left(times, end - 10)  # a book saved in its last 10 s, any window's
            if w is None or rows[0]["t"] > end - rules.max_left or i == len(times) or \
                    times[i] > end:
                continue  # unsettled, or not watched through its last 45 s
            watched += 1
            theta = w.get("fee") or 0.095
            bought = None
            for r in rows:
                left = end - r["t"]
                bid = r["bids"][0][0] if r["bids"] else None
                ask = r["asks"][0][0] if r["asks"] else None
                if bought is None:
                    d = decide_late(bid, ask, theta, rules, left)
                    if d is None:
                        continue
                    if d.side == "up":
                        size = sum(q for p, q in r["asks"] if abs(p - d.price) < 1e-9)
                    else:
                        size = sum(q for p, q in r["bids"] if abs(1 - p - d.price) < 1e-9)
                    bought = {"side": d.side, "price": d.price, "size": size, "left": left,
                              "stop": None}
                elif left > 0 and bought["stop"] is None:
                    price = late_exit(bought["side"], bid, ask, rules)
                    if price is not None:
                        bought["stop"] = price
                        break
            if bought is None:
                continue
            won = w["outcome"] == bought["side"]
            fee = taker_fee(bought["price"], theta=theta)  # a contract, on a large order
            held = (1.0 if won else 0.0) - bought["price"] - fee
            stop = bought["stop"]
            stopped = held if stop is None else stop - taker_fee(stop, theta=theta) - \
                bought["price"] - fee
            bets.append({"slug": slug, "h": horizon, "won": won, "held": held,
                         "stopped": stopped, **bought})
    out: dict = {"windows": watched, "rules": {"price": rules.min_price,
                                               "max_left": rules.max_left,
                                               "stop": rules.stop},
                 "tape_win_rate": TAPE_WIN_RATE, "bets": len(bets)}
    if not bets or first_t is None:
        return out
    hours = (last_t - first_t) / 3600
    n = len(bets)
    losses = sum(not b["won"] for b in bets)
    sizes = sorted(b["size"] for b in bets)
    total = sum(sizes)

    def per_contract(key: str) -> dict:
        weighted = sum(b[key] * b["size"] for b in bets) / total
        flat = [b[key] for b in bets]
        mean = sum(flat) / n
        sd = (sum((x - mean) ** 2 for x in flat) / (n - 1)) ** 0.5 if n > 1 else 0.0
        return {"mean": mean, "se2": 2 * sd / n ** 0.5 if n > 1 else None,
                "by_size": weighted, "dollars": sum(b[key] * b["size"] for b in bets),
                "per_day": sum(b[key] * b["size"] for b in bets) / hours * 24}

    expected = n * (1 - TAPE_WIN_RATE)
    out.update({
        "hours": hours, "share": n / watched, "per_day": n / hours * 24,
        "size": {"median": sizes[n // 2], "mean": total / n, "max": sizes[-1],
                 "per_day": total / hours * 24},
        "won": n - losses, "losses": losses, "stops": sum(b["stop"] is not None for b in bets),
        "expected_losses": expected,
        "chance_this_many": _tail(n, losses, 1 - TAPE_WIN_RATE) if losses else 1.0,
        "held": per_contract("held"), "stopped": per_contract("stopped"),
        "if_tape": total / hours * 24 * (TAPE_WIN_RATE - rules.min_price),
        "lost": [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items()}
                 for b in bets if not b["won"]],
    })
    return out


def analyze(data: Path, say: Callable[[str], None] = print, horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None)."""
    from polybtc.calibrate import split_days

    horizons = (horizon,) if horizon else STUDY
    days = tape_days(data)
    out: dict = {"kind": "tape", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds"),
                 "days": {"count": len(days)}, "enough": ENOUGH, "marks": [], "longshots": [],
                 "makers": [], "sides": check_sides(data),
                 "asks": recorded_asks(data, horizons),
                 "capacity": late_capacity(data, horizons),
                 "contracts": CONTRACTS, "min_left": MIN_LEFT}
    if not days:
        return out
    explore_days, check_days = split_days(days)
    explore = {str(d) for d in explore_days}
    out["days"].update({"first": str(days[0]), "last": str(days[-1]),
                        "explore": [str(explore_days[0]), str(explore_days[-1])],
                        "check": [str(check_days[0]), str(check_days[-1])] if check_days
                        else None})
    bets: dict[tuple[int, float], list] = defaultdict(list)
    longshots: dict = {}
    makers: dict = {}
    trades = 0
    windows: set[str] = set()
    for day in days:
        outcomes = outcomes_for(data, [day])
        marks = Marks(outcomes)
        count = 0
        for pr in read_tape(tape_dir(data) / f"{day}.csv.gz"):
            if pr.horizon not in horizons:
                continue
            count += 1
            if pr.key in outcomes:
                windows.add(pr.key)
            marks.add(pr)
            tally_one(pr, outcomes, longshots, makers)
        trades += count
        for grid, found in marks.found.items():
            bets[grid] += [(str(day), key, *bet) for key, bet in found.items()]
        say(f"  {day}: {count:,} trades")
    out["trades"], out["windows"] = trades, len(windows)
    for n in LEFTS:
        for price in PRICES:
            rows = bets.get((n, price), [])
            fee = charged_fee(price, CONTRACTS) / CONTRACTS
            out["marks"].append({
                "left": n, "price": price, "break_even": 1 - price - fee,
                "explore": bet_stats([(k, c, p) for d, k, c, p, _ in rows if d in explore]),
                "check": bet_stats([(k, c, p) for d, k, c, p, _ in rows if d not in explore]),
                "all": bet_stats([(k, c, p) for d, k, c, p, _ in rows]),
                "by_horizon": {h: bet_stats([(k, c, p) for d, k, c, p, hh in rows if hh == h])
                               for h in horizons}})
    chosen = [r for r in out["marks"] if r["explore"] and r["explore"]["n"] >= ENOUGH]
    if chosen:  # the surest on explore days: its result less two standard errors
        best = max(chosen, key=lambda r: r["explore"]["mean"] - (r["explore"]["se2"] or 0))
        out["best"] = {"left": best["left"], "price": best["price"]}
    order = {f"{lo}-{min(hi, 900)}s": i for i, (lo, hi) in enumerate(BUCKETS)}
    for (h, bucket), totals in sorted(longshots.items(), key=lambda x: (x[0][0] != "5m",
                                                                          order[x[0][1]])):
        if (st := totals.stats()) is not None:
            out["longshots"].append({"h": h, "bucket": bucket, **st})
    for (h, bucket), totals in sorted(makers.items(), key=lambda x: (x[0][0] != "5m",
                                                                      order[x[0][1]])):
        if (st := totals.stats()) is not None:
            out["makers"].append({"h": h, "bucket": bucket, **st})
    return out


def _c(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x * 100:+.{digits}f}c"


def _pm(s: dict | None) -> str:
    if not s:
        return "-"
    return _c(s["mean"]) + ("" if s.get("se2") is None else f" ± {s['se2'] * 100:.2f}c")


def _verdict(r: dict, enough: int) -> str:
    c = r["check"]
    if not c or c["n"] < enough:
        return "too few check windows"
    if c["mean"] - (c["se2"] or 0) > 0:
        return "held on check days, beyond the noise"
    return "positive, within the noise" if c["mean"] > 0 else "lost on check days"


def render(s: dict) -> str:
    out = ["The trade tape: every Polymarket US trade on BTC's Up or Down windows", ""]
    d = s["days"]
    if not d["count"]:
        return "\n".join(out + ["No tape saved yet: uv run polybtc-tape download"])
    out.append(f"Days: {d['count']}, {d['first']} to {d['last']} (explore {d['explore'][0]} to "
               f"{d['explore'][1]}" + (f", check {d['check'][0]} to {d['check'][1]})"
                                      if d["check"] else ")"))
    out.append(f"Trades: {s['trades']:,} in {s['windows']:,} settled windows")
    out.append("")
    out.append("1. Late favourites: each window's first trade with the favourite at this price in "
               "its last N seconds. Buying there")
    out.append(f"   ({s['contracts']} contracts, with the fee) made per contract, held to "
               "settlement. Whoever started the trade doesn't matter.")
    out.append(f"  {'':<20}{'explore':>30}{'check':>30}   {'needs losses under':>18}")
    for r in s["marks"]:
        cell = lambda st: (f"{st['n']:>5,} lost {st['losses']:>3} {_pm(st):>16}"  # noqa: E731
                           if st else f"{'-':>28}")
        out.append(f"  last {r['left']:>3} s at {r['price'] * 100:.0f}c   {cell(r['explore']):>30}"
                   f"{cell(r['check']):>30}   {r['break_even']:>17.2%}")
    best = s.get("best")
    if best:
        r = next(x for x in s["marks"] if x["left"] == best["left"] and
                 x["price"] == best["price"])
        out.append(f"  Surest on explore days (result less two errors): the last {r['left']} s at "
                   f"{r['price'] * 100:.0f}c, "
                   f"{_pm(r['explore'])}; on check days {_pm(r['check'])} "
                   f"({_verdict(r, s['enough'])})")
    asks = s.get("asks") or {}
    if asks.get("windows"):
        out.append("")
        out.append(f"2. Could you buy it? The favourite's ask on recorded days "
                   f"({asks['windows']} windows watched to the end): the first second in the "
                   "last N seconds with an ask at that price")
        for r in asks["rows"]:
            st = r["stats"]
            if st:
                result = f"{_c(st['mean'])} (no losses yet)" if not st["losses"] else _pm(st)
                out.append(f"  last {r['left']:>3} s at {r['price'] * 100:.0f}c: in {st['n']:>4} "
                           f"windows ({r['share']:.0%}), lost {st['losses']}, {result}")
            else:
                out.append(f"  last {r['left']:>3} s at {r['price'] * 100:.0f}c: never offered")
    cap = s.get("capacity") or {}
    if cap.get("bets"):
        out.append("")
        price, max_left, size = cap["rules"]["price"], cap["rules"]["max_left"], cap["size"]
        out.append(f"   How much was for sale (recorded order books, {cap['windows']} windows "
                   f"watched through the end, {cap['hours']:.0f} hours): the favourite was "
                   f"offered at {price * 100:.0f}c in the last {max_left} s in {cap['bets']} "
                   f"windows ({cap['share']:.0%}, about {cap['per_day']:.0f} a day), "
                   f"{size['median']:,.0f} contracts at a time (median; mean {size['mean']:,.0f}).")
        out.append(f"   It won {cap['won']} of {cap['bets']}. At the tape's win rate "
                   f"({cap['tape_win_rate']:.2%}) about {cap['expected_losses']:.1f} losses were "
                   f"expected; {cap['losses']} or more happen by luck "
                   f"{cap['chance_this_many']:.1%} of the time.")
        for key, label in (("held", "held to settlement"),
                           ("stopped", f"with the {cap['rules']['stop'] * 100:.0f}c stop")):
            st = cap[key]
            usd = lambda x: f"{'-' if x < 0 else '+'}${abs(x):,.0f}"  # noqa: E731
            out.append(f"   Buying everything offered, {label}: {_c(st['by_size'])} a contract, "
                       f"{usd(st['dollars'])} in all, {usd(st['per_day'])} a day "
                       f"(per window: {_c(st['mean'])} +- {(st['se2'] or 0) * 100:.2f}c)")
        out.append(f"   If the tape's win rate held: ${cap['if_tape']:,.0f} a day.")
    out.append("")
    out.append("3. Long shots (a side at 5c or less): what buying them made per contract")
    out.append(f"  {'':4}{'time left':>10}{'contracts':>14}{'windows':>9}{'won':>8}{'price':>8}"
               "   long-shot buyer made")
    for r in s["longshots"]:
        out.append(f"  {r['h']:<4}{r['bucket']:>10}{r['contracts']:>14,.0f}{r['windows']:>9,}"
                   f"{r['won']:>8.2%}{r['price'] * 100:>7.2f}c   {_pm(r)}")
    out.append("")
    out.append("4. The real makers, by time left (who was resting is guessed from the price moves, "
               "so this leans toward zero)")
    for r in s["makers"]:
        out.append(f"  {r['h']:<4}{r['bucket']:>10}{r['contracts']:>14,.0f}{r['windows']:>9,}"
                   f"   {_pm(r)}")
    sides = s.get("sides")
    if sides:
        out.append(f"  Guessed sides were right for {sides['orders_right']:.1%} of "
                   f"{sides['orders']:,} recorded orders ({sides['contracts_right']:.1%} of "
                   "contracts), checked on Polymarket's live stream.")
    return "\n".join(out)


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "tape", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", nargs="?", choices=["report", "download"], default="report")
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--since", type=date.fromisoformat, default=SINCE,
                        help="first trading day to download (YYYY-MM-DD)")
    add_length_arg(parser)
    args = parser.parse_args(argv)
    if args.command == "download":
        fetched = update(args.data, since=args.since, say=lambda line: print(line, flush=True))
        print(f"Fetched {fetched} day(s). Saved days: {len(tape_days(args.data))}")
        return
    run_reports(args.data, lengths(args.length), analyze, render, "tape",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
