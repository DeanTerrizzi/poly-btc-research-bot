"""Calibration on what the recorder saved: the live model against the market's live quotes.

`polybtc-calibrate --recorded` runs this. Each recorded day is replayed second by second, as
the recorder saw it: the nowcast learns its offset from BRTI only from seconds already past,
and every 10 seconds of every window both models forecast with what was known then:
- "feed" is `DEFAULT_MODEL`, from Polymarket's feed alone;
- "live" is `prob_up_live`, from the exchanges' live prices.
Each is scored against the outcome and against the market's live quote at that moment (its
best bid and ask, read the same second). Simulated trades buy at that ask, or at 1 - that
bid for Down. Unlike the minute-by-minute history, these prices are exact to the second, but
there are still no order sizes, and the delay before an order reaches the exchange isn't
counted.

A moment counts only if the recorder was running then and had a live price. Outcomes come
from the recorder's windows.jsonl, filled in from history for windows it missed.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from polybtc.app.data import slug_window
from polybtc.calibrate import (
    THRESHOLDS,
    MinuteVol,
    Point,
    _bins,
    _pnl_line,
    brier,
    calibration,
    calibration_of,
    trade_stats,
    trades,
)
from polybtc.fairvalue import DEFAULT_MODEL, prob_up_live
from polybtc.fees import taker_fee
from polybtc.history import day_start, load_index, load_windows, read_rows
from polybtc.kalshi import best_pair
from polybtc.nowcast import Nowcast
from polybtc.paper import KALSHI_RULES, LATE_BY
from polybtc.research import Bet
from polybtc.research import stats as research_stats
from polybtc.strategy import decide_sides

STEP = 10  # seconds between forecasts in each window
FEED, LIVE = "feed", "live"
BUCKETS = {
    "5m": [(241, 300), (181, 240), (121, 180), (61, 120), (1, 60)],
    "15m": [(601, 900), (301, 600), (121, 300), (61, 120), (1, 60)],
}


def recorded_days(data: Path) -> list[date]:
    days = []
    for folder in sorted(data.glob("????-??-??")):
        if (folder / "spot.jsonl").exists() and (folder / "quotes.jsonl").exists():
            days.append(date.fromisoformat(folder.name))
    return days


def _rows(path: Path) -> list[dict]:
    return read_rows(path) if path.exists() else []


def load_feed(data: Path, day: date) -> dict[int, float]:
    """The feed for the day and the one before: what the recorder saved, filled in from
    history."""
    feed: dict[int, float] = {}
    for d in (day - timedelta(days=1), day):
        feed.update(load_index(data, d))
        feed.update({r["t"]: r["px"] for r in _rows(data / str(d) / "index.jsonl")})
    return feed


@dataclass
class Quotes:
    """One market's recorded best bid and ask over time."""

    times: list[float]
    rows: list[tuple[float | None, float | None]]

    def at(self, moment: float) -> tuple[float | None, float | None] | None:
        i = bisect.bisect_right(self.times, moment) - 1
        return self.rows[i] if i >= 0 else None


def load_quotes(folder: Path) -> dict[str, Quotes]:
    by_slug: dict[str, Quotes] = {}
    for r in _rows(folder / "quotes.jsonl"):
        q = by_slug.setdefault(r["slug"], Quotes([], []))
        q.times.append(r["t"])
        q.rows.append((r.get("bid"), r.get("ask")))
    return by_slug


def load_outcomes(data: Path, day: date) -> list[dict]:
    """Settled windows that started on the day, from the recorder and from history."""
    windows = {w["slug"]: w for w in load_windows(data, day)}
    for d in (day, day + timedelta(days=1)):
        for w in _rows(data / str(d) / "windows.jsonl"):
            windows[w["slug"]] = w
    start, end = day_start(day), day_start(day) + 86400
    return sorted((w for w in windows.values()
                   if w.get("outcome") and w.get("to_beat") is not None
                   and start <= w["start"] < end), key=lambda w: w["start"])


def replay_day(data: Path, day: date) -> tuple[list[Point], list[float]]:
    """Every forecast for the day, and the nowcast's checks against the feed."""
    folder = data / str(day)
    feed = load_feed(data, day)
    spot: dict[int, float] = {}
    for r in _rows(folder / "spot.jsonl"):
        if r.get("est") is not None:
            spot[int(r["t"])] = r["est"]
    quotes = load_quotes(folder)
    windows = load_outcomes(data, day)
    if not (feed and spot and windows):
        return [], []
    vol = MinuteVol(feed, min(feed), max(feed))
    due: dict[int, list[dict]] = {}
    for w in windows:
        for moment in range(w["start"] + STEP, w["end"] - 4, STEP):
            due.setdefault(moment, []).append(w)
    nowcast = Nowcast()
    checks: list[float] = []
    points: list[Point] = []
    for second in range(min(spot), max(spot) + 1):
        if second in spot:
            nowcast.add(second, spot[second])
        checked = nowcast.check(feed, second - 2)  # the feed is final about 2 s later
        if checked is not None:
            checks.append(checked)
        for w in due.get(second, []):
            point = _forecast(day, w, second, feed, spot, nowcast, vol, quotes.get(w["slug"]))
            if point:
                points.append(point)
    return points, checks


def _forecast(day, w, moment, feed, spot, nowcast, vol, quotes) -> Point | None:
    feed_now = moment - 1  # the feed reaches the second before
    if moment not in spot or feed_now not in feed or quotes is None:
        return None
    quote = quotes.at(moment + 0.999)  # read in the same step as the live price
    if quote is None:
        return None
    sigma = DEFAULT_MODEL.combine(lambda lookback: vol.sigma(feed_now, lookback))
    if sigma is None:
        return None
    feed_p = DEFAULT_MODEL.prob_up(w["end"], feed_now, feed[feed_now], w["to_beat"], sigma, feed)
    live_p = prob_up_live(w["end"], feed_now, feed, moment, nowcast.raw, nowcast.bias,
                          nowcast.error, w["to_beat"], sigma)
    bid, ask = quote
    return Point(day, w["slug"], w["h"], w["end"] - moment, int(w["outcome"] == "up"),
                 {FEED: feed_p, LIVE: live_p}, ask, None if bid is None else 1 - bid,
                 w.get("fee", 0.095))


def pair_seconds(data: Path, day: date) -> dict | None:
    """Every second the recorder read both Polymarket's 15-minute quote and Kalshi's top of
    book for the same window: the cheaper sure pair's cost then (`kalshi.best_pair`). Also the
    Kalshi-priced rule on Polymarket alone, filled at the price seen ("one_leg") and, as the
    paper account does since 2026-11-23, by an order that arrives at the next second and fills
    only if the price is no worse ("one_leg_late"; "one_leg_missed" counts those that didn't)."""
    folder = data / str(day)
    kalshi_rows = _rows(folder / "kalshi.jsonl")
    if not kalshi_rows:
        return None
    pm_rows = [r for r in _rows(folder / "quotes.jsonl") if r.get("h") == "15m"]
    windows = {w["slug"]: w for w in _rows(folder / "windows.jsonl")}
    windows.update({w["slug"]: w for w in _rows(data / str(day + timedelta(days=1))
                                                 / "windows.jsonl")})
    running = {int(r["t"]) for r in _rows(folder / "spot.jsonl")}
    pm_quotes = load_quotes_rows(pm_rows)
    k_times = [r["t"] for r in kalshi_rows]
    seconds = profits = 0
    found, runs, sizes = [], [], []
    one_leg: dict[str, tuple] = {}  # slug -> (cost, payout): the Kalshi-priced rule, live
    late_leg: dict[str, tuple] = {}  # the same, its order arriving a second later
    orders: dict[str, tuple] = {}  # slug -> (side, price seen, second sent)
    missed = 0
    run = 0
    for second in sorted(running):
        i = bisect.bisect_right(k_times, second + 0.999) - 1
        if i < 0:
            continue
        k = kalshi_rows[i]
        if k["end"] <= second:
            continue
        slug = next((s for s, q in pm_quotes.items() if q["end"] == k["end"]), None)
        window = windows.get(slug) or {}
        to_beat = window.get("to_beat")
        if to_beat is None:
            to_beat = k.get("pm_to_beat")  # a window still open, or missed when it settled
        if slug is None or to_beat is None or k.get("strike") is None or \
                abs(to_beat - k["strike"]) > 0.005:
            continue
        quote = pm_quotes[slug]["quotes"].at(second + 0.999)
        if quote is None:
            continue
        theta = window.get("fee", 0.095)
        pair = best_pair(quote[0], quote[1], theta, k["bid"], k["ask"],
                         k.get("bid_size"), k.get("ask_size"))
        if pair is None:
            continue
        down = None if quote[0] is None else 1 - quote[0]
        order = orders.get(slug)
        if order is not None and second >= order[2] + 1:  # the order sent a second ago arrives
            del orders[slug]
            price = quote[1] if order[0] == "up" else down
            if second - order[2] <= 1 + LATE_BY and price is not None and \
                    0 < price <= order[1] + 1e-9:
                late_leg[slug] = (price + taker_fee(price, theta=theta),
                                  1.0 if order[0] == window["outcome"] else 0.0)
            else:
                missed += 1
        if window.get("outcome") and second < k["end"] - 10 and \
                (slug not in one_leg or (slug not in late_leg and slug not in orders)):
            chances = {"up": k["bid"], "down": None if k["ask"] is None else 1 - k["ask"]}
            d = decide_sides(chances, quote[1], down, theta, KALSHI_RULES)
            if d:
                if slug not in one_leg:
                    one_leg[slug] = (d.price + d.fee, 1.0 if d.side == window["outcome"] else 0.0)
                if slug not in late_leg and slug not in orders:
                    orders[slug] = (d.side, d.price, second)
        seconds += 1
        if pair["profit"] > 0:
            profits += 1
            found.append(pair["profit"])
            sizes.append(pair["size"] or 0)
            run += 1
        elif run:
            runs.append(run)
            run = 0
    if run:
        runs.append(run)
    return {"seconds": seconds, "sure": profits, "profits": found, "runs": runs, "sizes": sizes,
            "one_leg": [(day, slug, cost, pay) for slug, (cost, pay) in one_leg.items()],
            "one_leg_late": [(day, slug, cost, pay) for slug, (cost, pay) in late_leg.items()],
            "one_leg_missed": missed}


def ladder_seconds(data: Path, day: date) -> dict | None:
    """Each second of the last five minutes of each 15-minute window, when Polymarket's 5-minute
    window ends at the same second with its own starting price: the cost of Up on the lower
    starting price plus Down on the higher (which pays at least $1), taker fees included."""
    from polybtc.fees import taker_fee

    folder = data / str(day)
    rows = _rows(folder / "quotes.jsonl")
    if not rows:
        return None
    windows = {w["slug"]: w for w in _rows(folder / "windows.jsonl")}
    windows.update({w["slug"]: w for w in _rows(data / str(day + timedelta(days=1))
                                                 / "windows.jsonl")})
    quotes = load_quotes_rows(rows)
    by_end: dict[int, dict[str, str]] = {}
    for slug, q in quotes.items():
        found = slug_window(slug)
        if found:
            by_end.setdefault(q["end"], {})[found[0]] = slug
    running = sorted({int(r["t"]) for r in _rows(folder / "spot.jsonl")})
    seconds, profits, runs, run = 0, [], [], 0
    for end, slugs in sorted(by_end.items()):
        if "5m" not in slugs or "15m" not in slugs:
            continue
        five, fifteen = windows.get(slugs["5m"]), windows.get(slugs["15m"])
        if not five or not fifteen or five.get("to_beat") is None or \
                fifteen.get("to_beat") is None:
            continue
        low, high = sorted((five, fifteen), key=lambda w: w["to_beat"])
        for second in running:
            if not end - 300 < second < end:
                continue
            ql = quotes[low["slug"]]["quotes"].at(second + 0.999)
            qh = quotes[high["slug"]]["quotes"].at(second + 0.999)
            if ql is None or qh is None or ql[1] is None or qh[0] is None:
                continue
            up, down = ql[1], 1 - qh[0]
            if not (0 < up < 1 and 0 < down < 1):
                continue
            cost = up + taker_fee(up, theta=low.get("fee", 0.095)) + down + \
                taker_fee(down, theta=high.get("fee", 0.095))
            seconds += 1
            if cost < 1:
                profits.append(1 - cost)
                run += 1
            elif run:
                runs.append(run)
                run = 0
        if run:
            runs.append(run)
            run = 0
    return {"seconds": seconds, "sure": len(profits), "profits": profits, "runs": runs,
            "sizes": []}


def load_quotes_rows(rows: list[dict]) -> dict[str, dict]:
    by_slug: dict[str, dict] = {}
    for r in rows:
        if r["slug"] not in by_slug:
            found = slug_window(r["slug"])
            if not found:
                continue
            by_slug[r["slug"]] = {"end": found[2], "quotes": Quotes([], [])}
        q = by_slug[r["slug"]]["quotes"]
        q.times.append(r["t"])
        q.rows.append((r.get("bid"), r.get("ask")))
    return by_slug


def pairs_summary(found: list[dict]) -> dict | None:
    found = [f for f in found if f]
    if not found:
        return None
    profits = sorted(p for f in found for p in f["profits"])
    runs = sorted(r for f in found for r in f["runs"])
    sizes = sorted(s for f in found for s in f["sizes"])
    seconds = sum(f["seconds"] for f in found)
    one_leg = [Bet(*row) for f in found for row in f.get("one_leg", [])]
    late_leg = [Bet(*row) for f in found for row in f.get("one_leg_late", [])]
    return {"seconds": seconds, "sure": len(profits),
            "one_leg": research_stats(one_leg),
            "one_leg_late": research_stats(late_leg),
            "one_leg_missed": sum(f.get("one_leg_missed", 0) for f in found),
            "share": len(profits) / seconds if seconds else 0,
            "episodes": len(runs), "median_run": runs[len(runs) // 2] if runs else None,
            "longest_run": runs[-1] if runs else None,
            "median_profit": profits[len(profits) // 2] if profits else None,
            "max_profit": profits[-1] if profits else None,
            "over_1c": sum(p > 0.01 for p in profits),
            "median_size": sizes[len(sizes) // 2] if sizes else None}



def summarize(points: Sequence[Point], checks: Sequence[float], days: Sequence[date],
              pairs: dict | None = None, ladder: dict | None = None,
              horizon: str | None = None) -> dict:
    """Everything the report says, as plain data (what the app draws), for one window length
    (or both, when `horizon` is None)."""
    horizons = (horizon,) if horizon else ("5m", "15m")
    priced = [p for p in points if p.market is not None]
    forecasts = {"market": lambda p: p.market, FEED: lambda p: p.probs[FEED],
                 LIVE: lambda p: p.probs[LIVE]}
    out: dict = {
        "kind": "recorded", "horizon": horizon,
        "made": datetime.now(UTC).isoformat(timespec="seconds"),
        "step": STEP, "days": {"count": len(days), "first": str(days[0]) if days else None,
                               "last": str(days[-1]) if days else None},
        "windows": len({p.slug for p in points}), "forecasts": len(points),
        "nowcast": None, "columns": list(horizons), "brier": [], "by_left": [],
        "calibration": None, "trades": [], "pairs": pairs, "ladder": ladder,
    }
    if checks:
        mean = sum(checks) / len(checks)
        out["nowcast"] = {"checks": len(checks), "mean": mean,
                          "rms": math.sqrt(sum((c - mean) ** 2 for c in checks) / len(checks))}
    if not points:
        return out
    for name, forecast in forecasts.items():
        out["brier"].append({"name": name, "scores": [
            brier((forecast(p), p.up) for p in priced if p.horizon == h) for h in horizons]})
    for length, buckets in BUCKETS.items():
        if length not in horizons:
            continue
        for lo, hi in buckets:
            pts = [p for p in priced if p.horizon == length and lo <= p.left <= hi]
            if pts:
                out["by_left"].append({"horizon": length, "lo": lo, "hi": hi, "n": len(pts),
                                       "label": f"{lo}-{hi}s left",
                                       **{name: brier((f(p), p.up) for p in pts)
                                          for name, f in forecasts.items()}})
    out["calibration"] = {"live": _bins(calibration(points, LIVE)),
                          "market": _bins(calibration_of(priced, lambda p: p.market))}
    for name in (FEED, LIVE):
        for threshold in THRESHOLDS:
            out["trades"].append({"model": name, "threshold": threshold,
                                  "stats": trade_stats(trades(priced, name, threshold))})
    return out


def render(s: dict) -> str:
    out = ["Recorded days: the live model against the market's live quotes", ""]
    p = s.get("pairs")
    if p:
        out.append(f"Live pair check, Polymarket 15m against Kalshi (same bet), each second both "
                   f"were read: {p['seconds']:,} seconds")
        if p["sure"]:
            out.append(f"  a pair cost under $1 after both taker fees in {p['sure']:,} "
                       f"({p['share']:.1%}); {p['episodes']:,} separate times, lasting "
                       f"{p['median_run']} s typically, {p['longest_run']} s at most")
            out.append(f"  profit per $1 pair: median {p['median_profit'] * 100:.2f}c, max "
                       f"{p['max_profit'] * 100:.2f}c, over 1c in {p['over_1c']:,} seconds; Kalshi "
                       f"offered {p['median_size']:,.0f} contracts typically")
        else:
            out.append("  never under $1 after fees")
        leg = p.get("one_leg")
        if leg:
            out.append(f"  Polymarket only, the Kalshi-priced rule at those seconds: {leg['n']:,} "
                       f"windows, won {leg['won']:.0%}, {leg['mean'] * 100:+.2f}c "
                       f"± {leg['se2'] * 100:.2f}c a contract after the fee, filled at the "
                       f"price seen")
        late = p.get("one_leg_late")
        if late:
            out.append(f"    its order arriving a second later, filled only at that price or "
                       f"better: {late['n']:,} windows, won {late['won']:.0%}, "
                       f"{late['mean'] * 100:+.2f}c ± {late['se2'] * 100:.2f}c a contract "
                       f"({p.get('one_leg_missed', 0):,} orders found the price gone)")
        out.append("")
    ladder = s.get("ladder")
    if ladder:
        out.append("Live pair check, Polymarket 5m against 15m ending together: "
                   f"{ladder['seconds']:,} seconds")
        if ladder["sure"]:
            out.append(f"  Up on the lower start + Down on the higher cost under $1 in "
                       f"{ladder['sure']:,} ({ladder['share']:.1%}); {ladder['episodes']:,} times, "
                       f"{ladder['median_run']} s typically; profit median "
                       f"{ladder['median_profit'] * 100:.2f}c, "
                       f"max {ladder['max_profit'] * 100:.2f}c")
        else:
            out.append("  never under $1 after fees")
        out.append("")
    if not s["forecasts"]:
        return "\n".join(out + ["No forecasts yet: the recorder needs to run with live prices "
                                "for a while first."])
    d = s["days"]
    out.append(f"Days: {d['count']}, {d['first']} to {d['last']}. Windows: {s['windows']:,}. "
               f"Forecasts: {s['forecasts']:,} (every {s['step']} seconds)")
    if s["nowcast"]:
        n = s["nowcast"]
        out.append(f"Nowcast: {n['checks']:,} checks against the feed; our minute averages ran "
                   f"${n['mean']:+.2f} from BRTI's, give or take ${n['rms']:.2f}")
    out.append("")
    out.append("Brier score (lower is better; 0.25 = always 50%)")
    out.append(f"  {'':<8}{'5m':>10}{'15m':>10}")
    for row in s["brier"]:
        out.append(f"  {row['name']:<8}" + "".join(
            f"{x:>10.4f}" if x is not None else f"{'-':>10}" for x in row["scores"]))
    out.append("")
    out.append("Brier by time left")
    for row in s["by_left"]:
        scores = "  ".join(f"{name} {row[name]:.4f}" for name in ("market", FEED, LIVE))
        out.append(f"  {row['horizon']:>3} {row['label']:<14}{row['n']:>7,}  {scores}")
    out.append("")
    out.append("Calibration of the live model (when it said X, how often did Up win?)")
    out.append(f"  {'forecast':<10}{'forecasts':>10}{'said':>8}{'Up won':>8}")
    for b in s["calibration"]["live"]:
        span = f"{b['lo']:.0%}-{b['hi']:.0%}"
        out.append(f"  {span:<10}{b['n']:>10,}{b['said']:>8.1%}{b['won']:>8.1%}")
    out.append("")
    out.append("Trades: one contract at the live quote, the first time a side beats the threshold")
    out.append("after the fee, at most once per window, held to settlement. ± is two standard "
               "errors.")
    out.append(f"  {'model':<8}{'edge >':>7}   {'trades':>7}  {'won':>5}  {'avg cost':>8}  "
               f"{'per trade':>15}  {'total':>9}")
    for t in s["trades"]:
        out.append(f"  {t['model']:<8}{t['threshold'] * 100:>6.0f}c   " + _pnl_line(t["stats"]))
    return "\n".join(out)


def report(points: Sequence[Point], checks: Sequence[float], days: Sequence[date]) -> str:
    return render(summarize(points, checks, days))


def analyze(data: Path, say=print, horizon: str | None = None) -> dict:
    """The report on the recorded days, for one window length (or both, when `horizon` is
    None). Kalshi's pairs are 15-minute windows only; the 5m/15m ladder is in both."""
    days = recorded_days(data)
    kalshi = horizon in (None, "15m")
    points: list[Point] = []
    checks: list[float] = []
    used = []
    pairs, ladders = [], []
    for day in days:
        got, checked = replay_day(data, day)
        got = [p for p in got if horizon is None or p.horizon == horizon]
        if kalshi:
            pairs.append(pair_seconds(data, day))
        ladders.append(ladder_seconds(data, day))
        say(f"  {day}: {len(got):,} forecasts")
        if got:
            points += got
            used.append(day)
        checks += checked
    return summarize(points, checks, used, pairs_summary(pairs) if kalshi else None,
                     pairs_summary(ladders), horizon)


def run(data: Path, say=print) -> str:
    return render(analyze(data, say))
