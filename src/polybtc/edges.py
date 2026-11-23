"""polybtc-edges: angles the other studies didn't cover.

1. The hourly windows. Every other study was on the 5- and 15-minute windows. Polymarket US
   also lists hourly BTC windows (history in data/history/hourly, trades on the tape). A slower,
   thinner market might be less efficient: the fair-value model against the market's own
   forecasts (Brier, explore and check days), the paper trader's rule at several thresholds,
   and the late favourite (99c in the last 45 s) on the tape.
2. The opening seconds. A window's price to beat is the feed at its start, an average that
   trails BTC by about 30 s, so the fair chance at the open isn't 50%. If the first trades are
   slow to see that, there's an edge at the open: the model's view at the start (from the feed
   up to the second before) against the first trade in the first 15 s (the tape), and buying
   the side it favours there, after the fee. Buying at the first trade's price is optimistic:
   if that trade was a sale into the bid, the ask was a tick or more higher.
3. Sister windows. A 15-minute window's last 5 minutes end with a 5-minute window, and both
   settle on the same feed value. Does one's price say anything the other's doesn't? Each
   window's price is turned into the other's implied chance (shifting by the gap between their
   prices to beat), and a logistic model asks whether that adds to the window's own price on
   check days, and whether trading on it pays.
4. Liquidity rewards on the daily window. Polymarket US pays $400 a day, shared among resting
   orders near the best prices of the BTC 1-day window (polymarket.us/rewards). From the book
   (`reward_share`), what share a resting order of a given size and distance from the best
   price would earn, and so dollars a day if the book stayed like this. The cost, being filled
   just before the price moves, needs the book recorded over time (`rewards.jsonl`).

    uv run polybtc-edges      prints the report, saves data/reports/edges-DATE.txt and
                              edges-latest.json (the app's Research page)
"""

from __future__ import annotations

import argparse
import math
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from polybtc.api import ApiError, PublicClient
from polybtc.calibrate import MinuteVol, split_days
from polybtc.fairvalue import DEFAULT_MODEL
from polybtc.fees import charged_fee, split_fee
from polybtc.history import days_with, load_index, load_kind, load_windows, read_rows
from polybtc.indicators import fit_logistic, logit, sigmoid
from polybtc.making import TICK
from polybtc.rewards import (
    PROGRAMS_QUERY,
    Program,
    daily_slug,
    daily_start,
    levels,
    parse_programs,
    reward_share,
)
from polybtc.split import add_length_arg, lengths, run_reports
from polybtc.strategy import Rules, decide

THRESHOLDS = (0.02, 0.05, 0.10)
CONTRACTS = 10


def _stats(pnls: list[float]) -> dict | None:
    if not pnls:
        return None
    n = len(pnls)
    mean = sum(pnls) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in pnls) / max(1, n - 1))
    return {"n": n, "mean": mean, "se2": 2 * sd / math.sqrt(n) if n > 1 else None,
            "won": sum(v > 0 for v in pnls) / n}


def _brier(pairs: list[tuple[float, int]]) -> float | None:
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs) if pairs else None


def _prints(data: Path, day: date, back: int = 1) -> dict[int, float]:
    out: dict[int, float] = {}
    for k in range(back, -2, -1):
        out.update(load_index(data, day - timedelta(days=k)))
    return out


def _model_prob(prints: dict[int, float], vol: MinuteVol, now: int, end: int,
                to_beat: float) -> float | None:
    model = DEFAULT_MODEL
    if prints.get(now) is None:
        return None
    sigma = model.combine({lb: vol.sigma(now, lb) for lb in model.lookbacks}.get)
    if not sigma:
        return None
    return model.prob_up(end, now, prints[now], to_beat, sigma, prints)


# 1. The hourly windows


def hourly(data: Path, say: Callable[[str], None]) -> dict | None:
    days = sorted(set(days_with(data, "index")) & set(days_with(data, "hourly")))
    if not days:
        return None
    explore = set(split_days(days)[0])
    briers: dict[str, dict[str, list]] = {h: {"market": [], "model": []}
                                         for h in ("explore", "check")}
    trades: dict[float, dict[str, list[float]]] = {t: {"explore": [], "check": []}
                                                   for t in THRESHOLDS}
    windows = 0
    for day in days:
        prints = _prints(data, day)
        vol = MinuteVol(prints, min(prints), max(prints)) if prints else None
        half = "explore" if day in explore else "check"
        for w in load_kind(data, "hourly", day):
            if w.get("outcome") not in ("up", "down") or w.get("to_beat") is None or not vol:
                continue
            windows += 1
            up = int(w["outcome"] == "up")
            prices = {ts: (a, b) for ts, a, b in w.get("prices") or []}
            done = set()
            for t in range(w["start"] + 60, w["end"], 60):
                up_price, down_price = prices.get(t - 60, (None, None))
                if up_price is None or down_price is None:
                    continue
                p = _model_prob(prints, vol, t - 1, w["end"], w["to_beat"])
                if p is None:
                    continue
                briers[half]["market"].append(((up_price + 1 - down_price) / 2, up))
                briers[half]["model"].append((p, up))
                theta = w.get("fee") or 0.095
                for threshold in THRESHOLDS:
                    if threshold in done:
                        continue
                    d = decide(p, up_price, down_price, theta, Rules(threshold=threshold),
                               w["end"] - t)
                    if d:
                        done.add(threshold)
                        won = (d.side == "up") == bool(up)
                        fee = charged_fee(d.price, CONTRACTS, theta) / CONTRACTS
                        trades[threshold][half].append((1.0 if won else 0.0) - d.price - fee)
        say(f"  hourly {day}")
    return {"days": [str(days[0]), str(days[-1])], "windows": windows,
            "brier": {h: {k: _brier(v) for k, v in b.items()} for h, b in briers.items()},
            "trades": [{"threshold": t, "explore": _stats(v["explore"]),
                        "check": _stats(v["check"])} for t, v in trades.items()],
            "late": hourly_late(data, explore)}


def hourly_late(data: Path, explore: set[date]) -> dict | None:
    """The late favourite on the hourly windows (the tape): each window's first trade with the
    favourite at 99c in its last 45 s, bought there in orders of 5 (no fee), held."""
    from polybtc import tape

    days = tape.tape_days(data)
    if not days:
        return None
    halves: dict[str, list[float]] = {"explore": [], "check": []}
    for day in days:
        outcomes = {f"1h-{w['start']}": w for d in (day - timedelta(days=1), day)
                    for w in load_kind(data, "hourly", d) if w.get("outcome")}
        seen: set[str] = set()
        for pr in tape.read_tape(tape.tape_dir(data) / f"{day}.csv.gz"):
            if pr.horizon != "1h" or pr.key in seen:
                continue
            left = pr.end - pr.t
            if not 2 <= left <= 45:
                continue
            side, price = ("up", round(pr.price, 2)) if pr.price >= 0.5 else \
                ("down", round(1 - pr.price, 2))
            w = outcomes.get(pr.key)
            if price != 0.99 or w is None:
                continue
            seen.add(pr.key)
            fee = split_fee(0.99, 10, w.get("fee") or 0.095, 5) / 10
            halves["explore" if day in explore else "check"].append(
                (1.0 if w["outcome"] == side else 0.0) - 0.99 - fee)
    return {h: _stats(v) for h, v in halves.items()}


# 2. The opening seconds


def opening(data: Path, say: Callable[[str], None],
            horizons: tuple[str, ...] = ("5m", "15m")) -> dict | None:
    from polybtc import tape

    days = tape.tape_days(data)
    if not days:
        return None
    explore = set(split_days(days)[0])
    rows: dict[str, list] = defaultdict(list)  # horizon -> (half, model, first, minute, up, fee)
    for day in days:
        outcomes = tape.outcomes_for(data, [day])
        prints = _prints(data, day, back=2)
        vol = MinuteVol(prints, min(prints), max(prints)) if prints else None
        minute1 = {}
        for d in (day - timedelta(days=1), day):
            for w in load_windows(data, d):
                prices = {ts: (a, b) for ts, a, b in w.get("prices") or []}
                if w["start"] in prices:
                    minute1[f"{w['h']}-{w['start']}"] = prices[w["start"]]
        first: dict[str, float] = {}
        for pr in tape.read_tape(tape.tape_dir(data) / f"{day}.csv.gz"):
            if pr.horizon in horizons and pr.key not in first and pr.t - pr.start <= 15:
                first[pr.key] = pr.price
        for key, price in first.items():
            w = outcomes.get(key)
            if w is None or not vol:
                continue
            p = _model_prob(prints, vol, w["start"] - 1, w["end"], w["to_beat"])
            if p is None:
                continue
            rows[w["h"]].append(("explore" if day in explore else "check", p, price,
                                 minute1.get(key), int(w["outcome"] == "up"),
                                 w.get("fee") or 0.095))
        say(f"  opening {day}: {len(first):,} windows")
    out = {}
    for horizon, rs in rows.items():
        res = {"windows": len(rs), "brier": {}, "trades": []}
        for half in ("explore", "check"):
            mine = [r for r in rs if r[0] == half]
            res["brier"][half] = {
                "model at the start": _brier([(r[1], r[4]) for r in mine]),
                "first trade": _brier([(r[2], r[4]) for r in mine]),
                "a minute in": _brier([((m[0] + 1 - m[1]) / 2, r[4]) for r in mine
                                       if (m := r[3])]),
                "no idea (50%)": _brier([(0.5, r[4]) for r in mine])}
        for threshold in THRESHOLDS:
            halves: dict[str, list[float]] = {"explore": [], "check": []}
            for half, p, price, _, up, theta in rs:
                # the first trade's price for Up; Down at 1 - it (an upper bound either way)
                d = decide(p, price, round(1 - price, 6), theta, Rules(threshold=threshold))
                if d:
                    won = (d.side == "up") == bool(up)
                    fee = charged_fee(d.price, CONTRACTS, theta) / CONTRACTS
                    halves[half].append((1.0 if won else 0.0) - d.price - fee)
            res["trades"].append({"threshold": threshold, **{h: _stats(v)
                                                             for h, v in halves.items()}})
        out[horizon] = res
    return out


# 3. Sister windows


def _phi_inv(p: float) -> float:
    """The standard normal's inverse (Acklam's approximation, plenty for this)."""
    p = min(1 - 1e-6, max(1e-6, p))
    a = (-39.6968302866538, 220.946098424521, -275.928510446969, 138.357751867269,
         -30.6647980661472, 2.50662827745924)
    b = (-54.4760987982241, 161.585836858041, -155.698979859887, 66.8013118877197,
         -13.2806815528857)
    c = (-0.00778489400243029, -0.322396458041136, -2.40075827716184, -2.54973253934373,
         4.37466414146497, 2.93816398269878)
    dd = (0.00778469570904146, 0.32246712907004, 2.445134137143, 3.75440866190742)
    if p < 0.02425:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((dd[0] * q + dd[1]) * q + dd[2]) * q + dd[3]) * q + 1)
    if p > 1 - 0.02425:
        return -_phi_inv(1 - p)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
        (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def sisters(data: Path, say: Callable[[str], None]) -> dict | None:
    days = sorted(set(days_with(data, "index")) & set(days_with(data, "windows")))
    if not days:
        return None
    explore = set(split_days(days)[0])
    rows: list[tuple] = []  # (half, key, which, own, sister_implied, up, prices, theta, left)
    for day in days:
        prints = _prints(data, day)
        vol = MinuteVol(prints, min(prints), max(prints)) if prints else None
        windows = load_windows(data, day)
        by_end: dict[int, dict[str, dict]] = defaultdict(dict)
        for w in windows:
            if w.get("outcome") in ("up", "down") and w.get("to_beat") is not None:
                by_end[w["end"]][w["h"]] = w
        for end, pair in by_end.items():
            if "5m" not in pair or "15m" not in pair or not vol:
                continue
            w5, w15 = pair["5m"], pair["15m"]
            p5s = {ts: (a, b) for ts, a, b in w5.get("prices") or []}
            p15s = {ts: (a, b) for ts, a, b in w15.get("prices") or []}
            for t in range(end - 240, end, 60):
                a5, a15 = p5s.get(t - 60), p15s.get(t - 60)
                sigma = DEFAULT_MODEL.combine(
                    {lb: vol.sigma(t - 1, lb) for lb in DEFAULT_MODEL.lookbacks}.get)
                if not a5 or not a15 or not sigma:
                    continue
                m5, m15 = (a5[0] + 1 - a5[1]) / 2, (a15[0] + 1 - a15[1]) / 2
                shift = (w5["to_beat"] - w15["to_beat"]) / (sigma * math.sqrt(end - t))
                implied15 = _phi(_phi_inv(m5) + shift)
                implied5 = _phi(_phi_inv(m15) - shift)
                half = "explore" if day in explore else "check"
                rows.append((half, w15["slug"], "15m", m15, implied15,
                             int(w15["outcome"] == "up"), a15, w15.get("fee") or 0.095,
                             end - t))
                rows.append((half, w5["slug"], "5m", m5, implied5,
                             int(w5["outcome"] == "up"), a5, w5.get("fee") or 0.095, end - t))
        say(f"  sisters {day}")
    out = {}
    for which in ("15m", "5m"):
        mine = [r for r in rows if r[2] == which]
        e = [r for r in mine if r[0] == "explore"]
        c = [r for r in mine if r[0] == "check"]
        if len(e) < 200 or not c:
            continue

        def x(r):
            return [1.0, logit(r[3]), logit(r[4]) - logit(r[3])]

        base_w, _ = fit_logistic([x(r)[:2] for r in e], [r[5] for r in e])
        w, errors = fit_logistic([x(r) for r in e], [r[5] for r in e])

        def loss(rs, weights, k):
            total = 0.0
            for r in rs:
                p = sigmoid(sum(a * b for a, b in zip(weights, x(r)[:k], strict=True)))
                total -= math.log(max(1e-9, p if r[5] else 1 - p))
            return total / len(rs)

        gain = (loss(c, base_w, 2) - loss(c, w, 3)) / loss(c, base_w, 2)
        trades: dict[float, list[float]] = {}
        for threshold in THRESHOLDS:
            pnls, done = [], set()
            for r in sorted(c, key=lambda r: (r[1], -r[8])):
                if r[1] in done:
                    continue
                p = sigmoid(sum(a * b for a, b in zip(w, x(r), strict=True)))
                d = decide(p, r[6][0], r[6][1], r[7], Rules(threshold=threshold))
                if d:
                    done.add(r[1])
                    won = (d.side == "up") == bool(r[5])
                    fee = charged_fee(d.price, CONTRACTS, r[7]) / CONTRACTS
                    pnls.append((1.0 if won else 0.0) - d.price - fee)
            trades[threshold] = pnls
        out[which] = {"moments": len(mine), "weight": w[2],
                      "z": w[2] / errors[2] if errors[2] else None, "check_gain": gain,
                      "trades": [{"threshold": t, "check": _stats(v)} for t, v in trades.items()]}
    return out


# 4. Liquidity rewards on the daily window

OPTIONS = [(ticks, size) for ticks in (0, 1) for size in (500, 1000, 5000)]


def _options(program: Program, bids: list, asks: list) -> list[dict]:
    """What resting `size` a side, `ticks` behind the best bid and ask, would score in one
    snapshot, and so earn in a day of such snapshots."""
    out = []
    for ticks, size in OPTIONS:
        mine = {}
        if bids:
            mine["bid"] = (round(bids[0][0] - ticks * TICK, 2), size)
        if asks:
            mine["ask"] = (round(asks[0][0] + ticks * TICK, 2), size)
        s = reward_share(bids, asks, program.target, program.max_spread, program.discount, mine)
        out.append({"ticks": ticks, "size": size, "bid_share": s["bid"], "ask_share": s["ask"],
                    "qualifies": s["qualifies"],
                    "per_day": program.pool * (s["bid"] + s["ask"]) / 2 if s["qualifies"] else 0.0,
                    "capital": size * (mine["bid"][0] if bids else 0.5) +
                    size * (1 - (mine["ask"][0] if asks else 0.5))})
    return out


def daily_rewards(client: PublicClient | None = None, now: float | None = None) -> dict | None:
    """The BTC 1-day window's reward program and its book right now (the public book, up to
    30 s old), and what resting orders of each size and distance would earn a day if the book
    stayed like this."""
    own = client is None
    client = client or PublicClient()
    try:
        programs = parse_programs(client.incentives(PROGRAMS_QUERY))
        slug = daily_slug(daily_start(now or datetime.now(UTC).timestamp()))
        program = next((p for p in programs if p.slug == slug), programs[0] if programs else None)
        if program is None:
            return None
        book = client.book(program.slug)
    finally:
        if own:
            client.close()
    bids, asks = levels(book.bids), levels(book.asks)
    alone = reward_share(bids, asks, program.target, program.max_spread, program.discount)
    return {"made": datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds") if now else
            datetime.now(UTC).isoformat(timespec="seconds"),
            "slug": program.slug, "pool": program.pool, "target": program.target,
            "max_spread": program.max_spread, "discount": program.discount,
            "best_bid": bids[0] if bids else None, "best_ask": asks[0] if asks else None,
            "bids": bids[:8], "asks": asks[:8], "qualifies": alone["qualifies"],
            "options": _options(program, bids, asks)}


def recorded_rewards(data: Path, program: Program | None = None) -> dict | None:
    """The same estimate over every second of the daily window's book that the recorder saved
    (data/DAY/rewards.jsonl): how often a second paid anyone, and what each option would have
    scored on average. Fills aren't counted here (the paper account, data/paper-rewards/,
    counts them)."""
    paths = sorted(data.glob("????-??-??/rewards.jsonl"))
    if not paths:
        return None
    program = program or Program("", 400.0, 10000.0, 0.03, 0.3)
    seconds = paid = 0
    sums = [0.0] * len(OPTIONS)
    best_sizes: list[float] = []
    spreads: list[float] = []
    first = last = None
    for path in paths:
        for r in read_rows(path):
            bids = [tuple(lv) for lv in r.get("bids") or []]
            asks = [tuple(lv) for lv in r.get("asks") or []]
            seconds += 1
            first = r["t"] if first is None else first
            last = r["t"]
            alone = reward_share(bids, asks, program.target, program.max_spread,
                                 program.discount)
            paid += alone["qualifies"]
            if bids and asks:
                spreads.append(asks[0][0] - bids[0][0])
                best_sizes.append((bids[0][1] + asks[0][1]) / 2)
            for i, opt in enumerate(_options(program, bids, asks)):
                sums[i] += opt["per_day"]
    if not seconds:
        return None
    best_sizes.sort()
    return {"seconds": seconds, "from": first, "to": last, "paid": paid / seconds,
            "spread": sum(spreads) / len(spreads) if spreads else None,
            "best_size_median": best_sizes[len(best_sizes) // 2] if best_sizes else None,
            "options": [{"ticks": t, "size": z, "per_day": sums[i] / seconds}
                        for i, (t, z) in enumerate(OPTIONS)]}


# The report


def analyze(data: Path, say: Callable[[str], None] = print, live: bool = True,
            horizon: str | None = None) -> dict:
    """The report, for one window length (or both, when `horizon` is None). The hourly windows
    and the daily window's rewards belong to neither length, so they're in both reports; the
    sister windows are filed under the window whose price is being forecast."""
    horizons = (horizon,) if horizon else ("5m", "15m")
    out: dict = {"kind": "edges", "horizon": horizon,
                 "made": datetime.now(UTC).isoformat(timespec="seconds")}
    out["hourly"] = hourly(data, say)
    out["opening"] = opening(data, say, horizons)
    found = sisters(data, say)
    out["sisters"] = {k: v for k, v in found.items() if k in horizons} if found else found
    if live:
        try:
            out["rewards"] = daily_rewards()
        except (ApiError, httpx.HTTPError, KeyError, ValueError) as e:
            out["rewards"] = {"error": repr(e)[:200]}
    out["rewards_recorded"] = recorded_rewards(data)
    return out


def _pm(s: dict | None) -> str:
    if not s:
        return "-"
    se = "" if s.get("se2") is None else f" ± {s['se2'] * 100:.2f}c"
    return f"{s['n']:>5,} trades {s['mean'] * 100:+.2f}c{se}"


def render(s: dict) -> str:
    out = ["Edges the other studies didn't look for", ""]
    h = s.get("hourly")
    if h:
        out.append(f"1. Hourly windows ({h['windows']:,}, {h['days'][0]} to {h['days'][1]})")
        for half, b in h["brier"].items():
            out.append(f"  Brier on {half} days: market {b['market']:.4f}, model {b['model']:.4f} "
                       "(lower is better)")
        for t in h["trades"]:
            out.append(f"  the paper trader's rule at {t['threshold'] * 100:.0f}c: explore "
                       f"{_pm(t['explore'])}, check {_pm(t['check'])}")
        late = h.get("late") or {}
        out.append(f"  late favourite (99c, last 45 s, tape): explore {_pm(late.get('explore'))}, "
                   f"check {_pm(late.get('check'))}")
    o = s.get("opening")
    if o:
        out.append("")
        out.append("2. The opening seconds (first trade in the first 15 s, against the model at "
                   "the start)")
        for horizon, r in o.items():
            for half, b in r["brier"].items():
                cells = ", ".join(f"{k} {v:.4f}" for k, v in b.items() if v is not None)
                out.append(f"  {horizon} {half}: Brier {cells}")
            for t in r["trades"]:
                out.append(f"  {horizon} buy at the first trade when the model beats it by "
                           f"{t['threshold'] * 100:.0f}c: explore {_pm(t['explore'])}, check "
                           f"{_pm(t['check'])}")
    sis = s.get("sisters")
    if sis:
        out.append("")
        out.append("3. Sister windows (the 5m and 15m windows ending together)")
        for which, r in sis.items():
            z = "-" if r["z"] is None else f"{r['z']:+.1f}"
            out.append(f"  {which}: the sister's view adds {r['check_gain'] * 100:+.3f}% to the "
                       f"window's own price on check days (weight z {z}, explore)")
            for t in r["trades"]:
                out.append(f"    traded at {t['threshold'] * 100:.0f}c: check {_pm(t['check'])}")
    rw = s.get("rewards")
    if rw and "error" not in rw:
        out.append("")
        out.append(f"4. Liquidity rewards on the BTC 1-day window ({rw['slug']}): "
                   f"${rw['pool']:.0f} a day; target {rw['target']:,.0f} a side within "
                   f"{rw['max_spread']} of the middle; discount {rw['discount']} a tick")
        out.append(f"  book at {rw['made']}: best bid {rw['best_bid']}, best ask {rw['best_ask']}; "
                   f"qualifies now: {rw['qualifies']}")
        for opt in rw["options"]:
            out.append(f"  {opt['size']:>5,} a side, {opt['ticks']} tick(s) behind the best: "
                       f"{opt['bid_share']:.0%} of the bid score, {opt['ask_share']:.0%} of "
                       f"the ask; ${opt['per_day']:,.0f} a day if the book stayed so (about "
                       f"${opt['capital']:,.0f} resting)")
    elif rw:
        out.append(f"4. Liquidity rewards: couldn't read them ({rw['error']})")
    rec = s.get("rewards_recorded")
    if rec:
        hours = (rec["to"] - rec["from"]) / 3600
        out.append(f"  over {rec['seconds']:,} recorded seconds ({hours:.1f} h): a second paid "
                   f"anyone {rec['paid']:.0%} of the time; median size at the best "
                   f"{rec['best_size_median'] or 0:,.0f}; mean spread "
                   f"{(rec['spread'] or 0) * 100:.1f}c")
        for opt in rec["options"]:
            out.append(f"    {opt['size']:>5,} a side, {opt['ticks']} tick(s) behind: "
                       f"${opt['per_day']:,.0f} a day on those books (before any fills)")
    elif rw and "error" not in rw:
        out.append("  (the recorder saves the daily book to data/DAY/rewards.jsonl from now on;"
                   " rerun for the estimate over time)")
    return "\n".join(out)


def save(data: Path, summary: dict, text: str) -> Path:
    from polybtc.split import save_report

    return save_report(data, "edges", summary, text)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=Path("data"))
    add_length_arg(parser)
    args = parser.parse_args(argv)
    run_reports(args.data, lengths(args.length), analyze, render, "edges",
                say=lambda line: print(line, flush=True))


if __name__ == "__main__":
    main()
