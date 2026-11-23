"""polybtc-indicators: do chart indicators predict BTC Up or Down better than the market does?

An indicator only makes money here if it knows something the market's own price doesn't, by
more than the taker fee (up to 2.4c a contract at 50c). So each one is judged by what it adds
to the market's price, not by whether it predicts the outcome at all (anything correlated with
BTC's recent moves does, and the market already knows BTC's recent moves).

The data: every 5- and 15-minute window in the downloaded history, at every whole minute before
its end (as `calibrate.day_points`): what buying each side cost then (minute prices, read as of
the minute's end), and these indicators, from what was known then:

- on BTC's official 1-second price (the feed the windows settle on, up to the second before;
  the live charts show the same line), all signed so that positive points to Up:
    gap        the price against the price to beat, in standard deviations of what's left
               (the heart of the fair-value model: the market prices this)
    mom_10s, mom_1m, mom_5m, mom_15m, mom_1h   momentum: the move over that span, in standard
               deviations
    rsi        RSI(14) on one-minute closes, (RSI - 50) / 50
    macd       MACD(12, 26, 9) histogram on one-minute closes, in standard deviations
    ema_cross  EMA(9) - EMA(21) on one-minute closes, in standard deviations
    bollinger  where the price sits in its Bollinger band (20 one-minute closes, 2 sd)
    stoch      where the price sits in its 15-minute high-low range, -0.5 to 0.5
- on the market's own chart:
    market_mom the market's move in log-odds over the last minute (under- or over-reaction)
    flow_1m    from the trade tape: contracts bought minus sold (taker's guessed side, in Up
               terms) over the last minute, as a share of all traded
    flow_all   the same since the window opened
- context:
    last       how the previous window of the same length ended (+1 Up, -1 Down)
    calm_x     volatility now (15 min) against the last hour, times the market's log-odds: does
               the market over- or under-react when BTC is unusually calm or wild?

How each is judged (days split as everywhere: the first two thirds explore, the rest check):
1. Alone: a logistic model of the outcome on the market's log-odds plus the indicator, fitted on
   explore days, against the same model without it (which already corrects the market's own
   biases, like overpriced long shots). Judged on check days by log loss: the share by which it
   beats the market alone, with two standard errors clustered by window.
2. Traded: the fitted model's chance in `strategy.decide` (the paper trader's rule): buy the
   first time in a window that a side's chance beats its price plus fee by the threshold
   (chosen on explore days), held to settlement. Judged on check days.
3. Together: all the indicators in one model (ridge-penalized), judged the same way.

    uv run polybtc-indicators     prints the report, saves data/reports/indicators-DATE.txt and
                                  indicators-latest.json (the app's Research page)
"""

from __future__ import annotations

import argparse
import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from polybtc.calibrate import MinuteVol, split_days
from polybtc.history import days_with, load_index, load_windows
from polybtc.split import add_length_arg, lengths, run_reports
from polybtc.strategy import Rules, decide

HORIZONS = ("5m", "15m")
FEATURES = {
    "gap": "BTC against the price to beat, in sd of what's left",
    "mom_10s": "BTC's move over the last 10 s",
    "mom_1m": "BTC's move over the last minute",
    "mom_5m": "BTC's move over the last 5 minutes",
    "mom_15m": "BTC's move over the last 15 minutes",
    "mom_1h": "BTC's move over the last hour",
    "rsi": "RSI(14), one-minute closes",
    "macd": "MACD(12, 26, 9) histogram",
    "ema_cross": "EMA(9) minus EMA(21)",
    "bollinger": "position in the Bollinger band (20, 2)",
    "stoch": "position in the 15-minute high-low range",
    "market_mom": "the market's own move over the last minute",
    "flow_1m": "net buying of Up on the tape, last minute",
    "flow_all": "net buying of Up on the tape, since the window opened",
    "last": "how the previous window ended",
    "calm_x": "volatility now against the last hour, times the market's view",
}
THRESHOLDS = (0.01, 0.02, 0.03, 0.05)  # dollars of edge per contract after the fee
L2 = 1.0  # ridge penalty, on standardized indicators
ENOUGH = 100  # check-day trades before a trading result is more than a first look
CLIP = 1e-4


def logit(p: float) -> float:
    p = min(1 - CLIP, max(CLIP, p))
    return math.log(p / (1 - p))


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1 / (1 + math.exp(-z))
    e = math.exp(z)
    return e / (1 + e)


@dataclass
class Row:
    day: date
    key: str  # the window
    horizon: str
    left: int
    up: int
    up_price: float
    down_price: float
    fee: float
    market: float  # the market's P(Up): halfway between Up's ask and its bid
    x: dict[str, float]


# Indicators


def _ema(values: Sequence[float], n: int) -> list[float]:
    alpha = 2 / (n + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + alpha * (v - out[-1]))
    return out


def chart_indicators(prints: dict[int, float], now: int, sigma: float) -> dict[str, float] | None:
    """The BTC chart's indicators at `now` (the newest feed second known), from one-minute
    closes and a few spot moves. None if the feed has holes there."""
    closes = []
    for k in range(60, -1, -1):
        price = prints.get(now - 60 * k)
        if price is None:
            return None
        closes.append(price)
    p = closes[-1]

    def move(seconds: int) -> float | None:
        before = prints.get(now - seconds)
        return None if before is None else (p - before) / (sigma * math.sqrt(seconds))

    moves = {f"mom_{name}": move(s) for name, s in
             (("10s", 10), ("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600))}
    if any(v is None for v in moves.values()):
        return None
    unit = sigma * math.sqrt(60)  # a typical one-minute move
    changes = [b - a for a, b in zip(closes[-15:-1], closes[-14:], strict=True)]
    gains = sum(c for c in changes if c > 0)
    losses = -sum(c for c in changes if c < 0)
    rsi = 50.0 if gains + losses == 0 else 100 * gains / (gains + losses)
    macd_line = [a - b for a, b in zip(_ema(closes, 12), _ema(closes, 26), strict=True)]
    signal = _ema(macd_line, 9)
    ema9, ema21 = _ema(closes, 9)[-1], _ema(closes, 21)[-1]
    last20 = closes[-20:]
    mean20 = sum(last20) / 20
    sd20 = math.sqrt(sum((c - mean20) ** 2 for c in last20) / 20)
    last15 = closes[-16:]
    high, low = max(last15), min(last15)
    return {
        **moves,
        "rsi": (rsi - 50) / 50,
        "macd": (macd_line[-1] - signal[-1]) / unit,
        "ema_cross": (ema9 - ema21) / unit,
        "bollinger": 0.0 if sd20 == 0 else (p - mean20) / (2 * sd20),
        "stoch": 0.0 if high == low else (p - low) / (high - low) - 0.5,
    }


def tape_flows(data: Path, days: Sequence[date], say: Callable[[str], None],
               horizons: Sequence[str] = HORIZONS) -> dict[str, dict]:
    """From the trade tape: per window, per minute since it opened, [bought Up, sold Up]
    contracts by the taker's guessed side. Empty without the tape."""
    from polybtc import tape

    flows: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    wanted = {str(d) for d in days}
    for day in tape.tape_days(data):
        if not ({str(day - timedelta(days=1)), str(day)} & wanted):
            continue
        for pr in tape.read_tape(tape.tape_dir(data) / f"{day}.csv.gz"):
            if pr.horizon not in horizons or not pr.side:
                continue
            minute = int((pr.t - pr.start) // 60)
            flows[pr.key][minute][0 if pr.side == "b" else 1] += pr.qty
        say(f"  tape {day}: read")
    return flows


def _flow(window: dict[int, list[float]] | None, minutes: range) -> float:
    if not window:
        return 0.0
    bought = sum(window[m][0] for m in minutes if m in window)
    sold = sum(window[m][1] for m in minutes if m in window)
    return 0.0 if bought + sold == 0 else (bought - sold) / (bought + sold)


def day_rows(day: date, windows: list[dict], previous: dict[str, str], prints: dict[int, float],
             vol: MinuteVol, flows: dict[str, dict],
             horizons: Sequence[str] = HORIZONS) -> list[Row]:
    """Every whole-minute moment of the day's settled 5m and 15m windows, with its indicators."""
    rows = []
    for w in sorted(windows, key=lambda w: w["start"]):
        if w.get("h") not in horizons or not w.get("outcome") or w.get("to_beat") is None:
            continue
        prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
        before = previous.get(f"{w['h']}-{w['start'] - (w['end'] - w['start'])}")
        key = f"{w['h']}-{w['start']}"
        for t in range(w["start"] + 60, w["end"], 60):
            up_price, down_price = prices.get(t - 60, (None, None))
            if up_price is None or down_price is None or not (0 < up_price < 1) or \
                    not (0 < down_price < 1):
                continue
            now = t - 1  # at moment t the feed has reached the second before
            sigma = vol.sigma(now, 3600) or vol.sigma(now, 7200)
            short = vol.sigma(now, 900)
            if not sigma or prints.get(now) is None:
                continue
            chart = chart_indicators(prints, now, sigma)
            if chart is None:
                continue
            market = (up_price + 1 - down_price) / 2
            earlier = prices.get(t - 120)
            market_mom = 0.0
            if earlier and earlier[0] is not None and earlier[1] is not None:
                market_mom = logit(market) - logit((earlier[0] + 1 - earlier[1]) / 2)
            left = w["end"] - t
            minute = (t - w["start"]) // 60
            window_flows = flows.get(key)
            x = {
                "gap": (prints[now] - w["to_beat"]) / (sigma * math.sqrt(left)),
                **chart,
                "market_mom": market_mom,
                "flow_1m": _flow(window_flows, range(minute - 1, minute)),
                "flow_all": _flow(window_flows, range(0, minute)),
                "last": 0.0 if before is None else (1.0 if before == "up" else -1.0),
                "calm_x": (math.log(short / sigma) if short else 0.0) * logit(market),
            }
            rows.append(Row(day, key, w["h"], left, int(w["outcome"] == "up"), up_price,
                            down_price, w.get("fee", 0.095), market, x))
    return rows


def build(data: Path, say: Callable[[str], None] = print,
          horizons: Sequence[str] = HORIZONS) -> tuple[list[Row], bool]:
    """The dataset: every day with both the feed and windows. Returns the rows and whether the
    trade tape was there for the flow indicators."""
    have = sorted(set(days_with(data, "index")) & set(days_with(data, "windows")))
    flows = tape_flows(data, have, say, horizons)
    rows: list[Row] = []
    for day in have:
        prints = {**load_index(data, day - timedelta(days=1)), **load_index(data, day)}
        windows = load_windows(data, day)
        previous = {f"{w['h']}-{w['start']}": w["outcome"]
                    for d in (day - timedelta(days=1), day) for w in load_windows(data, d)
                    if w.get("outcome")}
        if not prints or not windows:
            continue
        vol = MinuteVol(prints, min(prints), max(prints))
        got = day_rows(day, windows, previous, prints, vol, flows, horizons)
        rows += got
        say(f"  {day}: {len(got):,} moments")
    return rows, bool(flows)


# Fitting


def fit_logistic(xs: list[list[float]], ys: list[int], l2: float = L2,
                 iterations: int = 30) -> tuple[list[float], list[float]]:
    """Logistic regression by Newton's method, a ridge penalty on all but the first (intercept)
    weight. Returns the weights and their standard errors (from the penalized Hessian, so they
    ignore that moments of one window aren't independent)."""
    k = len(xs[0])
    w = [0.0] * k
    hess: list[list[float]] = []
    for _ in range(iterations):
        grad = [0.0] * k
        hess = [[0.0] * k for _ in range(k)]
        for x, y in zip(xs, ys, strict=True):
            p = sigmoid(sum(a * b for a, b in zip(w, x, strict=True)))
            r, s = p - y, p * (1 - p)
            for i in range(k):
                grad[i] += r * x[i]
                sx = s * x[i]
                row = hess[i]
                for j in range(i, k):
                    row[j] += sx * x[j]
        for i in range(k):
            for j in range(i):
                hess[i][j] = hess[j][i]
            if i:
                grad[i] += l2 * w[i]
                hess[i][i] += l2
        step = _solve(hess, grad)
        w = [a - b for a, b in zip(w, step, strict=True)]
        if max(abs(s) for s in step) < 1e-9:
            break
    inverse = _invert(hess)
    return w, [math.sqrt(max(0.0, inverse[i][i])) for i in range(k)]


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        if abs(m[col][col]) < 1e-12:
            continue
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


def _invert(a: list[list[float]]) -> list[list[float]]:
    n = len(a)
    columns = [_solve(a, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return [[columns[j][i] for j in range(n)] for i in range(n)]


@dataclass
class Model:
    """A fitted logistic model on the market's log-odds and some indicators (standardized with
    explore days' means and spreads)."""

    names: list[str]
    means: list[float]
    sds: list[float]
    weights: list[float]
    errors: list[float]

    def design(self, row: Row) -> list[float]:
        return [1.0, logit(row.market)] + [(row.x[n] - m) / s for n, m, s in
                                           zip(self.names, self.means, self.sds, strict=True)]

    def prob(self, row: Row) -> float:
        return sigmoid(sum(a * b for a, b in zip(self.weights, self.design(row), strict=True)))


def fit(rows: Sequence[Row], names: list[str]) -> Model:
    means, sds = [], []
    for n in names:
        values = [r.x[n] for r in rows]
        mean = sum(values) / len(values)
        sd = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values)) or 1.0
        means.append(mean)
        sds.append(sd)
    model = Model(names, means, sds, [], [])
    weights, errors = fit_logistic([model.design(r) for r in rows], [r.up for r in rows])
    model.weights, model.errors = weights, errors
    return model


def log_loss(p: float, up: int) -> float:
    p = min(1 - CLIP, max(CLIP, p))
    return -math.log(p if up else 1 - p)


def gain(rows: Sequence[Row], probs: Sequence[float], base: Sequence[float]) -> dict:
    """How much better one set of forecasts (`probs`) does than another (`base`) on these rows:
    log loss saved per forecast, as a share of the base's, with two standard errors clustered
    by window."""
    per: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for r, p, b in zip(rows, probs, base, strict=True):
        acc = per[r.key]
        acc[0] += log_loss(b, r.up)
        acc[1] += log_loss(p, r.up)
        acc[2] += 1
    total_base = sum(a[0] for a in per.values())
    n = sum(a[2] for a in per.values())
    saved = [(a[0] - a[1]) for a in per.values()]
    mean = sum(saved) / n
    windows = len(saved)
    # cluster-robust: the spread of per-window totals around their expected share
    resid = [s - mean * a[2] for s, a in zip(saved, per.values(), strict=True)]
    se = math.sqrt(sum(x * x for x in resid) * windows / max(1, windows - 1)) / n
    base_mean = total_base / n
    return {"share": mean / base_mean, "se2": 2 * se / base_mean, "forecasts": n,
            "windows": windows, "base_loss": base_mean}


def trades(rows: Sequence[Row], probs: Sequence[float], threshold: float) -> dict | None:
    """The paper trader's rule on the model's chances: each window's first moment where a
    side's chance beats its price plus fee by `threshold`, held to settlement."""
    rules = Rules(threshold=threshold)
    done, pnls, won = set(), [], 0
    for r, p in sorted(zip(rows, probs, strict=True), key=lambda rp: (rp[0].key, -rp[0].left)):
        if r.key in done:
            continue
        d = decide(p, r.up_price, r.down_price, r.fee, rules, r.left)
        if d is None:
            continue
        done.add(r.key)
        win = (r.up == 1) == (d.side == "up")
        won += win
        pnls.append((1.0 if win else 0.0) - d.price - d.fee)
    if not pnls:
        return None
    n = len(pnls)
    mean = sum(pnls) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in pnls) / max(1, n - 1))
    return {"n": n, "won": won / n, "mean": mean, "se2": 2 * sd / math.sqrt(n),
            "total": sum(pnls)}


def judge(explore: list[Row], check: list[Row], model: Model,
          base: tuple[list[float], list[float]]) -> dict:
    """Forecast gain on check days against the base forecasts (explore, check), and trading:
    the threshold chosen on explore days, the result on check days."""
    pe = [model.prob(r) for r in explore]
    pc = [model.prob(r) for r in check]
    tried = {t: trades(explore, pe, t) for t in THRESHOLDS}
    usable = [t for t, s in tried.items() if s and s["n"] >= ENOUGH]
    chosen = max(usable, key=lambda t: tried[t]["mean"]) if usable else None
    return {"check_gain": gain(check, pc, base[1]) if check else None,
            "explore_gain": gain(explore, pe, base[0]),
            "threshold": chosen,
            "explore_trades": tried[chosen] if chosen is not None else None,
            "check_trades": trades(check, pc, chosen) if chosen is not None and check
            else None}


# The report


def analyze(data: Path, say: Callable[[str], None] = print, horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None)."""
    horizons = (horizon,) if horizon else HORIZONS
    rows, tape_there = build(data, say, horizons)
    days = sorted({r.day for r in rows})
    out: dict = {"kind": "indicators", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds"),
                 "days": {"count": len(days)}, "features": FEATURES, "tape": tape_there,
                 "enough": ENOUGH, "horizons": {}}
    if not rows:
        return out
    explore_days, check_days = split_days(days)
    explore_set = set(explore_days)
    out["days"].update({"first": str(days[0]), "last": str(days[-1]),
                        "explore": [str(explore_days[0]), str(explore_days[-1])],
                        "check": [str(check_days[0]), str(check_days[-1])] if check_days
                        else None})
    names = [n for n in FEATURES if tape_there or not n.startswith("flow")]
    for length in horizons:
        mine = [r for r in rows if r.horizon == length]
        explore = [r for r in mine if r.day in explore_set]
        check = [r for r in mine if r.day not in explore_set]
        if not explore:
            continue
        say(f"  fitting {length}: {len(explore):,} explore moments, {len(check):,} check")
        base_model = fit(explore, [])
        base = ([base_model.prob(r) for r in explore], [base_model.prob(r) for r in check])
        raw = ([r.market for r in explore], [r.market for r in check])
        result: dict = {"explore_moments": len(explore), "check_moments": len(check),
                        "market": {"weights": base_model.weights,
                                   **judge(explore, check, base_model, raw)},
                        "single": [], "combined": None}
        for name in names:
            model = fit(explore, [name])
            result["single"].append({
                "name": name, "coef": model.weights[2], "z": model.weights[2] / model.errors[2]
                if model.errors[2] else None, **judge(explore, check, model, base)})
        say(f"  fitting {length}: all together")
        combined = fit(explore, names)
        result["combined"] = {"weights": dict(zip(["intercept", "market"] + names,
                                                  combined.weights, strict=True)),
                              **judge(explore, check, combined, base)}
        out["horizons"][length] = result
    return out


def _pct(g: dict | None) -> str:
    if not g:
        return "-"
    return f"{g['share'] * 100:+.2f}% ± {g['se2'] * 100:.2f}%"


def _trade(s: dict | None) -> str:
    if not s:
        return "-"
    return f"{s['n']:>4} {s['mean'] * 100:+.2f}c ± {s['se2'] * 100:.2f}c"


def render(s: dict) -> str:
    out = ["Chart indicators: do they add to the market's own price?", ""]
    d = s["days"]
    if not d["count"]:
        return "\n".join(out + ["No history yet: uv run polybtc-history"])
    out.append(f"Days: {d['count']}, {d['first']} to {d['last']} (explore {d['explore'][0]} to "
               f"{d['explore'][1]}" + (f", check {d['check'][0]} to {d['check'][1]})"
                                      if d["check"] else ")"))
    if not s.get("tape"):
        out.append("No trade tape, so no flow indicators (uv run polybtc-tape download).")
    out.append("Forecast gain: log loss saved against the market's price (itself recalibrated on "
               "explore days), on check days. Positive = better than the market.")
    out.append("Traded: buy when the model's chance beats the price plus fee by the threshold "
               "chosen on explore days; check-day trades, per contract.")
    for horizon, h in s["horizons"].items():
        out.append("")
        out.append(f"{horizon} windows: {h['explore_moments']:,} explore moments, "
                   f"{h['check_moments']:,} check")
        m = h["market"]
        threshold = "-" if m["threshold"] is None else f"{m['threshold'] * 100:.0f}c"
        out.append(f"  {'the market recalibrated, against its raw price':<46}"
                   f"{_pct(m['check_gain']):>22}  traded {_trade(m['check_trades'])} "
                   f"(threshold {threshold})")
        out.append(f"  {'indicator':<34}{'z (explore)':>10}  {'forecast gain, check':>22}  "
                   f"{'traded, check':>22}")
        for r in sorted(h["single"], key=lambda r: -(r["check_gain"] or {}).get("share", -9)):
            z = "-" if r["z"] is None else f"{r['z']:+.1f}"
            out.append(f"  {r['name']:<34}{z:>10}  {_pct(r['check_gain']):>22}  "
                       f"{_trade(r['check_trades']):>22}")
        c = h["combined"]
        out.append(f"  {'all together':<34}{'':>10}  {_pct(c['check_gain']):>22}  "
                   f"{_trade(c['check_trades']):>22}")
    out.append("")
    out.append("z: the indicator's weight over its standard error on explore days (overstated: "
               "a window's moments aren't independent). An indicator helps only if its check-day "
               "gain is above zero by more than its ±, and trading it needs that gain to beat the "
               "fee too.")
    return "\n".join(out)


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "indicators", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data"))
    add_length_arg(parser)
    args = parser.parse_args(argv)
    run_reports(args.data, lengths(args.length), analyze, render, "indicators",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
