"""polybtc-btc: BTC's own price action. Does it lean one way at certain times, after certain moves,
around certain prices?

The windows' own history is 30 days, about 30 samples of each time of day: too few to see a time
pattern. So this downloads two years of Coinbase's one-minute BTC-USD candles (Coinbase is one of
the exchanges BRTI is built from; public, no account): data/history/coinbase/DAY.csv.gz, one row
a minute: time, open, high, low, close, volume.

Each 5- and 15-minute window, aligned like Polymarket's, gets the same Up or Down rule they settle
on, with the minute's average price for BRTI's minute average: Up if the window's last minute
averaged at least the minute before it opened. (`check_outcomes` compares that with Polymarket's
real results on the days both cover.) Then, using only what was known when the window opened:

- times: every 5- and 15-minute slot of the day, the hour (New York time) x the day of week, and
  named moments (the US stock open and close, 8:30 and 10:00 data releases, CME futures reopening,
  funding times, the UTC daily candle, the top of the hour, Tokyo and London opens, weekends)
- moves: the last window's move in standard deviations (momentum or reversal), streaks, the last
  hour, big moves on high volume
- candles: the last window's shape (big body, long wicks, a doji, engulfing)
- round numbers: just under or over a $1,000 line
- all of it together in one model (logistic, fitted on explore days)

Every result is on explore days (the first two thirds) and check days (the rest), with how many
slices luck alone would make look significant. Whatever holds up is then tried on Polymarket's
own 30 days: buying the side it favours at the price really on offer a minute in, after the fee.

    uv run polybtc-btc download   fetch the days not saved yet (about 10 minutes for two years)
    uv run polybtc-btc            the report: data/reports/btc-DATE.txt and btc-latest.json
"""

from __future__ import annotations

import argparse
import gzip
import math
import os
import time
from array import array
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from polybtc.api import Pacer
from polybtc.calibrate import split_days
from polybtc.history import day_start, days_with, history_dir, load_windows
from polybtc.split import add_length_arg, lengths, run_reports

COINBASE = "https://api.exchange.coinbase.com"
DAYS = 730
CHUNK = 300  # candles a request
ET = ZoneInfo("America/New_York")
TOKYO = ZoneInfo("Asia/Tokyo")
LONDON = ZoneInfo("Europe/London")
HORIZONS = (5, 15)  # minutes
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
NAN = float("nan")


def coinbase_dir(data: Path) -> Path:
    return history_dir(data) / "coinbase"


# Downloading


class CoinbaseClient:
    """Coinbase Exchange's public candles (no account). About 10 requests a second are
    allowed; this keeps to 6."""

    def __init__(self, http: httpx.Client | None = None, pacer: Pacer | None = None,
                 sleep=time.sleep):
        self.http = http or httpx.Client(base_url=COINBASE, timeout=20.0,
                                         headers={"User-Agent": "polybtc/0.1"})
        self.pacer = pacer or Pacer(6)
        self.sleep = sleep

    def candles(self, start: int, end: int) -> list[list]:
        """One-minute candles from `start` to `end` (unix seconds, both included, at most
        300): [time, low, high, open, close, volume], newest first."""
        params = {"granularity": 60,
                  "start": datetime.fromtimestamp(start, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "end": datetime.fromtimestamp(end, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
        for attempt in range(5):
            self.pacer.wait()
            response = self.http.get("/products/BTC-USD/candles", params=params)
            if response.status_code == 200:
                return response.json()
            if response.status_code in (429, 500, 502, 503, 504):
                self.sleep(2 ** attempt)
                continue
            response.raise_for_status()
        response.raise_for_status()
        return []

    def close(self) -> None:
        self.http.close()


def fetch_day(client: CoinbaseClient, day: date) -> list[tuple]:
    """A UTC day's one-minute candles, oldest first: (time, open, high, low, close, volume)."""
    start = day_start(day)
    rows: dict[int, tuple] = {}
    for first in range(start, start + 86400, CHUNK * 60):
        for t, low, high, open_, close, volume in client.candles(first, first + (CHUNK - 1) * 60):
            if start <= t < start + 86400:
                rows[int(t)] = (int(t), open_, high, low, close, volume)
    return [rows[t] for t in sorted(rows)]


def save_day(data: Path, day: date, rows: list[tuple]) -> None:
    folder = coinbase_dir(data)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.csv.gz"
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        for r in rows:
            f.write(",".join(str(x) for x in r) + "\n")
    os.replace(tmp, path)


def coinbase_days(data: Path) -> list[date]:
    folder = coinbase_dir(data)
    if not folder.exists():
        return []
    return sorted(date.fromisoformat(p.name[:10]) for p in folder.glob("????-??-??.csv.gz"))


def update(data: Path, days: int = DAYS, today: date | None = None,
           client: CoinbaseClient | None = None, say: Callable[[str], None] = print) -> int:
    """Fetch every complete UTC day of the last `days` not saved yet, newest first (so the days
    that matter most arrive first). Returns days fetched."""
    today = today or datetime.now(UTC).date()
    have = set(coinbase_days(data))
    own = client is None
    client = client or CoinbaseClient()
    fetched = 0
    try:
        for back in range(1, days + 1):
            day = today - timedelta(days=back)
            if day in have:
                continue
            try:
                rows = fetch_day(client, day)
            except httpx.HTTPError as e:
                say(f"coinbase {day}  failed, will retry next run: {e!r}"[:200])
                continue
            if rows:
                save_day(data, day, rows)
                fetched += 1
                if fetched % 30 == 0:
                    say(f"coinbase: {fetched} days fetched, back to {day}")
    finally:
        if own:
            client.close()
    return fetched


# The series


@dataclass
class Series:
    """Every minute from `t0`: open, high, low, close, volume, and the minute's average (the
    mean of open, high, low and close, standing in for BRTI's minute average). NaN where
    Coinbase had no candle."""

    t0: int
    open: array
    high: array
    low: array
    close: array
    volume: array
    avg: array
    days: list[date]

    def at(self, t: int) -> int:
        return (t - self.t0) // 60


def load(data: Path, days: Iterable[date] | None = None) -> Series | None:
    days = sorted(days if days is not None else coinbase_days(data))
    if not days:
        return None
    t0 = day_start(days[0])
    n = (day_start(days[-1]) + 86400 - t0) // 60
    cols = [array("d", [NAN]) * n for _ in range(6)]
    for day in days:
        with gzip.open(coinbase_dir(data) / f"{day}.csv.gz", "rt") as f:
            for line in f:
                t, o, h, lo, c, v = line.split(",")
                i = (int(t) - t0) // 60
                o, h, lo, c = float(o), float(h), float(lo), float(c)
                cols[0][i], cols[1][i], cols[2][i], cols[3][i] = o, h, lo, c
                cols[4][i] = float(v)
                cols[5][i] = (o + h + lo + c) / 4
    return Series(t0, *cols, days=days)


# Windows and what was known at their start


@dataclass(slots=True)
class Win:
    start: int  # unix seconds
    horizon: int  # minutes
    up: bool
    ret: float  # log change of the minute average, last minute against the one before
    half: str  # "explore" or "check"
    x: dict  # what was known when it opened
    up_close: bool | None = None  # Up by plain closing prices instead of minute averages


_SIGMAS: dict[tuple[int, int], array] = {}


def _rolling_sigma(s: Series, window: int = 1440) -> array:
    """Each minute's standard deviation of one-minute log changes over the previous `window`
    minutes (NaN until there are enough). Kept for the series it was made from."""
    key = (id(s.avg), window)
    if key not in _SIGMAS:
        if len(_SIGMAS) > 8:
            _SIGMAS.clear()
        _SIGMAS[key] = _compute_sigma(s, window)
    return _SIGMAS[key]


def _compute_sigma(s: Series, window: int) -> array:
    n = len(s.avg)
    out = array("d", [NAN]) * n
    total = squares = 0.0
    count = 0
    changes = array("d", [NAN]) * n
    for i in range(1, n):
        a, b = s.avg[i - 1], s.avg[i]
        if a == a and b == b and a > 0:
            changes[i] = math.log(b / a)
    for i in range(n):
        c = changes[i]
        if c == c:
            total += c
            squares += c * c
            count += 1
        j = i - window
        if j >= 0 and changes[j] == changes[j]:
            total -= changes[j]
            squares -= changes[j] * changes[j]
            count -= 1
        if count >= window // 2:
            mean = total / count
            out[i] = math.sqrt(max(1e-18, squares / count - mean * mean))
    return out


class Volumes:
    """Running totals of volume, so any span's average is two subtractions."""

    def __init__(self, s: Series):
        self.total = array("d", [0.0])
        self.count = array("d", [0.0])
        for v in s.volume:
            ok = v == v
            self.total.append(self.total[-1] + (v if ok else 0.0))
            self.count.append(self.count[-1] + ok)

    def mean(self, lo: int, hi: int) -> float | None:
        lo = max(0, lo)
        n = self.count[hi] - self.count[lo]
        return (self.total[hi] - self.total[lo]) / n if n else None


def windows(s: Series, horizon: int, explore: set[date]) -> list[Win]:
    """Every aligned window of `horizon` minutes with prices at both ends, and its features."""
    sigma = _rolling_sigma(s)
    sigma_1h = _rolling_sigma(s, 60)
    volumes = Volumes(s)
    out = []
    n = len(s.avg)
    step = horizon
    first = (-(s.t0 // 60)) % step  # the first minute on a window boundary
    begin = first + step * math.ceil(max(0, 1441 - first) / step)  # a day of history first
    for i in range(begin, n - horizon, step):
        before, last = s.avg[i - 1], s.avg[i + horizon - 1]
        sd = sigma[i - 1]
        if before != before or last != last or sd != sd:
            continue
        start = s.t0 + i * 60
        day = datetime.fromtimestamp(start, UTC).date()
        x = features(s, i, horizon, sd, sigma_1h[i - 1], start, volumes)
        if x is None:
            continue
        c0, c1 = s.close[i - 1], s.close[i + horizon - 1]
        out.append(Win(start, horizon, last >= before, math.log(last / before),
                       "explore" if day in explore else "check", x,
                       None if c0 != c0 or c1 != c1 else c1 >= c0))
    return out


def _move(s: Series, i: int, minutes: int, sd: float) -> float | None:
    a, b = s.avg[i - 1 - minutes], s.avg[i - 1]
    if a != a or b != b:
        return None
    return math.log(b / a) / (sd * math.sqrt(minutes))


def features(s: Series, i: int, horizon: int, sd: float, sd_1h: float,
             start: int, volumes: Volumes | None = None) -> dict | None:
    """What was known when the window opened at minute `i`: moves over several spans (in
    standard deviations), the last window's candle, volume, a round-number line's distance, and
    the time."""
    moves = {}
    for name, minutes in (("prev", horizon), ("m15", 15), ("m60", 60), ("m240", 240),
                          ("m1440", 1440)):
        v = _move(s, i, minutes, sd)
        if v is None:
            return None
        moves[name] = v
    lo, hi = i - horizon, i
    opens, highs, lows, closes = s.open[lo:hi], s.high[lo:hi], s.low[lo:hi], s.close[lo:hi]
    if any(v != v for v in (opens[0], closes[-1])):
        return None
    hs = [v for v in highs if v == v]
    ls = [v for v in lows if v == v]
    if not hs or not ls:
        return None
    o, c, h, lo_ = opens[0], closes[-1], max(hs), min(ls)
    unit = closes[-1] * sd * math.sqrt(horizon)  # dollars in one window's typical move
    body = (c - o) / unit
    upper = (h - max(o, c)) / unit
    lower = (min(o, c) - lo_) / unit
    span = (h - lo_) / unit
    two = s.open[i - 2 * horizon], s.close[i - horizon - 1]
    prev_body = (two[1] - two[0]) / unit if two[0] == two[0] and two[1] == two[1] else 0.0
    if volumes is None:
        raise ValueError("features needs the series' Volumes (building them is slow)")
    day_volume, recent = volumes.mean(i - 1440, i), volumes.mean(lo, hi)
    vol_ratio = recent / day_volume if day_volume and recent is not None else 1.0
    price = s.avg[i - 1]
    line = round(price / 1000) * 1000
    local = datetime.fromtimestamp(start, ET)
    utc = datetime.fromtimestamp(start, UTC)
    return {**moves, "body": body, "upper": upper, "lower": lower, "span": span,
            "prev_body": prev_body, "volume": vol_ratio,
            "line": (price - line) / unit,  # above (+) or below (-) the nearest $1,000 line
            "calm": math.log(sd_1h / sd) if sd_1h == sd_1h and sd_1h > 0 else 0.0,
            "hour": local.hour, "minute": local.minute, "weekday": local.weekday(),
            "utc_hm": (utc.hour, utc.minute),
            "tokyo": (datetime.fromtimestamp(start, TOKYO).hour, local.minute),
            "london": (datetime.fromtimestamp(start, LONDON).hour, local.minute),
            "end_utc_hm": ((utc + timedelta(minutes=horizon)).hour,
                           (utc + timedelta(minutes=horizon)).minute)}


# Statistics


def up_stats(ws: Iterable[Win], base: float | None = None) -> dict | None:
    """How often Up won, its distance from `base` (the half's overall rate) in standard
    errors, and the mean move in basis points."""
    ws = list(ws)
    n = len(ws)
    if not n:
        return None
    p = sum(w.up for w in ws) / n
    mean = sum(w.ret for w in ws) / n * 1e4
    sd = math.sqrt(sum((w.ret * 1e4 - mean) ** 2 for w in ws) / max(1, n - 1))
    ref = 0.5 if base is None else base
    se = math.sqrt(max(1e-12, ref * (1 - ref) / n))
    return {"n": n, "up": p, "z": (p - ref) / se, "bp": mean, "bp_se2": 2 * sd / math.sqrt(n)}


def table(ws: list[Win], key: Callable[[Win], object], bases: dict[str, float]) -> list[dict]:
    """Up's rate in each group, on explore and check days, against each half's base rate."""
    groups: dict[object, dict[str, list[Win]]] = defaultdict(lambda: {"explore": [],
                                                                        "check": []})
    for w in ws:
        k = key(w)
        if k is not None:
            groups[k][w.half].append(w)
    rows = []
    for k, halves in groups.items():
        rows.append({"key": k,
                     "explore": up_stats(halves["explore"], bases["explore"]),
                     "check": up_stats(halves["check"], bases["check"]),
                     "all": up_stats(halves["explore"] + halves["check"],
                                     (bases["explore"] + bases["check"]) / 2)})
    return rows


def tally(rows: list[dict], z: float = 2.0) -> dict:
    """How many groups stood out (|z| > 2) on explore days, on check days, and on both the same
    way, against what luck alone would give."""
    judged = [r for r in rows if r["explore"] and r["check"]]
    e = sum(abs(r["explore"]["z"]) > z for r in judged)
    c = sum(abs(r["check"]["z"]) > z for r in judged)
    both = [r for r in judged if abs(r["explore"]["z"]) > z and abs(r["check"]["z"]) > z
            and (r["explore"]["z"] > 0) == (r["check"]["z"] > 0)]
    return {"groups": len(judged), "explore": e, "check": c, "both": len(both),
            "chance": round(len(judged) * 0.0455, 1),
            "chance_both": round(len(judged) * 0.0455 ** 2 / 2, 2),
            "held": [r["key"] for r in both]}


# The slices


def _hm(h: int, m: int) -> Callable[[Win], bool]:
    return lambda w: (w.x["hour"], w.x["minute"]) == (h, m)


EVENTS: list[tuple[str, Callable[[Win], bool]]] = [
    ("US stock open, 9:30 ET (weekdays)", lambda w: w.x["weekday"] < 5 and
     (w.x["hour"], w.x["minute"]) == (9, 30)),
    ("first half hour of US stocks (weekdays)", lambda w: w.x["weekday"] < 5 and
     (w.x["hour"] == 9 and w.x["minute"] >= 30)),
    ("into the US stock close (ending 4 pm ET)", lambda w: w.x["weekday"] < 5 and
     (w.x["hour"] * 60 + w.x["minute"] + w.horizon) == 16 * 60),
    ("after the US stock close (from 4 pm ET)", lambda w: w.x["weekday"] < 5 and
     (w.x["hour"], w.x["minute"]) == (16, 0)),
    ("8:30 ET data releases (weekdays)", lambda w: w.x["weekday"] < 5 and
     (w.x["hour"], w.x["minute"]) == (8, 30)),
    ("10:00 ET data releases (weekdays)", lambda w: w.x["weekday"] < 5 and
     (w.x["hour"], w.x["minute"]) == (10, 0)),
    ("CME futures reopen, 6 pm ET (Sun-Thu)", lambda w: w.x["weekday"] in (6, 0, 1, 2, 3) and
     (w.x["hour"], w.x["minute"]) == (18, 0)),
    ("CME weekly open, Sunday 6 pm ET", lambda w: w.x["weekday"] == 6 and
     (w.x["hour"], w.x["minute"]) == (18, 0)),
    ("funding times (from 00, 08, 16 UTC)", lambda w: w.x["utc_hm"] in ((0, 0), (8, 0), (16, 0))),
    ("into funding times (ending 00, 08, 16 UTC)",
     lambda w: w.x["end_utc_hm"] in ((0, 0), (8, 0), (16, 0))),
    ("UTC midnight (the daily candle opens)", lambda w: w.x["utc_hm"] == (0, 0)),
    ("London opens (8 am London)", lambda w: w.x["london"] == (8, 0)),
    ("top of the hour (:00)", lambda w: w.x["minute"] == 0),
    ("half past (:30)", lambda w: w.x["minute"] == 30),
    ("weekends (Sat-Sun, New York)", lambda w: w.x["weekday"] >= 5),
    ("weekdays", lambda w: w.x["weekday"] < 5),
]
MOVE_BUCKETS = ((-99, -2), (-2, -1), (-1, -0.25), (-0.25, 0.25), (0.25, 1), (1, 2), (2, 99))


def _bucket(v: float) -> str | None:
    for lo, hi in MOVE_BUCKETS:
        if lo <= v < hi:
            return ("under -2" if lo == -99 else "over 2" if hi == 99 else f"{lo:g} to {hi:g}")
    return None


PATTERNS: list[tuple[str, Callable[[dict], bool]]] = [
    ("big up candle, small wicks", lambda x: x["body"] > 1.5 and x["upper"] + x["lower"] <
     0.3 * x["body"]),
    ("big down candle, small wicks", lambda x: x["body"] < -1.5 and x["upper"] + x["lower"] <
     -0.3 * x["body"]),
    ("long upper wick (shooting star)", lambda x: x["upper"] > 0.7 and x["upper"] >
     2 * abs(x["body"])),
    ("long lower wick (hammer)", lambda x: x["lower"] > 0.7 and x["lower"] > 2 * abs(x["body"])),
    ("doji (tiny body, wide range)", lambda x: x["span"] > 1 and abs(x["body"]) < 0.1 * x["span"]),
    ("bullish engulfing", lambda x: x["prev_body"] < -0.5 and x["body"] > -x["prev_body"]),
    ("bearish engulfing", lambda x: x["prev_body"] > 0.5 and x["body"] < -x["prev_body"]),
    ("up move on 2x volume", lambda x: x["prev"] > 1 and x["volume"] > 2),
    ("down move on 2x volume", lambda x: x["prev"] < -1 and x["volume"] > 2),
    ("3 rising hours (1h, 4h, 24h all up 1+ sd)", lambda x: min(x["m60"], x["m240"],
                                                                x["m1440"]) > 1),
    ("3 falling hours (1h, 4h, 24h all down 1+ sd)", lambda x: max(x["m60"], x["m240"],
                                                                  x["m1440"]) < -1),
    ("just under a $1,000 line (within half a move)", lambda x: -0.5 <= x["line"] < 0),
    ("just over a $1,000 line (within half a move)", lambda x: 0 <= x["line"] < 0.5),
]
FIT_ROWS = 50_000  # the model is fitted on an even sample of explore windows this big
MODEL_FEATURES = ("prev", "m15", "m60", "m240", "m1440", "body", "upper", "lower", "volume_x",
                  "line_x", "calm", "sin1", "cos1", "sin2", "cos2", "weekend")


def model_row(x: dict) -> list[float]:
    angle = 2 * math.pi * (x["hour"] + x["minute"] / 60) / 24
    return [1.0, x["prev"], x["m15"], x["m60"], x["m240"], x["m1440"], x["body"], x["upper"],
            x["lower"], (x["volume"] - 1) * (1 if x["prev"] > 0 else -1),
            max(-3.0, min(3.0, x["line"])), x["calm"], math.sin(angle), math.cos(angle),
            math.sin(2 * angle), math.cos(2 * angle), 1.0 if x["weekday"] >= 5 else 0.0]


def model(ws: list[Win]) -> dict:
    """All the features in one logistic model, fitted on explore days, scored on check days:
    how often its side won, and its log loss against always saying the base rate."""
    from polybtc.indicators import fit_logistic, sigmoid

    explore = [w for w in ws if w.half == "explore"]
    check = [w for w in ws if w.half == "check"]
    if len(explore) < 1000 or not check:
        return {}
    fit_on = explore[::max(1, math.ceil(len(explore) / FIT_ROWS))]  # an even sample
    xs = [model_row(w.x) for w in fit_on]
    k = len(xs[0])
    means = [sum(r[j] for r in xs) / len(xs) for j in range(k)]
    sds = [math.sqrt(sum((r[j] - means[j]) ** 2 for r in xs) / len(xs)) or 1.0 for j in range(k)]

    def scale(r):
        return [1.0] + [(r[j] - means[j]) / sds[j] for j in range(1, k)]

    weights, errors = fit_logistic([scale(r) for r in xs], [int(w.up) for w in fit_on], l2=1.0)
    base = sum(w.up for w in explore) / len(explore)

    def score(rows: list[Win]) -> dict:
        probs = [sigmoid(sum(a * b for a, b in zip(weights, scale(model_row(w.x)), strict=True)))
                 for w in rows]
        hits = sum((p >= 0.5) == w.up for p, w in zip(probs, rows, strict=True))
        loss = -sum(math.log(p if w.up else 1 - p) for p, w in zip(probs, rows, strict=True))
        flat = -sum(math.log(base if w.up else 1 - base) for w in rows)
        sure = [(p, w) for p, w in zip(probs, rows, strict=True) if abs(p - 0.5) >= 0.05]
        return {"n": len(rows), "right": hits / len(rows), "loss_saved": (flat - loss) / flat,
                "confident": len(sure) / len(rows),
                "confident_right": sum((p >= 0.5) == w.up for p, w in sure) / len(sure)
                if sure else None,
                "se2": 2 * math.sqrt(0.25 / len(rows))}

    return {"weights": dict(zip(["intercept", *MODEL_FEATURES], weights, strict=True)),
            "z": dict(zip(["intercept", *MODEL_FEATURES],
                          [w / e if e else 0 for w, e in zip(weights, errors, strict=True)],
                          strict=True)),
            "explore": score(explore), "check": score(check),
            "_predict": (weights, means, sds)}


# Checks against Polymarket


def check_outcomes(data: Path, s: Series,
                   horizons: tuple[str, ...] = ("5m", "15m")) -> dict | None:
    """Coinbase's Up or Down against Polymarket's real results, on the days both have."""
    agree = total = 0
    for day in days_with(data, "windows"):
        for w in load_windows(data, day):
            if w.get("h") not in horizons or w.get("outcome") not in ("up", "down"):
                continue
            i = s.at(w["start"])
            minutes = (w["end"] - w["start"]) // 60
            if i < 1 or i + minutes - 1 >= len(s.avg):
                continue
            a, b = s.avg[i - 1], s.avg[i + minutes - 1]
            if a != a or b != b:
                continue
            total += 1
            agree += (b >= a) == (w["outcome"] == "up")
    return {"windows": total, "agree": agree / total} if total else None


def polymarket_windows(data: Path, s: Series, horizon: int) -> list[tuple[Win, dict]]:
    """Polymarket's own windows of this length, with what Coinbase knew at their start, and the
    prices on offer about a minute in: (window, {"up": price, "down": price, "fee": theta})."""
    sigma = _rolling_sigma(s)
    sigma_1h = _rolling_sigma(s, 60)
    volumes = Volumes(s)
    out = []
    for day in days_with(data, "windows"):
        for w in load_windows(data, day):
            if w.get("h") != f"{horizon}m" or w.get("outcome") not in ("up", "down"):
                continue
            i = s.at(w["start"])
            if i < 1442 or i >= len(s.avg) or sigma[i - 1] != sigma[i - 1]:
                continue
            x = features(s, i, horizon, sigma[i - 1], sigma_1h[i - 1], w["start"], volumes)
            prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
            up_price, down_price = prices.get(w["start"], (None, None))  # about a minute in
            if x is None or up_price is None or down_price is None:
                continue
            out.append((Win(w["start"], horizon, w["outcome"] == "up", 0.0, "polymarket", x),
                        {"up": up_price, "down": down_price, "fee": w.get("fee") or 0.095}))
    return out


def pattern_trials(pm: list[tuple[Win, dict]], held: list[tuple[str, Callable, str]]) -> list:
    """Each pattern that held on Coinbase, on Polymarket's windows: buy the side it favours a
    minute in, every time it appears, after the fee, held to settlement."""
    from polybtc.fees import charged_fee

    out = []
    for name, test, side in held:
        pnls = []
        for w, price in pm:
            if not test(w):
                continue
            p = price[side]
            if not 0 < p < 1:
                continue
            won = w.up == (side == "up")
            pnls.append((1.0 if won else 0.0) - p - charged_fee(p, 10, price["fee"]) / 10)
        n = len(pnls)
        if not n:
            out.append({"name": name, "side": side, "n": 0})
            continue
        mean = sum(pnls) / n
        sd = math.sqrt(sum((v - mean) ** 2 for v in pnls) / max(1, n - 1))
        out.append({"name": name, "side": side, "n": n, "mean": mean,
                    "se2": 2 * sd / math.sqrt(n), "won": sum(v > 0 for v in pnls) / n})
    return out


def polymarket_trial(pm: list[tuple[Win, dict]], fitted: dict) -> dict | None:
    """The model on Polymarket's own windows (`polymarket_windows`): at each window's first
    minute, buy the side it favours if its chance beats the price on offer plus the fee by 2c
    (the paper trader's rule), held to settlement."""
    from polybtc.indicators import sigmoid
    from polybtc.strategy import Rules, decide

    if not fitted:
        return None
    weights, means, sds = fitted["_predict"]
    k = len(means)
    pnls = []
    for w, price in pm:
        row = model_row(w.x)
        p = sigmoid(sum(a * b for a, b in zip(
            weights, [1.0] + [(row[j] - means[j]) / sds[j] for j in range(1, k)], strict=True)))
        d = decide(p, price["up"], price["down"], price["fee"], Rules(threshold=0.02))
        if d:
            pnls.append((1.0 if w.up == (d.side == "up") else 0.0) - d.price - d.fee)
    if not pnls:
        return {"n": 0}
    n = len(pnls)
    mean = sum(pnls) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in pnls) / max(1, n - 1))
    return {"n": n, "mean": mean, "se2": 2 * sd / math.sqrt(n), "won": sum(v > 0 for v in pnls) / n}


# The report


def analyze(data: Path, say: Callable[[str], None] = print, horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None). The snap-back test
    is about 15-minute windows."""
    minutes = (int(horizon[:-1]),) if horizon else HORIZONS
    s = load(data)
    out: dict = {"kind": "btc", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds")}
    if s is None:
        out["days"] = {"count": 0}
        return out
    explore_days, check_days = split_days(s.days)
    explore = set(explore_days)
    out["days"] = {"count": len(s.days), "first": str(s.days[0]), "last": str(s.days[-1]),
                   "explore": [str(explore_days[0]), str(explore_days[-1])],
                   "check": [str(check_days[0]), str(check_days[-1])] if check_days else None}
    out["outcomes"] = check_outcomes(data, s, tuple(f"{m}m" for m in minutes))
    out["horizons"] = {}
    for length in minutes:
        ws = windows(s, length, explore)
        say(f"  {length}m windows: {len(ws):,}")
        bases = {h: sum(w.up for w in ws if w.half == h) / max(1, sum(w.half == h for w in ws))
                 for h in ("explore", "check")}
        res: dict = {"windows": len(ws), "base": {h: up_stats([w for w in ws if w.half == h])
                                                  for h in ("explore", "check")}}
        slots = table(ws, lambda w: f"{w.x['hour']:02d}:{w.x['minute']:02d}", bases)
        slots.sort(key=lambda r: r["key"])
        res["slots"] = {"rows": slots, "tally": tally(slots)}
        cells = table(ws, lambda w: (WEEKDAYS[w.x["weekday"]], f"{w.x['hour']:02d}"), bases)
        cells.sort(key=lambda r: (WEEKDAYS.index(r["key"][0]), r["key"][1]))
        res["hour_day"] = {"rows": [{**r, "key": list(r["key"])} for r in cells],
                           "tally": tally(cells)}
        hours = table(ws, lambda w: f"{w.x['hour']:02d}", bases)
        hours.sort(key=lambda r: r["key"])
        res["hours"] = {"rows": hours, "tally": tally(hours)}
        days = table(ws, lambda w: WEEKDAYS[w.x["weekday"]], bases)
        days.sort(key=lambda r: WEEKDAYS.index(r["key"]))
        res["weekdays"] = {"rows": days, "tally": tally(days)}
        events = []
        for name, test in EVENTS:
            mine = [w for w in ws if test(w)]
            events.append({"key": name,
                           "explore": up_stats([w for w in mine if w.half == "explore"],
                                               bases["explore"]),
                           "check": up_stats([w for w in mine if w.half == "check"],
                                             bases["check"]),
                           "all": up_stats(mine)})
        res["events"] = {"rows": events, "tally": tally(events)}
        moves = table(ws, lambda w: _bucket(w.x["prev"]), bases)
        order = [_bucket(v) for v in (-3, -1.5, -0.5, 0, 0.5, 1.5, 3)]
        moves.sort(key=lambda r: order.index(r["key"]))
        hour_moves = table(ws, lambda w: _bucket(w.x["m60"]), bases)
        hour_moves.sort(key=lambda r: order.index(r["key"]))
        context = table(ws, _context, bases)
        longer = {}
        for name, field in (("4h", "m240"), ("day", "m1440")):
            rows = table(ws, lambda w, f=field: _bucket(w.x[f]), bases)
            rows.sort(key=lambda r: order.index(r["key"]))
            longer[name] = rows
        res["moves"] = {"rows": moves, "tally": tally(moves), "hour": hour_moves,
                        "hour_tally": tally(hour_moves), "context": context,
                        "context_tally": tally(context), "four_hours": longer["4h"],
                        "day": longer["day"],
                        "longer_tally": tally(hour_moves + longer["4h"] + longer["day"])}
        size: dict[int, list[float]] = defaultdict(list)
        for w in ws:
            size[w.x["hour"]].append(abs(w.ret) * 1e4)
        res["size_by_hour"] = [{"hour": hr, "bp": sum(v) / len(v), "n": len(v)}
                               for hr, v in sorted(size.items())]
        patterns = []
        for name, test in PATTERNS:
            mine = [w for w in ws if test(w.x)]
            patterns.append({"key": name,
                             "explore": up_stats([w for w in mine if w.half == "explore"],
                                                 bases["explore"]),
                             "check": up_stats([w for w in mine if w.half == "check"],
                                               bases["check"]),
                             "all": up_stats(mine)})
        res["patterns"] = {"rows": patterns, "tally": tally(patterns)}
        held = []
        for name, test in PATTERNS:
            row = next(r for r in patterns if r["key"] == name)
            if _held(row):
                held.append((name, lambda w, t=test: t(w.x), _side(row)))
        for name, test in EVENTS:
            row = next(r for r in events if r["key"] == name)
            if _held(row):
                held.append((name, test, _side(row)))
        for row in moves:
            if _held(row):
                held.append((f"last window {row['key']} sd",
                             lambda w, k=row["key"]: _bucket(w.x["prev"]) == k, _side(row)))
        for row in cells:
            if _held(row):
                day, hr = row["key"]
                held.append((f"{day} {hr}:00", lambda w, d=day, hh=hr: (
                    WEEKDAYS[w.x["weekday"]] == d and f"{w.x['hour']:02d}" == hh), _side(row)))
        for row in slots:
            if _held(row):
                held.append((f"window at {row['key']}", lambda w, k=row["key"]: (
                    f"{w.x['hour']:02d}:{w.x['minute']:02d}" == k), _side(row)))
        pm = polymarket_windows(data, s, length)
        res["pattern_trials"] = pattern_trials(pm, held)
        res["real"] = real_price_action(ws)
        res["pricing"] = polymarket_pricing(pm)
        say(f"  {length}m: fitting the model")
        fitted = model(ws)
        res["model"] = {k: v for k, v in fitted.items() if not k.startswith("_")}
        res["polymarket"] = polymarket_trial(pm, fitted)
        out["horizons"][str(length)] = res
    out["snap"] = snap_backtest(data) if 15 in minutes else None
    return out


def real_price_action(ws: list[Win]) -> list[dict]:
    """The same groups judged two ways: by the settlement rule (minute averages, as Polymarket
    settles) and by BTC's plain closing prices. An average trails a moving price, so a window
    that opens after a rise starts from a price below where BTC already is: Up gets a head start
    the market knows about. What survives on closing prices is BTC's own behaviour."""
    groups: list[tuple[str, Callable[[Win], bool]]] = [("all windows", lambda w: True)]
    for v in (-3, -1.5, -0.5, 0, 0.5, 1.5, 3):
        key = _bucket(v)
        groups.append((f"last window {key} sd", lambda w, k=key: _bucket(w.x["prev"]) == k))
    for v in (-3, -1.5, 1.5, 3):
        key = _bucket(v)
        groups.append((f"last hour {key} sd", lambda w, k=key: _bucket(w.x["m60"]) == k))
    for name, test in PATTERNS[:7]:
        groups.append((name, lambda w, t=test: t(w.x)))
    out = []
    for name, test in groups:
        row = {"key": name}
        for half in ("explore", "check"):
            mine = [w for w in ws if w.half == half and w.up_close is not None and test(w)]
            n = len(mine)
            row[half] = None if not n else {
                "n": n, "settle": sum(w.up for w in mine) / n,
                "close": sum(w.up_close for w in mine) / n,
                "se2": 2 * math.sqrt(0.25 / n)}
        out.append(row)
    return out


def polymarket_pricing(pm: list[tuple[Win, dict]]) -> list[dict]:
    """Does Polymarket already price the snap-back? Its windows grouped by the move before
    them: what Up cost a minute in (the midpoint) against how often Up won."""
    groups: dict[str, list] = defaultdict(list)
    for w, price in pm:
        mid = (price["up"] + 1 - price["down"]) / 2
        for field, label in (("prev", "last window"), ("m60", "last hour")):
            groups[f"{label} {_bucket(w.x[field])} sd"].append((mid, w.up))
    out = []
    for v_label in ("last window", "last hour"):
        for v in (-3, -1.5, -0.5, 0, 0.5, 1.5, 3):
            key = f"{v_label} {_bucket(v)} sd"
            rows = groups.get(key, [])
            if rows:
                n = len(rows)
                out.append({"key": key, "n": n, "priced": sum(m for m, _ in rows) / n,
                            "won": sum(u for _, u in rows) / n,
                            "se2": 2 * math.sqrt(0.25 / n)})
    return out


def snap_backtest(data: Path) -> dict | None:
    """The paper account's snap-back rule (`strategy.decide_snap`) on Polymarket's own 15-minute
    history: the official feed's move over the 15 minutes before each window
    (`strategy.snap_move`), bought at the price on offer about a minute in, after the fee (as
    charged on 10 contracts), held to settlement. The live account can buy in the window's
    first seconds; this is a minute in."""
    from polybtc.fees import charged_fee
    from polybtc.history import load_index
    from polybtc.strategy import SNAP_RULES, decide_snap, snap_move

    days = sorted(set(days_with(data, "index")) & set(days_with(data, "windows")))
    if not days:
        return None
    explore = set(split_days(days)[0])
    trades: dict[str, list[float]] = {"explore": [], "check": []}
    signals = 0
    for day in days:
        prints = {**load_index(data, day - timedelta(days=1)), **load_index(data, day)}
        for w in load_windows(data, day):
            if w.get("h") != "15m" or w.get("outcome") not in ("up", "down"):
                continue
            move = snap_move(prints, w["start"], SNAP_RULES.lookback)
            if move is None or abs(move) < SNAP_RULES.min_move:
                continue
            signals += 1
            prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
            up_price, down_price = prices.get(w["start"], (None, None))  # about a minute in
            if up_price is None or down_price is None:
                continue
            theta = w.get("fee") or 0.095
            d = decide_snap(move, round(1 - down_price, 6), up_price, theta, SNAP_RULES, 60)
            if d is None:
                continue
            fee = charged_fee(d.price, SNAP_RULES.contracts, theta) / SNAP_RULES.contracts
            won = d.side == w["outcome"]
            trades["explore" if day in explore else "check"].append(
                (1.0 if won else 0.0) - d.price - fee)

    def stats(pnls: list[float]) -> dict | None:
        if not pnls:
            return None
        n = len(pnls)
        mean = sum(pnls) / n
        sd = math.sqrt(sum((v - mean) ** 2 for v in pnls) / max(1, n - 1))
        return {"n": n, "mean": mean, "se2": 2 * sd / math.sqrt(n),
                "won": sum(v > 0 for v in pnls) / n}

    return {"signals": signals, "explore": stats(trades["explore"]),
            "check": stats(trades["check"]),
            "all": stats(trades["explore"] + trades["check"]),
            "days": [str(days[0]), str(days[-1])]}


def _held(row: dict) -> bool:
    e, c = row.get("explore"), row.get("check")
    return bool(e and c and abs(e["z"]) > 2 and abs(c["z"]) > 2 and (e["z"] > 0) == (c["z"] > 0))


def _side(row: dict) -> str:
    return "up" if row["check"]["z"] > 0 else "down"


def _context(w: Win) -> str | None:
    """The last window's move against the last hour's: with the trend or against it."""
    prev, hour = w.x["prev"], w.x["m60"]
    if prev > 0.25 and hour > 1:
        return "up window in a rising hour"
    if prev < -0.25 and hour < -1:
        return "down window in a falling hour"
    if prev > 0.25 and hour < -1:
        return "up window in a falling hour"
    if prev < -0.25 and hour > 1:
        return "down window in a rising hour"
    return None


def _st(s: dict | None) -> str:
    if not s:
        return "-"
    return f"{s['n']:>7,} up {s['up']:.1%} (z {s['z']:+.1f})"


def render(s: dict) -> str:
    out = ["BTC's price action: does it lean one way at certain times, after moves, or near "
           "prices?", ""]
    d = s["days"]
    if not d["count"]:
        return "\n".join(out + ["No Coinbase history yet: uv run polybtc-btc download"])
    out.append(f"Coinbase one-minute candles: {d['count']} days, {d['first']} to {d['last']} "
               f"(explore to {d['explore'][1]}, check from "
               f"{d['check'][0] if d['check'] else '-'})")
    o = s.get("outcomes")
    if o:
        out.append(f"Up or Down from Coinbase agreed with Polymarket's results in {o['agree']:.1%} "
                   f"of {o['windows']:,} windows")
    for horizon, r in s["horizons"].items():
        out.append("")
        b = r["base"]
        out.append(f"=== {horizon}-minute windows ({r['windows']:,}): Up won "
                   f"{b['explore']['up']:.2%} on explore days, {b['check']['up']:.2%} on check")
        for name, title in (("slots", "each slot of the day (New York)"),
                            ("hour_day", "hour x day of week"), ("hours", "hour of day"),
                            ("weekdays", "day of week"), ("events", "named moments"),
                            ("moves", "the last window's move"), ("patterns", "candles and "
                                                                  "prices")):
            t = r[name]["tally"]
            out.append(f"  {title}: {t['groups']} groups; stood out (|z|>2) {t['explore']} on "
                       f"explore, {t['check']} on check (luck: ~{t['chance']} each), "
                       f"{t['both']} on both the same way (luck: ~{t['chance_both']})"
                       + (f": {t['held']}" if t["held"] else ""))
        for name in ("events", "patterns"):
            out.append(f"  {name}:")
            for row in r[name]["rows"]:
                out.append(f"    {row['key']:<46} explore {_st(row['explore'])}   check "
                           f"{_st(row['check'])}")
        for label, rows in (("the last window's move", r["moves"]["rows"]),
                            ("the last hour's move", r["moves"]["hour"]),
                            ("the last 4 hours' move", r["moves"]["four_hours"]),
                            ("the last day's move", r["moves"]["day"])):
            out.append(f"  {label} (in standard deviations):")
            for row in rows:
                out.append(f"    {row['key']:<12} explore {_st(row['explore'])}   check "
                           f"{_st(row['check'])}")
        t = r["moves"]["longer_tally"]
        out.append(f"  hour, 4 hours, day: stood out {t['explore']} on explore, {t['check']} on "
                   f"check, {t['both']} on both (luck ~{t['chance_both']})")
        sizes = ", ".join(f"{x['hour']:02d}h {x['bp']:.1f}" for x in r["size_by_hour"])
        out.append(f"  how much BTC moves in a window, by hour (New York; average, bp): {sizes}")
        m = r.get("model") or {}
        if m:
            e, c = m["explore"], m["check"]
            out.append(f"  all together (one model): right {e['right']:.2%} on explore, "
                       f"{c['right']:.2%} on check (± {c['se2']:.2%}); log loss saved "
                       f"{c['loss_saved']:+.3%} on check; when it leaned 5+ points "
                       f"({c['confident']:.1%} of windows) right {c['confident_right'] or 0:.1%}")
        out.append("  settlement rule (minute averages) against BTC's plain closing prices, all "
                   "days (Up's rate):")
        for row in r.get("real") or []:
            cells = []
            for half in ("explore", "check"):
                x = row[half]
                cells.append("-" if not x else f"{x['n']:>7,}: averages {x['settle']:.1%}, "
                             f"closes {x['close']:.1%}")
            out.append(f"    {row['key']:<36} explore {cells[0]}   check {cells[1]}")
        out.append("  Polymarket's price a minute in against how often Up won, by the move before:")
        for row in r.get("pricing") or []:
            out.append(f"    {row['key']:<28} {row['n']:>5,} windows: priced Up at "
                       f"{row['priced']:.1%}, Up won {row['won']:.1%} (± {row['se2']:.1%})")
        for t in r.get("pattern_trials") or []:
            result = "never seen" if not t["n"] else \
                f"{t['n']} trades, {t['mean'] * 100:+.2f}c ± {t['se2'] * 100:.2f}c a contract"
            out.append(f"  held on Coinbase, tried on Polymarket (buy {t['side']} a minute in): "
                       f"{t['name']}: {result}")
        pm = r.get("polymarket")
        if pm:
            out.append("  on Polymarket (buy its side a minute in, if 2c+ better than the price "
                       f"after the fee): {pm['n']} trades" + (
                           f", {pm['mean'] * 100:+.2f}c ± {pm['se2'] * 100:.2f}c a contract"
                           if pm.get("n") else ""))
    return "\n".join(out + _snap_text(s))


def _snap_text(s: dict) -> list[str]:
    snap = s.get("snap")
    if not snap:
        return []
    a = snap["all"]
    result = "no trades" if not a else (f"{a['n']} trades, won {a['won']:.0%}, "
                                        f"{a['mean'] * 100:+.2f}c ± {a['se2'] * 100:.2f}c a "
                                        "contract")
    return ["", f"The 15-minute snap-back (paper account paper-snap), on Polymarket's 15m windows "
            f"{snap['days'][0]} to {snap['days'][1]}: {snap['signals']} windows after a 2+ sd "
            f"move; bought a minute in when cheap enough: {result}"]


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "btc", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", nargs="?", choices=["report", "download"], default="report")
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--days", type=int, default=DAYS)
    add_length_arg(parser)
    args = parser.parse_args(argv)
    if args.command == "download":
        fetched = update(args.data, args.days, say=lambda line: print(line, flush=True))
        print(f"Fetched {fetched} day(s). Saved: {len(coinbase_days(args.data))}")
        return
    run_reports(args.data, lengths(args.length), analyze, render, "btc",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
