"""polybtc-calibrate: how good is the fair-value model? Tested on the downloaded history.

Run polybtc-history first. For every past window, at each whole minute before its end, each
model gives P(Up) from what was known then: the index up to the second before, and the
volatility before that. That forecast is compared with how the window ended, and with what
the market charged at about the same moment.

What it reports:
- Feed check: the feed's value a second before each start and end should be the official
  price there, to the cent.
- Brier score: the mean of (forecast - outcome)^2, where the outcome is 1 for Up and 0 for
  Down. 0 is perfect, and always saying 50% scores 0.25. Lower is better. The market's own
  forecast (the middle of what Up and Down cost) is scored on the same moments.
- Calibration: grouped by forecast, how often Up actually won. A well-calibrated model's 70%
  forecasts win about 70% of the time.
- Trades: buy whichever side a model thinks is cheap by more than a threshold after the
  fee, at most once per window, and hold it to settlement. One contract each.

The days are split: the earlier two thirds ("explore") for choosing between models, the last
third ("check") to see whether that choice holds on days it wasn't chosen on.

Caveats on the trades: the market's prices are once-a-minute history taken near the end of
each minute, and they appear to reflect BTC's moves up to ~20 seconds beyond what the model
sees, which handicaps the model. Order sizes aren't known, and a real order takes time to
reach the exchange. Any profit here is a reason to paper trade, not money.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from polybtc.fairvalue import MODELS, Model, min_changes, official_price
from polybtc.history import DATA_DIR, days_with, load_index, load_windows
from polybtc.split import LENGTH_NAMES, add_length_arg, lengths
from polybtc.strategy import Rules, decide

THRESHOLDS = (0.02, 0.05, 0.10)  # dollars of edge per contract, after the fee
EXPLORE_SHARE = 2 / 3


class MinuteVol:
    """`realized_sigma` for many moments at once, from running sums of squared one-minute
    changes. Gives the same answers for the same prints."""

    def __init__(self, prints: Mapping[int, float], start: int, end: int):
        self.first = start - start % 60
        self.squares = [0.0]
        self.counts = [0]
        before = prints.get(self.first - 60)
        for mark in range(self.first, end + 1, 60):
            price = prints.get(mark)
            ok = price is not None and before is not None
            self.squares.append(self.squares[-1] + ((price - before) ** 2 if ok else 0.0))
            self.counts.append(self.counts[-1] + ok)
            before = price

    def sigma(self, now: int, lookback: int) -> float | None:
        i = (now - now % 60 - self.first) // 60  # the latest whole minute
        if i < 0 or i + 1 >= len(self.squares):
            return None
        lo = max(0, i + 1 - lookback // 60)
        n = self.counts[i + 1] - self.counts[lo]
        if n < min_changes(lookback):
            return None
        return math.sqrt((self.squares[i + 1] - self.squares[lo]) / n / 60)


@dataclass(frozen=True)
class Point:
    """One forecast: a window, a moment, each model's P(Up), and what the market charged."""

    day: date
    slug: str
    horizon: str
    left: int  # seconds until the window ends
    up: int  # 1 if the window settled Up, else 0
    probs: dict[str, float]
    up_price: float | None  # what buying Up cost then
    down_price: float | None  # what buying Down cost then
    fee: float

    @property
    def market(self) -> float | None:
        """The market's P(Up): halfway between Up's ask and its bid (1 - Down's ask)."""
        if self.up_price is None or self.down_price is None:
            return None
        return (self.up_price + 1 - self.down_price) / 2


def day_points(
    day: date,
    windows: Iterable[dict],
    prints: Mapping[int, float],
    vol: MinuteVol,
    models: Sequence[Model],
    horizons: Sequence[str] = ("5m", "15m"),
) -> Iterator[Point]:
    """Every whole-minute forecast for the day's settled windows. A moment counts only if
    every model can forecast it, so all are scored on the same moments."""
    lookbacks = {lookback for model in models for lookback in model.lookbacks}
    for w in windows:
        if not w.get("outcome") or w.get("to_beat") is None or w.get("h") not in horizons:
            continue
        prices = {ts: (up, down) for ts, up, down in w.get("prices") or []}
        for t in range(w["start"] + 60, w["end"], 60):
            now = t - 1  # at moment t the index has reached the second before
            price_now = prints.get(now)
            if price_now is None:
                continue
            probs = {}
            sigmas = {lookback: vol.sigma(now, lookback) for lookback in lookbacks}
            for model in models:
                sigma = model.combine(sigmas.get)
                if sigma is None:
                    break
                probs[model.name] = model.prob_up(w["end"], now, price_now, w["to_beat"],
                                                  sigma, prints)
            else:
                # The point labeled with the minute before was taken near moment t
                up_price, down_price = prices.get(t - 60, (None, None))
                yield Point(day, w["slug"], w["h"], w["end"] - t, int(w["outcome"] == "up"),
                            probs, up_price, down_price, w.get("fee", 0.095))


def feed_gaps(windows: Iterable[dict], prints: Mapping[int, float]) -> list[float]:
    """How far the feed's value a second before each start and end is from the official
    price there. They should be equal."""
    gaps = []
    for w in windows:
        for when, official in ((w["start"], w.get("to_beat")), (w["end"], w.get("settle"))):
            ours = official_price(prints, when)
            if official is not None and ours is not None:
                gaps.append(abs(ours - official))
    return gaps


def brier(pairs: Iterable[tuple[float, int]]) -> float | None:
    pairs = list(pairs)
    if not pairs:
        return None
    return sum((p - o) ** 2 for p, o in pairs) / len(pairs)


def calibration_of(points: Sequence[Point], forecast, bins: int = 10) -> list[tuple]:
    """(low, high, forecasts, mean forecast, share that won Up) for each forecast range, for
    any forecast (a function of a point)."""
    rows = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        inside = [p for p in points
                  if (q := forecast(p)) is not None and (lo <= q < hi or (hi == 1 and q == 1))]
        if inside:
            rows.append((lo, hi, len(inside), sum(forecast(p) for p in inside) / len(inside),
                         sum(p.up for p in inside) / len(inside)))
    return rows


def calibration(points: Sequence[Point], name: str, bins: int = 10) -> list[tuple]:
    return calibration_of(points, lambda p: p.probs[name], bins)


@dataclass(frozen=True)
class Trade:
    slug: str
    side: str
    price: float
    fee: float
    won: bool

    @property
    def pnl(self) -> float:
        return (1.0 if self.won else 0.0) - self.price - self.fee


def trades(points: Sequence[Point], name: str, threshold: float) -> list[Trade]:
    """The first moment in each window where the trading rule (`strategy.decide`) buys."""
    rules = Rules(threshold=threshold)
    out, traded = [], set()
    for p in sorted(points, key=lambda p: (p.slug, -p.left)):
        if p.slug in traded:
            continue
        d = decide(p.probs[name], p.up_price, p.down_price, p.fee, rules, p.left)
        if d:
            won = p.up == 1 if d.side == "up" else p.up == 0
            out.append(Trade(p.slug, d.side, d.price, d.fee, won))
            traded.add(p.slug)
    return out


def trade_stats(ts: Sequence[Trade]) -> dict | None:
    """Count, share won, average cost, mean P&L with two standard errors, and the total."""
    if not ts:
        return None
    pnls = [t.pnl for t in ts]
    mean = sum(pnls) / len(pnls)
    sd = math.sqrt(sum((x - mean) ** 2 for x in pnls) / max(1, len(pnls) - 1))
    return {"n": len(ts), "won": sum(t.won for t in ts) / len(ts),
            "cost": sum(t.price for t in ts) / len(ts), "mean": mean,
            "se2": 2 * sd / math.sqrt(len(pnls)), "total": sum(pnls)}


def _pnl_line(ts: Sequence[Trade] | dict | None) -> str:
    stats = trade_stats(ts) if isinstance(ts, list | tuple) else ts
    if not stats:
        return f"{0:>7}  {'-':>5}  {'-':>8}  {'-':>15}  {'-':>9}"
    return (f"{stats['n']:>7,}  {stats['won']:>5.0%}  {stats['cost'] * 100:>7.1f}c  "
            f"{stats['mean'] * 100:>+6.2f}c ±{stats['se2'] * 100:>5.2f}c  "
            f"${stats['total']:>+8.2f}")


def _bins(rows: list[tuple]) -> list[dict]:
    return [{"lo": lo, "hi": hi, "n": n, "said": said, "won": won}
            for lo, hi, n, said, won in rows]


def split_days(days: Sequence[date]) -> tuple[list[date], list[date]]:
    days = sorted(days)
    if len(days) < 3:
        return list(days), []
    cut = math.ceil(len(days) * EXPLORE_SHARE)
    return days[:cut], days[cut:]


BY_LEFT = (("5m", [(240, 240), (180, 180), (120, 120), (60, 60)]),
           ("15m", [(601, 900), (301, 600), (121, 300), (60, 120)]))


def summarize(points: Sequence[Point], gaps: Sequence[float], days: Sequence[date],
              models: Sequence[Model], horizon: str | None = None) -> dict:
    """Everything the report says, as plain data (what the app draws), for one window length
    (or both, when `horizon` is None)."""
    horizons = (horizon,) if horizon else ("5m", "15m")
    days = sorted(days)
    explore_days, check_days = split_days(days)
    explore_set = set(explore_days)
    priced = [p for p in points if p.market is not None]
    windows = {(p.horizon, p.slug) for p in points}
    out: dict = {
        "kind": "history", "horizon": horizon,
        "made": datetime.now(UTC).isoformat(timespec="seconds"),
        "days": {"count": len(days), "first": str(days[0]) if days else None,
                 "last": str(days[-1]) if days else None,
                 "explore": [str(explore_days[0]), str(explore_days[-1])] if check_days
                 else None,
                 "check": [str(check_days[0]), str(check_days[-1])] if check_days else None},
        "windows": {h: sum(wh == h for wh, _ in windows) for h in horizons},
        "forecasts": len(points), "priced": len(priced),
        "feed_check": {"exact": sum(g < 0.006 for g in gaps), "of": len(gaps),
                       "worst": max(gaps)} if gaps else None,
        "columns": [], "brier": [], "best": None, "best_check_rank": None,
        "model_count": len(models), "by_left": [], "calibration": None, "trades": [],
    }
    groups = [(h, label, [p for p in priced if p.horizon == h
                          and (p.day in explore_set) == (label == "explore")])
              for h in horizons for label in ("explore", "check")]
    out["columns"] = [f"{h} {label}" for h, label, _ in groups]
    explored = [p for p in priced if p.day in explore_set]
    checked = [p for p in priced if p.day not in explore_set]
    forecasts = [("market", lambda p: p.market)] + [(m.name, lambda p, n=m.name: p.probs[n])
                                                    for m in models]
    explore_scores = {}
    for name, forecast in forecasts:
        out["brier"].append({"name": name, "scores": [brier((forecast(p), p.up) for p in pts)
                                                      for _, _, pts in groups]})
        explore_scores[name] = brier((forecast(p), p.up) for p in explored)
    ranked = sorted((s, n) for n, s in explore_scores.items() if n != "market" and s is not None)
    if not ranked:
        return out
    best = out["best"] = ranked[0][1]
    if checked:
        check_scores = sorted((brier((p.probs[m.name], p.up) for p in checked), m.name)
                              for m in models)
        out["best_check_rank"] = [n for _, n in check_scores].index(best) + 1
    for length, buckets in BY_LEFT:
        if length not in horizons:
            continue
        for lo, hi in buckets:
            pts = [p for p in priced if p.horizon == length and lo <= p.left <= hi]
            if pts:
                out["by_left"].append({
                    "horizon": length, "lo": lo, "hi": hi, "n": len(pts),
                    "label": f"{lo}s left" if lo == hi else f"{lo}-{hi}s left",
                    "market": brier((p.market, p.up) for p in pts),
                    "model": brier((p.probs[best], p.up) for p in pts)})
    out["calibration"] = {"model": _bins(calibration(points, best)),
                          "market": _bins(calibration_of(priced, lambda p: p.market))}
    for m in models:
        for threshold in THRESHOLDS:
            for split, pts in (("explore", explored), ("check", checked)):
                if split == "check" and not checked:
                    continue
                out["trades"].append({"model": m.name, "threshold": threshold, "split": split,
                                      "stats": trade_stats(trades(pts, m.name, threshold))})
    return out


def render(s: dict) -> str:
    """The report as text, from `summarize`."""
    out = ["Polymarket US BTC Up or Down: fair-value calibration", ""]
    d = s["days"]
    out.append(f"History: {d['count']} days, " + (f"{d['first']} to {d['last']}" if d["first"]
                                                  else "none"))
    if d["check"]:
        out.append(f"  explore {d['explore'][0]} to {d['explore'][1]}, "
                   f"check {d['check'][0]} to {d['check'][1]}")
    counts = ", ".join(f"{n:,} {h}" for h, n in s["windows"].items())
    out.append(f"Windows: {counts}. Forecasts: "
               f"{s['forecasts']:,} ({s['priced']:,} with market prices)")
    out.append("")
    if s["feed_check"]:
        f = s["feed_check"]
        out.append(f"Feed check: the feed a second before matched the official price to the cent "
                   f"{f['exact']:,} of {f['of']:,} times (worst miss ${f['worst']:.2f})")
        out.append("")
    out.append("Brier score, on moments with market prices (lower is better; 0.25 = always 50%)")
    out.append(f"  {'':<12}" + "".join(f"{c:>14}" for c in s["columns"]))
    for row in s["brier"]:
        out.append(f"  {row['name']:<12}" + "".join(
            f"{x:>14.4f}" if x is not None else f"{'-':>14}" for x in row["scores"]))
    out.append("")
    best = s["best"]
    if not best:
        return "\n".join(out)
    out.append(f"Best model on explore days: {best}")
    if s["best_check_rank"]:
        out.append(f"  on check days it ranks {s['best_check_rank']} of {s['model_count']} models")
    out.append("")
    out.append(f"Brier by time left: {best} against the market")
    for row in s["by_left"]:
        out.append(f"  {row['horizon']:>3} {row['label']:<16} {row['n']:>7,} forecasts  "
                   f"market {row['market']:.4f}  {best} {row['model']:.4f}")
    out.append("")
    out.append(f"Calibration of {best}, all days (when it said X, how often did Up win?)")
    out.append(f"  {'forecast':<10}{'forecasts':>10}{'said':>8}{'Up won':>8}")
    for b in s["calibration"]["model"]:
        span = f"{b['lo']:.0%}-{b['hi']:.0%}"
        out.append(f"  {span:<10}{b['n']:>10,}{b['said']:>8.1%}{b['won']:>8.1%}")
    out.append("")
    out.append("Trades: one contract, the first time a side beats the threshold after the fee,")
    out.append("at most once per window, held to settlement. ± is two standard errors.")
    header = f"{'trades':>7}  {'won':>5}  {'avg cost':>8}  {'per trade':>15}  {'total':>9}"
    has_check = any(t["split"] == "check" for t in s["trades"])
    out.append(f"  {'model':<12}{'edge >':>7}   explore: {header}")
    if has_check:
        out.append(f"  {'':<19}   check:   {header}")
    for t in s["trades"]:
        if t["split"] == "explore":
            out.append(f"  {t['model']:<12}{t['threshold'] * 100:>6.0f}c   explore: "
                       + _pnl_line(t["stats"]))
        else:
            out.append(f"  {'':<19}   check:   " + _pnl_line(t["stats"]))
    return "\n".join(out)


def report(points: Sequence[Point], gaps: Sequence[float], days: Sequence[date],
           models: Sequence[Model]) -> str:
    return render(summarize(points, gaps, days, models))


def run(data: Path, models: Sequence[Model], days: int | None = None, say=print,
        horizon: str | None = None) -> str:
    summary = analyze(data, models, days, say, horizon)
    return render(summary) if summary else "No history yet. Run: uv run polybtc-history"


def analyze(data: Path, models: Sequence[Model], days: int | None = None,
            say=print, horizon: str | None = None) -> dict | None:
    """The report on the downloaded history, as plain data, for one window length (or both,
    when `horizon` is None); None without any history."""
    horizons = (horizon,) if horizon else ("5m", "15m")
    have = sorted(set(days_with(data, "index")) & set(days_with(data, "windows")))
    if days:
        have = have[-days:]
    if not have:
        return None
    points: list[Point] = []
    gaps: list[float] = []
    used: list[date] = []
    previous: dict[int, float] = {}
    previous_day = None
    for day in have:
        today = load_index(data, day)
        before = previous if previous_day and (day - previous_day).days == 1 else {}
        if not before:
            before = load_index(data, date.fromordinal(day.toordinal() - 1))
        prints = {**before, **today}
        windows = load_windows(data, day)
        if prints and windows:
            vol = MinuteVol(prints, min(prints), max(prints))
            got = list(day_points(day, windows, prints, vol, models, horizons))
            if got:
                points += got
                used.append(day)
            gaps += feed_gaps(windows, prints)
            say(f"  {day}: {len(got):,} forecasts")
        previous, previous_day = today, day
    return summarize(points, gaps, used, models, horizon)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="data folder")
    parser.add_argument("--days", type=int, help="only the most recent N days")
    parser.add_argument("--recorded", action="store_true",
                        help="test the live model on what the recorder saved, against the "
                             "market's live quotes")
    add_length_arg(parser)
    args = parser.parse_args(argv)

    def say(line: str) -> None:
        print(line, flush=True)

    for h in lengths(args.length):
        say(f"\n{LENGTH_NAMES[h]} windows")
        name, text, summary = make(args.data, recorded_days=args.recorded, days=args.days,
                                   say=say, horizon=h)
        print()
        print(text)
        print(f"\nSaved to {save(args.data, name, text, summary)}")


def make(data: Path, recorded_days: bool = False, days: int | None = None,
         say=print, horizon: str | None = None) -> tuple[str, str, dict | None]:
    """(report name, its text, its data): the history report, or the recorded-days one, for
    one window length (named "calibration-5m" and so on) or both."""
    suffix = f"-{horizon}" if horizon else ""
    lead = f"{LENGTH_NAMES[horizon]} windows only\n\n" if horizon else ""
    if recorded_days:
        from polybtc import recorded

        summary = recorded.analyze(data, say=say, horizon=horizon)
        return "recorded" + suffix, lead + recorded.render(summary), summary
    summary = analyze(data, list(MODELS.values()), days, say=say, horizon=horizon)
    text = render(summary) if summary else "No history yet. Run: uv run polybtc-history"
    return "calibration" + suffix, lead + text, summary


def save(data: Path, name: str, text: str, summary: dict | None) -> Path:
    """Save the text as reports/NAME-DATE.txt, and the data as reports/NAME-latest.json for
    the app."""
    reports = data / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    path = reports / f"{name}-{datetime.now(UTC):%Y-%m-%d}.txt"
    path.write_text(text + "\n")
    if summary is not None:
        latest = reports / f"{name}-latest.json"
        tmp = latest.with_suffix(".tmp")
        tmp.write_text(json.dumps(summary))
        os.replace(tmp, latest)
    return path


if __name__ == "__main__":
    main()
