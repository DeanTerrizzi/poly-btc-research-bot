"""polybtc-ai: a model that learns, from every settled window and every trade, when a side is
cheaper than its real chance, and paper trades what it learns.

What it learns
  The chance that Up wins, from what was known at a moment in a window. It starts from the
  market's own price, which every study so far found the best forecast (docs/STRATEGIES.md),
  and learns corrections to it with gradient-boosted decision trees: many small trees, each a
  few yes-or-no questions about the moment ("is Up under 20c with over 3 minutes left?"), each
  nudging the market's log-odds by what the moments that answered the same way went on to do.
  Trees can find patterns that bend (long shots overpriced only early, say), which the
  straight-line models in indicators.py couldn't.

What it learns from (FEATURES)
  Every whole minute of every settled 5m and 15m window in the downloaded history, from a minute
  in to a minute before the end, once the trade tape for that window is out: the market's price
  and spread, the time left, BTC's official price against the price to beat, the fair-value
  model's chance, BTC's recent moves and how calm it is, the market's own move over the last
  minute, and how busy the last minute's trading was against the window's average (the tape;
  live, the stream). One function (`features`) makes them, for history and live alike.

How it's judged
  Walk-forward: each day's forecasts come from a model trained only on earlier days (refit
  every STEP days, the first after MIN_TRAIN days), so every score is on days it hadn't seen,
  and the record grows as days pass. Against the market's own price by log loss (two standard
  errors, clustered by window), and traded with the paper trader's rule (`strategy.decide`,
  at paper.AI_RULES.threshold). That threshold and the trees' settings (depth, learning rate,
  smallest leaf, ...) were fixed before any result was seen. The only thing chosen from data
  is how many trees to keep, on the last VALID_DAYS of each training span.

One model for each window length
  The 5-minute and the 15-minute windows each get their own model, trained and judged only on
  their own windows (data/ai/model-5m.json and model-15m.json, reports ai-5m and ai-15m).

Live
  The history job (`history.main`) calls `update` each hour: when there's a day of windows or
  of the tape a model hasn't learned from, it retrains it on every day so far and saves its
  file and its report. The recorder reloads the file when it changes and asks it
  each second about each open window (`Live`), and the paper account paper-ai buys, at most
  once a window, when its chance beats the price plus fee by the threshold. Only from a minute
  into a window to a minute before its end: the moments it learned from. It needs the live
  stream (API keys) for the trades.

    uv run polybtc-ai             walk forward, train on every day, save each window length's
                                  model and report (data/reports/ai-5m-DATE.txt, ...)
    uv run polybtc-ai --length 5m the same, for one window length
    uv run polybtc-ai --if-new    the same, only if there's data a model hasn't learned from
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
from bisect import bisect_left
from collections import defaultdict, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from polybtc.api import WindowMarket
from polybtc.calibrate import MinuteVol
from polybtc.fairvalue import DEFAULT_MODEL, realized_sigma
from polybtc.history import days_with, load_index, load_windows
from polybtc.indicators import gain, log_loss, logit, sigmoid, trades
from polybtc.locking import AlreadyRunning, hold
from polybtc.paper import AI_RULES
from polybtc.split import add_length_arg, lengths

HORIZONS = ("5m", "15m")
FEATURES = {
    "market": "the market's chance of Up (log-odds of its midpoint)",
    "spread": "Up's ask minus its bid",
    "left": "seconds left in the window",
    "long": "a 15-minute window (1) or a 5-minute one (0)",
    "gap": "BTC against the price to beat, in sd of what's left",
    "model_edge": "the fair-value model's chance against the market's (log-odds)",
    "mom_10s": "BTC's move over the last 10 s, in sd",
    "mom_1m": "BTC's move over the last minute, in sd",
    "mom_5m": "BTC's move over the last 5 minutes, in sd",
    "mom_15m": "BTC's move over the last 15 minutes, in sd",
    "calm": "BTC's volatility over 15 minutes against 2 hours (log)",
    "market_mom": "the market's own move over the last minute (log-odds)",
    "pace": "trading in the last minute against the window's average minute (log)",
}
NAMES = list(FEATURES)
MOVES = (("mom_10s", 10), ("mom_1m", 60), ("mom_5m", 300), ("mom_15m", 900))
MIN_ELAPSED = 60  # seconds into a window: the first moment it learns from
MIN_LEFT = 60  # seconds before the end: the last

# The trees, fixed before any result was seen
DEPTH = 3  # questions per tree
RATE = 0.1  # how much of each tree's nudge is kept
MAX_TREES = 200
PATIENCE = 20  # trees without a better validation score before stopping
MIN_LEAF = 500  # moments in a leaf, at least
L2 = 50.0  # shrinks each leaf's nudge towards none
SUBSAMPLE = 0.5  # share of the moments each tree is grown on
BINS = 32  # each feature is cut at this many quantiles
VALID_DAYS = 3  # the last days of a training span, for choosing the number of trees

# Walk-forward
MIN_TRAIN = 14  # days before the first forecast
STEP = 3  # days forecast by each fit
THRESHOLDS = (0.01, 0.02, 0.03, 0.05)  # shown beside the account's own
RECENT = 7  # days in the "lately" score

NEW_YORK = ZoneInfo("America/New_York")
VERSION = 1


def ai_dir(data: Path) -> Path:
    return data / "ai"


def model_path(data: Path, horizon: str) -> Path:
    """One window length's model."""
    return ai_dir(data) / f"model-{horizon}.json"


# Features


def features(horizon: str, end: int, t: float, to_beat: float, bid: float, ask: float,
             prints: Mapping[int, float], now: int, vols: Callable[[int], float | None],
             earlier: float | None, pace: float) -> dict[str, float] | None:
    """A moment's features, or None if the feed has holes there. `t` is the moment, `now` the
    newest feed second known then (about a second before), `vols(lookback)` the feed's
    realized volatility over that lookback at `now`, `earlier` the market's midpoint a minute
    before (None if unknown) and `pace` the window's `trade_pace`."""
    price = prints.get(now)
    sigma = DEFAULT_MODEL.combine(vols)
    left = end - t
    if price is None or not sigma or left <= 0:
        return None
    moves = {}
    for name, seconds in MOVES:
        before = prints.get(now - seconds)
        if before is None:
            return None
        moves[name] = (price - before) / (sigma * math.sqrt(seconds))
    market = (bid + ask) / 2
    model_p = DEFAULT_MODEL.prob_up(end, now, price, to_beat, sigma, prints)
    short, long = vols(900), vols(7200)
    return {
        "market": logit(market),
        "spread": ask - bid,
        "left": left,
        "long": 1.0 if horizon == "15m" else 0.0,
        "gap": (price - to_beat) / (sigma * math.sqrt(left)),
        "model_edge": logit(model_p) - logit(market),
        **moves,
        "calm": math.log(short / long) if short and long else 0.0,
        "market_mom": logit(market) - logit(earlier) if earlier is not None and 0 < earlier < 1
        else 0.0,
        "pace": pace,
    }


def trade_pace(last: float, total: float, elapsed: float) -> float:
    """Contracts traded in the window's last minute against its average minute so far (log).
    A ratio, so it reads the same on the tape and on the live stream, which carries only part
    of the tape's trades: on 2026-11-18 the stream's trades matched the tape's exactly, but
    about a third of the tape's volume never came (median 65% per window, 47-78%)."""
    average = total / max(1.0, elapsed / 60)
    return math.log((last + 1) / (average + 1))


def tape_day_of(ts: float) -> date:
    """The tape file a moment's trades are in: each runs from 5 pm New York to 5 pm."""
    return (datetime.fromtimestamp(ts, NEW_YORK) + timedelta(hours=7)).date()


def minute_volumes(data: Path, day: date) -> dict[str, dict[int, float]]:
    """Contracts traded in each 5m and 15m window, by minute since it opened, from one day of
    the tape. Cached in data/ai/volumes/, since a tape file doesn't change once published."""
    from polybtc import tape

    source = tape.tape_dir(data) / f"{day}.csv.gz"
    cache = ai_dir(data) / "volumes" / f"{day}.json"
    size = source.stat().st_size
    if cache.exists():
        try:
            saved = json.loads(cache.read_text())
        except json.JSONDecodeError:
            saved = {}
        if saved.get("size") == size:
            return {k: {int(m): q for m, q in v.items()} for k, v in saved["windows"].items()}
    out: dict[str, dict[int, float]] = defaultdict(lambda: defaultdict(float))
    for pr in tape.read_tape(source):
        if pr.horizon in HORIZONS:
            out[pr.key][int((pr.t - pr.start) // 60)] += pr.qty
    windows = {k: dict(v) for k, v in out.items()}
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps({"size": size, "windows": windows}, separators=(",", ":")))
    os.replace(tmp, cache)
    return windows


@dataclass(slots=True)
class Moment:
    """One moment of one window: what buying each side cost, the features, and the outcome.
    (The attributes `indicators.gain` and `indicators.trades` read.)"""

    day: date
    key: str  # the window: "5m-<start>"
    horizon: str
    left: int
    up: int  # 1 if the window settled Up
    up_price: float  # Up's ask
    down_price: float  # 1 - Up's bid
    fee: float
    market: float  # the market's chance of Up: the midpoint
    x: list[float]  # FEATURES, in order


def window_moments(day: date, w: dict, prints: Mapping[int, float], vol: MinuteVol,
                   minutes: Mapping[int, float]) -> Iterator[Moment]:
    """Every whole minute of one settled window, from a minute in to a minute before the end.
    `minutes` is its tape volume by minute since it opened."""
    prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
    key = f"{w['h']}-{w['start']}"
    for t in range(w["start"] + MIN_ELAPSED, w["end"] - MIN_LEFT + 1, 60):
        # The point labeled with the minute before was taken near moment t (calibrate.py)
        up_price, down_price = prices.get(t - 60, (None, None))
        if up_price is None or down_price is None or not (0 < up_price < 1) or \
                not (0 < down_price < 1):
            continue
        bid, ask = round(1 - down_price, 6), up_price
        before = prices.get(t - 120)
        earlier = None
        if before and before[0] is not None and before[1] is not None:
            earlier = (before[0] + 1 - before[1]) / 2
        now = t - 1  # at moment t the feed has reached the second before
        minute = (t - w["start"]) // 60
        pace = trade_pace(minutes.get(minute - 1, 0.0),
                          sum(minutes.get(m, 0.0) for m in range(minute)), t - w["start"])
        x = features(w["h"], w["end"], t, w["to_beat"], bid, ask, prints, now,
                     lambda lookback, now=now: vol.sigma(now, lookback), earlier, pace)
        if x is None:
            continue
        yield Moment(day, key, w["h"], w["end"] - t, int(w["outcome"] == "up"), up_price,
                     down_price, w.get("fee", 0.095), (bid + ask) / 2, [x[n] for n in NAMES])


def build(data: Path, say: Callable[[str], None] = print,
          horizons: Sequence[str] = HORIZONS) -> tuple[list[Moment], dict]:
    """Every moment of every settled window of these lengths whose day has the feed and whose
    trades are on the downloaded tape. Also returns what it was built from."""
    from polybtc import tape

    have_tape = set(tape.tape_days(data))
    days = sorted(set(days_with(data, "index")) & set(days_with(data, "windows")))
    volumes: dict[date, dict[str, dict[int, float]]] = {}
    moments: list[Moment] = []
    used_tape: set[date] = set()
    for day in days:
        prints = {**load_index(data, day - timedelta(days=1)), **load_index(data, day)}
        windows = load_windows(data, day)
        if not prints or not windows:
            continue
        vol = MinuteVol(prints, min(prints), max(prints))
        got = 0
        for w in sorted(windows, key=lambda w: w["start"]):
            if w.get("h") not in horizons or not w.get("outcome") or w.get("to_beat") is None:
                continue
            tape_day = tape_day_of(w["start"])
            if tape_day not in have_tape:
                continue  # its trades aren't published yet
            if tape_day not in volumes:
                volumes[tape_day] = minute_volumes(data, tape_day)
                used_tape.add(tape_day)
            key = f"{w['h']}-{w['start']}"
            for m in window_moments(day, w, prints, vol, volumes[tape_day].get(key, {})):
                moments.append(m)
                got += 1
        say(f"  {day}: {got:,} moments")
    sources = {"windows": str(days[-1]) if days else None,
               "tape": str(max(have_tape)) if have_tape else None}
    return moments, sources


# The trees


@dataclass
class Booster:
    """The market's log-odds plus the trees' nudges. A tree is a leaf (its nudge, already
    scaled by the learning rate) or [feature, threshold, left, right]: left if the feature's
    value is at or below the threshold."""

    names: list[str]
    trees: list

    def margin(self, x: Sequence[float]) -> float:
        total = 0.0
        for node in self.trees:
            while isinstance(node, list):
                node = node[2] if x[node[0]] <= node[1] else node[3]
            total += node
        return total

    def prob(self, market: float, x: Sequence[float]) -> float:
        """The chance of Up, given the market's chance and the features."""
        return sigmoid(logit(market) + self.margin(x))


def _edges(values: list[float], bins: int) -> list[float]:
    s = sorted(values)
    n = len(s)
    return sorted({s[min(n - 1, k * n // bins)] for k in range(1, bins)})


def _hist(idx: list[int], bins: list[list[int]], g: list[float], h: list[float],
          sizes: list[int]) -> list[tuple[list[float], list[float], list[int]]]:
    out = []
    for col, size in zip(bins, sizes, strict=True):
        gs, hs, ns = [0.0] * size, [0.0] * size, [0] * size
        for i in idx:
            b = col[i]
            gs[b] += g[i]
            hs[b] += h[i]
            ns[b] += 1
        out.append((gs, hs, ns))
    return out


def _minus(a, b):
    return [([x - y for x, y in zip(ga, gb, strict=True)], [x - y for x, y in zip(ha, hb,
             strict=True)], [x - y for x, y in zip(na, nb, strict=True)])
            for (ga, ha, na), (gb, hb, nb) in zip(a, b, strict=True)]


def _best_split(hist, total_g: float, total_h: float, n: int) -> tuple[float, int, int]:
    """(gain, feature, bin) of the best split: rows in bins up to `bin` go left."""
    parent = total_g * total_g / (total_h + L2)
    best = (0.0, -1, -1)
    for f, (gs, hs, ns) in enumerate(hist):
        gl = hl = 0.0
        nl = 0
        for b in range(len(gs) - 1):
            gl += gs[b]
            hl += hs[b]
            nl += ns[b]
            if nl < MIN_LEAF:
                continue
            if n - nl < MIN_LEAF:
                break
            gr, hr = total_g - gl, total_h - hl
            score = gl * gl / (hl + L2) + gr * gr / (hr + L2) - parent
            if score > best[0]:
                best = (score, f, b)
    return best


def _grow(idx, hist, depth, bins, g, h, sizes, gains):
    """One tree on these rows, splitting on bins: a leaf or [feature, bin, left, right]."""
    total_g = sum(g[i] for i in idx)
    total_h = sum(h[i] for i in idx)
    leaf = -total_g / (total_h + L2) * RATE
    if depth == DEPTH or len(idx) < 2 * MIN_LEAF:
        return leaf
    score, f, b = _best_split(hist, total_g, total_h, len(idx))
    if f < 0:
        return leaf
    gains[f] += score
    col = bins[f]
    left = [i for i in idx if col[i] <= b]
    right = [i for i in idx if col[i] > b]
    hist_left = hist_right = None
    if depth + 1 < DEPTH:  # the children split again: histograms for both, one by subtraction
        if len(left) <= len(right):
            hist_left = _hist(left, bins, g, h, sizes)
            hist_right = _minus(hist, hist_left)
        else:
            hist_right = _hist(right, bins, g, h, sizes)
            hist_left = _minus(hist, hist_right)
    return [f, b, _grow(left, hist_left, depth + 1, bins, g, h, sizes, gains),
            _grow(right, hist_right, depth + 1, bins, g, h, sizes, gains)]


def _route(node, idx: list[int], bins: list[list[int]], margins: list[float]) -> None:
    """Add a tree's nudge to each row's margin."""
    if not isinstance(node, list):
        for i in idx:
            margins[i] += node
        return
    f, b, lo, hi = node
    col = bins[f]
    _route(lo, [i for i in idx if col[i] <= b], bins, margins)
    _route(hi, [i for i in idx if col[i] > b], bins, margins)


def _thresholds(node, edges: list[list[float]]):
    """A tree on bins -> the same tree on feature values."""
    if not isinstance(node, list):
        return round(node, 9)
    f, b, lo, hi = node
    return [f, edges[f][b], _thresholds(lo, edges), _thresholds(hi, edges)]


def _mean_loss(margins: list[float], ys: list[int]) -> float:
    return sum(log_loss(sigmoid(m), y) for m, y in zip(margins, ys, strict=True)) / len(ys)


def fit(rows: Sequence[Moment], valid: Sequence[Moment] = (), trees: int | None = None,
        seed: int = 1, names: list[str] | None = None) -> tuple[Booster, dict]:
    """Grow trees on `rows`, from the market's log-odds. With `valid` moments, stop once their
    log loss hasn't improved for PATIENCE trees and keep the best number of trees; else grow
    `trees` of them (MAX_TREES if None)."""
    names = names or NAMES
    k = len(names)
    columns = [[r.x[f] for r in rows] for f in range(k)]
    edges = [_edges(c, BINS) for c in columns]
    sizes = [len(e) + 1 for e in edges]
    bins = [[bisect_left(e, v) for v in c] for c, e in zip(columns, edges, strict=True)]
    margins = [logit(r.market) for r in rows]
    ys = [r.up for r in rows]
    vbins = [[bisect_left(e, r.x[f]) for r in valid] for f, e in enumerate(edges)]
    vmargins = [logit(r.market) for r in valid]
    vys = [r.up for r in valid]
    every = list(range(len(rows)))
    vevery = list(range(len(valid)))
    rng = random.Random(seed)
    grown, gains_by_tree, losses = [], [], []
    best, best_at = (_mean_loss(vmargins, vys) if valid else math.inf), 0
    limit = MAX_TREES if trees is None else trees
    for m in range(limit):
        p = [sigmoid(z) for z in margins]
        g = [pi - y for pi, y in zip(p, ys, strict=True)]
        h = [pi * (1 - pi) for pi in p]
        sample = sorted(rng.sample(every, max(1, int(len(rows) * SUBSAMPLE))))
        gains = [0.0] * k
        tree = _grow(sample, _hist(sample, bins, g, h, sizes), 0, bins, g, h, sizes, gains)
        grown.append(tree)
        gains_by_tree.append(gains)
        _route(tree, every, bins, margins)
        if valid:
            _route(tree, vevery, vbins, vmargins)
            loss = _mean_loss(vmargins, vys)
            losses.append(loss)
            if loss < best - 1e-12:
                best, best_at = loss, m + 1
            elif m + 1 - best_at >= PATIENCE:
                break
    if valid:
        grown, gains_by_tree = grown[:best_at], gains_by_tree[:best_at]
    importance = [sum(gs[f] for gs in gains_by_tree) for f in range(k)]
    info = {"trees": len(grown), "moments": len(rows),
            "importance": dict(zip(names, importance, strict=True))}
    if valid:
        info.update({"valid_moments": len(valid), "valid_loss": best,
                     "market_valid_loss": _mean_loss([logit(r.market) for r in valid], vys)})
    return Booster(names, [_thresholds(t, edges) for t in grown]), info


def train(moments: Sequence[Moment], seed: int = 1) -> tuple[Booster, dict]:
    """Choose the number of trees on the last VALID_DAYS (grown on the days before them), then
    grow that many on every day."""
    days = sorted({m.day for m in moments})
    held = set(days[-VALID_DAYS:]) if len(days) > VALID_DAYS else set()
    if held:
        first, chosen = fit([m for m in moments if m.day not in held],
                            [m for m in moments if m.day in held], seed=seed)
        n = chosen["trees"]
    else:
        n, chosen = 0, {}
    model, info = fit(moments, trees=n, seed=seed)
    info["chosen"] = {k: v for k, v in chosen.items() if k != "importance"}
    info["days"] = [str(days[0]), str(days[-1])] if days else None
    return model, info


# Walk-forward


def walk_forward(moments: Sequence[Moment], say: Callable[[str], None] = print
                 ) -> tuple[list[Moment], list[float], list[dict]]:
    """Each day from the MIN_TRAIN+1st on, forecast by a model trained only on the days before
    it (refit every STEP days). Returns the forecast moments, the forecasts, and the fits."""
    days = sorted({m.day for m in moments})
    by_day: dict[date, list[Moment]] = defaultdict(list)
    for m in moments:
        by_day[m.day].append(m)
    tested: list[Moment] = []
    probs: list[float] = []
    folds = []
    for k in range(MIN_TRAIN, len(days), STEP):
        train_days, test_days = days[:k], days[k:k + STEP]
        model, info = train([m for d in train_days for m in by_day[d]])
        for d in test_days:
            for m in by_day[d]:
                tested.append(m)
                probs.append(model.prob(m.market, m.x))
        folds.append({"train": [str(train_days[0]), str(train_days[-1])],
                      "test": [str(test_days[0]), str(test_days[-1])], "trees": info["trees"]})
        say(f"  trained on {train_days[0]} to {train_days[-1]} ({info['trees']} trees), "
            f"forecast {test_days[0]} to {test_days[-1]}")
    return tested, probs, folds


def _day_score(rows: Sequence[Moment], probs: Sequence[float]) -> dict:
    n = len(rows)
    ai = sum(log_loss(p, r.up) for r, p in zip(rows, probs, strict=True)) / n
    market = sum(log_loss(r.market, r.up) for r in rows) / n
    return {"moments": n, "windows": len({r.key for r in rows}), "ai_loss": ai,
            "market_loss": market, "trades": trades(rows, probs, AI_RULES.threshold)}


def _brier(pairs) -> float | None:
    pairs = list(pairs)
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs) if pairs else None


def score(rows: Sequence[Moment], probs: Sequence[float]) -> dict | None:
    """The AI against the market on these moments: log loss saved (as a share of the market's,
    two standard errors clustered by window), Brier scores, and trades at each threshold."""
    if not rows:
        return None
    return {"gain": gain(rows, probs, [r.market for r in rows]),
            "brier": {"ai": _brier(zip(probs, (r.up for r in rows), strict=True)),
                      "market": _brier((r.market, r.up) for r in rows)},
            "trades": {str(t): trades(rows, probs, t) for t in THRESHOLDS},
            "moments": len(rows), "windows": len({r.key for r in rows})}


def summarize(moments: Sequence[Moment], tested: Sequence[Moment], probs: Sequence[float],
              folds: list[dict], final: dict, sources: dict,
              horizon: str | None = None) -> dict:
    days = sorted({m.day for m in moments})
    tested_days = sorted({m.day for m in tested})
    recent = set(tested_days[-RECENT:])
    by_day: dict[date, tuple[list, list]] = defaultdict(lambda: ([], []))
    for r, p in zip(tested, probs, strict=True):
        by_day[r.day][0].append(r)
        by_day[r.day][1].append(p)

    def subset(keep: Callable[[Moment], bool]) -> dict | None:
        pairs = [(r, p) for r, p in zip(tested, probs, strict=True) if keep(r)]
        return score([r for r, _ in pairs], [p for _, p in pairs])

    importance = final.get("importance") or {}
    total = sum(importance.values()) or 1.0
    out = {
        "kind": "ai", "horizon": horizon, "made": datetime.now(UTC).isoformat(timespec="seconds"),
        "features": FEATURES, "threshold": AI_RULES.threshold, "thresholds": list(THRESHOLDS),
        "settings": {"depth": DEPTH, "rate": RATE, "max_trees": MAX_TREES, "patience": PATIENCE,
                     "min_leaf": MIN_LEAF, "l2": L2, "subsample": SUBSAMPLE, "bins": BINS,
                     "valid_days": VALID_DAYS, "min_train": MIN_TRAIN, "step": STEP},
        "days": {"count": len(days), "first": str(days[0]) if days else None,
                 "last": str(days[-1]) if days else None,
                 "tested": [str(tested_days[0]), str(tested_days[-1])] if tested_days else None,
                 "tested_count": len(tested_days)},
        "sources": sources,
        "moments": len(moments), "windows": len({m.key for m in moments}),
        "folds": folds,
        "overall": score(tested, probs),
        "horizons": {hz: subset(lambda r, hz=hz: r.horizon == hz)
                     for hz in ((horizon,) if horizon else HORIZONS)},
        "recent": subset(lambda r: r.day in recent),
        "by_day": [{"day": str(d), **_day_score(*by_day[d])} for d in tested_days],
        "model": {"trees": final.get("trees"), "days": final.get("days"),
                  "chosen": final.get("chosen"),
                  "importance": sorted(({"name": n, "share": v / total}
                                        for n, v in importance.items()),
                                       key=lambda e: -e["share"])},
    }
    tone, text = verdict(out)
    out["verdict"] = {"tone": tone, "text": text}
    return out


def verdict(s: dict) -> tuple[str, str]:
    """("ok" | "warn" | "bad", what the walk-forward record says), in plain words."""
    o = s.get("overall")
    if not o:
        return "warn", (f"Not enough days yet: the first forecast needs {MIN_TRAIN} days to "
                        "learn from.")
    g = o["gain"]
    t = o["trades"].get(str(s["threshold"]))
    if g["share"] - g["se2"] > 0 and t and t["mean"] - t["se2"] > 0:
        return "ok", ("On days it hadn't seen, it forecast better than the market and its trades "
                      "made money beyond the noise. Keep watching the paper account.")
    if g["share"] + g["se2"] < 0:
        return "bad", ("On days it hadn't seen, it forecast worse than the market's own price: "
                       "what it learned didn't carry over. No edge.")
    if g["share"] - g["se2"] > 0:
        return "warn", ("It forecast a little better than the market on days it hadn't seen, "
                        "but not by enough to pay the fee reliably.")
    return "warn", ("On days it hadn't seen, it forecast about as well as the market, no better "
                    "beyond the noise. No edge yet; the record grows each day.")


# Saving and loading the model


def save_model(data: Path, model: Booster, info: dict, sources: dict, horizon: str) -> Path:
    """Save one window length's model, where the recorder picks it up."""
    path = model_path(data, horizon)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": VERSION, "horizon": horizon,
               "made": datetime.now(UTC).isoformat(timespec="seconds"),
               "features": model.names, "trees": model.trees, "sources": sources,
               "days": info.get("days"), "moments": info.get("moments"),
               "chosen": info.get("chosen"), "threshold": AI_RULES.threshold}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")))
    os.replace(tmp, path)
    return path


def load_model(path: Path) -> tuple[Booster, dict] | None:
    """The saved model and what it was trained on, or None if there's none (or it's for other
    features)."""
    try:
        payload = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    if payload.get("version") != VERSION or payload.get("features") != NAMES:
        return None
    return Booster(payload["features"], payload["trees"]), {
        k: payload.get(k) for k in ("horizon", "made", "days", "moments", "sources", "chosen")}


# Live: the recorder's side


class Live:
    """The models in the recorder, one per window length: each reloaded when training saves a
    new one, fed each second's quotes and the stream's trades, and asked each open window's
    chance of Up by the model for that window's length."""

    CHECK_EVERY = 60  # seconds between looks at the model file
    KEEP = 120  # seconds of quotes and trades kept
    WATCHED_FROM = 5  # seconds: a window first seen later than this after it opened is skipped

    def __init__(self, folder: Path):
        self.paths = {h: folder / f"model-{h}.json" for h in HORIZONS}
        self.models: dict[str, Booster] = {}
        self.info: dict[str, dict] = {}  # length -> what its model was trained on
        self.mtimes: dict[str, float] = {}
        self.checked = -math.inf
        self.mids: dict[str, dict[int, float]] = {}
        self.trades: dict[str, deque] = defaultdict(deque)  # slug -> (time, qty), recent
        self.totals: dict[str, float] = defaultdict(float)  # slug -> contracts since it opened
        self.first_seen: dict[str, float] = {}  # slug -> when it was first quoted
        self.last_seen: dict[str, float] = {}

    def reload(self, now: float) -> bool:
        """Load each model file that changed (looked at once a minute). True if any loaded."""
        if now - self.checked < self.CHECK_EVERY:
            return False
        self.checked = now
        loaded_any = False
        for h, path in self.paths.items():
            try:
                mtime = path.stat().st_mtime
            except FileNotFoundError:
                for kept in (self.models, self.info, self.mtimes):
                    kept.pop(h, None)
                continue
            if mtime == self.mtimes.get(h):
                continue
            self.mtimes[h] = mtime
            loaded = load_model(path)
            if loaded:
                self.models[h], self.info[h] = loaded
                loaded_any = True
            else:
                self.models.pop(h, None)
                self.info.pop(h, None)
        return loaded_any

    def on_quote(self, slug: str, now: float, bid: float | None, ask: float | None) -> None:
        second = int(now)
        self.first_seen.setdefault(slug, now)
        self.last_seen[slug] = now
        for old in [s for s, seen in self.last_seen.items() if seen < now - 3600]:
            for kept in (self.mids, self.trades, self.totals, self.first_seen, self.last_seen):
                kept.pop(old, None)  # a window over for an hour
        if bid is None or ask is None:
            return
        mids = self.mids.setdefault(slug, {})
        mids[second] = (bid + ask) / 2
        if len(mids) > self.KEEP + 30:
            for s in [s for s in mids if s < second - self.KEEP]:
                del mids[s]

    def on_trades(self, rows: Sequence[dict]) -> None:
        """The stream's trades, as the recorder saves them ({"t", "slug", "h", "qty", ...})."""
        for r in rows:
            if r.get("h") not in HORIZONS:
                continue  # the daily window, say
            self.trades[r["slug"]].append((r["t"], r["qty"]))
            self.totals[r["slug"]] += r["qty"]

    def volume(self, slug: str, now: float) -> float:
        """Contracts traded in the window over the last minute."""
        q = self.trades.get(slug)
        if not q:
            return 0.0
        while q and q[0][0] < now - self.KEEP:
            q.popleft()
        return sum(qty for t, qty in q if now - 60 <= t < now)

    def earlier(self, slug: str, now: float) -> float | None:
        """The market's midpoint a minute ago (or the nearest few seconds before)."""
        mids = self.mids.get(slug) or {}
        for back in range(60, 66):
            if (mid := mids.get(int(now) - back)) is not None:
                return mid
        return None

    def chance(self, now: float, market: WindowMarket, prints: Mapping[int, float],
               second: int) -> float | None:
        """Its chance of Up for this window now, with the feed known up to `second`; None
        without a model, a quote or the feed, or outside the moments it learned from."""
        model = self.models.get(market.horizon)
        if model is None:
            return None
        x = self.moment(now, market, prints, second)
        if x is None:
            return None
        return model.prob((market.best_bid + market.best_ask) / 2, x)

    def moment(self, now: float, market: WindowMarket, prints: Mapping[int, float],
               second: int) -> list[float] | None:
        """This window's FEATURES now, as `window_moments` makes them from history."""
        bid, ask = market.best_bid, market.best_ask
        if market.price_to_beat is None or bid is None or ask is None:
            return None
        if market.horizon not in HORIZONS or not (0 < bid < 1 and 0 < ask < 1):
            return None
        if now - market.start < MIN_ELAPSED or market.end - now < MIN_LEFT:
            return None
        if self.first_seen.get(market.slug, math.inf) - market.start > self.WATCHED_FROM:
            return None  # its trades so far weren't all seen (the recorder started late)
        pace = trade_pace(self.volume(market.slug, now), self.totals.get(market.slug, 0.0),
                          now - market.start)
        x = features(market.horizon, market.end, now, market.price_to_beat, bid, ask, prints,
                     second, lambda lookback: realized_sigma(prints, second, lookback),
                     self.earlier(market.slug, now), pace)
        return None if x is None else [x[n] for n in NAMES]


# The report


def _c(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x * 100:+.{digits}f}c"


def _t(st: dict | None) -> str:
    if not st:
        return "no trades"
    return f"{_c(st['mean'])} +- {st['se2'] * 100:.2f}c a contract, {st['n']} trades, won " \
           f"{st['won'] * 100:.1f}%"


def _g(st: dict | None) -> str:
    if not st:
        return "-"
    g = st["gain"]
    return f"{g['share'] * 100:+.2f}% +- {g['se2'] * 100:.2f}% less log loss than the market " \
           f"({st['moments']:,} moments, {st['windows']:,} windows)"


def render(s: dict) -> str:
    lines = ["The AI: boosted trees on the market's own price, judged walk-forward", ""]
    d = s["days"]
    lines.append(f"Learned from {s['moments']:,} moments of {s['windows']:,} windows, "
                 f"{d['first']} to {d['last']} ({d['count']} days).")
    if not s.get("overall"):
        lines += ["", verdict(s)[1]]
        return "\n".join(lines)
    lines.append(f"Forecast walk-forward: {d['tested'][0]} to {d['tested'][1]} "
                 f"({d['tested_count']} days), each by a model trained only on days before it.")
    lines += ["", "On days it hadn't seen", f"  all      {_g(s['overall'])}"]
    for hz in s["horizons"]:
        lines.append(f"  {hz:<8} {_g(s['horizons'].get(hz))}")
    lines.append(f"  last {RECENT} days {_g(s['recent'])}")
    b = s["overall"]["brier"]
    lines.append(f"  Brier: AI {b['ai']:.4f}, market {b['market']:.4f} (lower is better)")
    lines += ["", "Traded (strategy.decide, first moment a window, held to settlement):"]
    for t in THRESHOLDS:
        mark = "  <- the paper account" if t == s["threshold"] else ""
        lines.append(f"  {t * 100:.0f}c threshold  {_t(s['overall']['trades'].get(str(t)))}{mark}")
    lines += ["", "Day by day (log loss: lower is better)"]
    for r in s["by_day"]:
        lines.append(f"  {r['day']}  AI {r['ai_loss']:.4f}  market {r['market_loss']:.4f}  "
                     f"{_t(r['trades'])}")
    m = s["model"]
    lines += ["", f"The model saved for live trading: {m['trees']} trees, trained on "
              f"{m['days'][0]} to {m['days'][1]}." if m.get("days") else ""]
    if m["importance"]:
        lines.append("What its trees split on most (share of the gain):")
        for e in m["importance"]:
            if e["share"] > 0:
                lines.append(f"  {e['name']:<11} {e['share'] * 100:5.1f}%  {FEATURES[e['name']]}")
    lines += ["", verdict(s)[1]]
    return "\n".join(lines)


def run(data: Path, horizon: str, say: Callable[[str], None] = print) -> dict:
    """For one window length: build its moments, walk forward, train on everything, save its
    model. Returns the report's summary."""
    say(f"Building the {horizon} moments")
    moments, sources = build(data, say, (horizon,))
    say(f"  {len(moments):,} moments")
    say("Walking forward")
    tested, probs, folds = walk_forward(moments, say)
    say("Training on every day")
    final: dict = {}
    if moments:
        model, final = train(moments)
        path = save_model(data, model, final, sources, horizon)
        say(f"  {final['trees']} trees, saved {path}")
    return summarize(moments, tested, probs, folds, final, sources, horizon)


def analyze(data: Path, say: Callable[[str], None] = print, horizon: str = "15m") -> dict:
    """`run` for one window length, holding data/.ai.lock so the app and the history job don't
    train at once."""
    try:
        held = hold(data / ".ai.lock")
    except AlreadyRunning:
        raise RuntimeError("the AI is already training (the history job or the app)") from None
    try:
        return run(data, horizon, say)
    finally:
        held.close()


def needs_training(data: Path, horizon: str) -> bool:
    """Is there a day of windows or of the tape this length's model hasn't learned from?"""
    from polybtc import tape

    loaded = load_model(model_path(data, horizon))
    windows, tapes = days_with(data, "windows"), tape.tape_days(data)
    latest = {"windows": str(windows[-1]) if windows else None,
              "tape": str(tapes[-1]) if tapes else None}
    return loaded is None or loaded[1].get("sources") != latest


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "ai", summary, text)


def update(data: Path, say: Callable[[str], None] = print) -> bool:
    """For the history job: retrain each window length's model, and save its report, when
    there's new data for it. True if it retrained any."""
    done = False
    for horizon in HORIZONS:
        if not needs_training(data, horizon):
            continue
        try:
            summary = analyze(data, say, horizon)
        except RuntimeError as e:
            say(f"  {e}")
            return done
        save(data, summary, render(summary))
        done = True
    return done


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--if-new", action="store_true",
                        help="only if there's data a model hasn't learned from")
    add_length_arg(parser)
    args = parser.parse_args(argv)
    say = lambda line: print(line, flush=True)  # noqa: E731
    for horizon in lengths(args.length):
        if args.if_new and not needs_training(args.data, horizon):
            print(f"The {horizon} model has learned from every day there is.")
            continue
        try:
            summary = analyze(args.data, say, horizon)
        except RuntimeError as e:
            raise SystemExit(str(e)) from None
        text = render(summary)
        print()
        print(text)
        print(f"\nSaved {save(args.data, summary, text)}")


if __name__ == "__main__":
    main()
