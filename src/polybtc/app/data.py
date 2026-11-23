"""What the app reads: the recorder's files, the paper trader's, and the reports.

Everything here only reads. The recorder writes data/live.json every second, a snapshot of
the moment, and the app's live page reads that. Charts need the last few minutes too, which
come from the ends of the day files (`tail_rows`), read backwards so a long day costs no
more than a short one.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from polybtc.history import days_with
from polybtc.making import LATE_MAKER_RULES, MAKER_RULES, REWARD_MAKER_RULES, MakerAccount
from polybtc.paper import AI_RULES, INSTANT, KALSHI_RULES, ORDER_DELAY, RULES, Paper
from polybtc.rewards import RewardAccount
from polybtc.strategy import LATE_RULES, SNAP_RULES
from polybtc.windows import HORIZONS

ACCOUNTS = {"model": ("paper", RULES), "kalshi": ("paper-kalshi", KALSHI_RULES),
            "maker": ("paper-maker", MAKER_RULES), "late": ("paper-late", LATE_RULES),
            "makerlate": ("paper-maker-late", LATE_MAKER_RULES),
            "snap": ("paper-snap", SNAP_RULES),
            "rewards": ("paper-rewards", REWARD_MAKER_RULES),
            "ai": ("paper-ai", AI_RULES)}
# The window lengths each account trades, each kept as its own account in <folder>/<length>/
# (split.py). The rewards account trades the daily window and isn't split.
LENGTHS = ("5m", "15m")
ACCOUNT_LENGTHS = {"kalshi": ("15m",), "snap": ("15m",), "rewards": ()}
MAKERS = {"maker": "maker", "makerlate": "maker_late"}  # account -> its key in live.json
CHUNK = 256 * 1024
LOOKBACK = {"5m": 60, "15m": 120}  # seconds of price shown before a window starts


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _lines_backwards(path: Path) -> Iterator[str]:
    """The file's lines, last first."""
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        position = f.tell()
        rest = b""
        while position > 0:
            size = min(CHUNK, position)
            position -= size
            f.seek(position)
            block = f.read(size) + rest
            lines = block.split(b"\n")
            rest = lines[0]  # may be cut off: keep it for the next block
            for line in reversed(lines[1:]):
                if line.strip():
                    yield line.decode(errors="replace")
        if rest.strip():
            yield rest.decode(errors="replace")


def tail_rows(path: Path, since: float, key: str = "t") -> list[dict]:
    """The rows of a JSON-lines file whose `key` is at least `since`, in file order. Rows
    are in time order, so reading stops at the first older one."""
    if not path.exists():
        return []
    rows = []
    for line in _lines_backwards(path):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get(key, 0) < since:
            break
        rows.append(row)
    rows.reverse()
    return rows


def day_folders(data: Path, start: float, end: float) -> list[Path]:
    first = datetime.fromtimestamp(start, UTC).date()
    last = datetime.fromtimestamp(end, UTC).date()
    out, day = [], first
    while day <= last:
        out.append(data / str(day))
        day += timedelta(days=1)
    return out


def rows_between(data: Path, name: str, start: float, end: float) -> list[dict]:
    rows = []
    for folder in day_folders(data, start, end):
        rows += [r for r in tail_rows(folder / f"{name}.jsonl", start) if r.get("t", 0) <= end]
    return rows


def slug_window(slug: str) -> tuple[str, int, int] | None:
    """(horizon, start, end) from a window's slug."""
    try:
        horizon = slug.split("-")[3]
        started = datetime.strptime(slug[-16:], "%Y-%m-%d-%H%Mz").replace(tzinfo=UTC)
    except (IndexError, ValueError):
        return None
    if horizon not in HORIZONS:
        return None
    start = int(started.timestamp())
    return horizon, start, start + HORIZONS[horizon]


def window_series(data: Path, slug: str, bias: float = 0.0, now: float | None = None) -> dict:
    """A window's charts: BTC's live price (corrected by `bias`) and the feed from a little
    before its start, and the fair values and quote through it."""
    found = slug_window(slug)
    if not found:
        return {"error": "unknown window"}
    horizon, start, end = found
    now = time.time() if now is None else now
    until = min(end + 2, now)
    since = start - LOOKBACK[horizon]
    price = [[r["t"], round(r["est"] + bias, 2)] for r in rows_between(data, "spot", since, until)
             if r.get("est") is not None]
    feed = [[r["t"], r["px"]] for r in rows_between(data, "index", since, until)]
    prob = []
    for r in rows_between(data, "fair", start, until):
        w = r.get(horizon)
        if w and w.get("slug") == slug:
            prob.append([r["t"], w.get("live"), w.get("feed"), w.get("bid"), w.get("ask")])
    settled = next((w for w in recent_windows(data, end + 1800, days=1, now=now)
                    if w["slug"] == slug), None)
    return {"slug": slug, "h": horizon, "start": start, "end": end, "price": price,
            "feed": feed, "prob": prob, "window": settled}


def recent_windows(data: Path, until: float | None = None, days: int = 2,
                   now: float | None = None, horizon: str | None = None) -> list[dict]:
    """Settled windows of the last `days` days that the recorder saw (of one length, or both),
    newest first, each with the paper trade it got and the market maker's result, if any."""
    now = time.time() if now is None else now
    until = now if until is None else until
    paper, maker = {}, {}
    for length in (LENGTHS if horizon is None else (horizon,)):
        paper.update({r["slug"]: r for r in Paper(data / "paper" / length,
                                                  read_only=True).history(10_000)})
        maker.update(MakerAccount(data / "paper-maker" / length, read_only=True,
                                  keep_fills=0).settled)
    rows: dict[str, dict] = {}
    for back in range(days, -1, -1):
        day = datetime.fromtimestamp(until - back * 86400, UTC).date()
        path = data / str(day) / "windows.jsonl"
        if path.exists():
            for line in path.read_text().splitlines():
                try:
                    w = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if w.get("outcome") and (horizon is None or w.get("h") == horizon):
                    rows[w["slug"]] = {**w, "paper": paper.get(w["slug"]),
                                       "maker": maker.get(w["slug"])}
    return sorted(rows.values(), key=lambda w: w["end"], reverse=True)


def account_lengths(account: str) -> tuple[str, ...]:
    return ACCOUNT_LENGTHS.get(account, LENGTHS)


def paper_view(data: Path, live: dict | None, account: str = "model",
               horizon: str = "15m") -> dict:
    """One paper account's view for one window length (the rewards account has one view)."""
    folder, rules = ACCOUNTS[account]
    path = data / folder if account == "rewards" else data / folder / horizon
    mids = {}
    for w in ((live or {}).get("windows") or {}).values():
        if w.get("bid") is not None and w.get("ask") is not None:
            mids[w["slug"]] = (w["bid"] + w["ask"]) / 2
    if account == "rewards":
        r = (live or {}).get("rewards") or {}
        maker = RewardAccount(path, rules, read_only=True, keep_fills=300)
        summary = maker.summary({r["slug"]: r["mid"]} if r.get("mid") is not None else {})
        summary["now"] = (r.get("summary") or {}).get("now")  # the recorder's, this second
        working = {r["slug"]: {**r["working"], "h": "1d", "end": r["end"]}} \
            if r.get("working") else {}
        return {"kind": "maker", "summary": summary, "windows": maker.history(300),
                "fills": maker.fills(300), "equity": maker.equity_curve(), "working": working,
                "program": r.get("program"), "mid": r.get("mid")}
    if account in MAKERS:
        maker = MakerAccount(path, rules, read_only=True, keep_fills=300)
        key = MAKERS[account]
        working = {w["slug"]: {**w[key], "h": h, "end": w["end"]}
                   for h, w in ((live or {}).get("windows") or {}).items()
                   if w.get(key) and h == horizon}
        return {"kind": "maker", "summary": maker.summary(mids), "windows": maker.history(300),
                "fills": maker.fills(300), "equity": maker.equity_curve(), "working": working}
    paper = Paper(path, rules, read_only=True, delay=ORDER_DELAY)
    view = {"kind": "taker", "summary": paper.summary(mids), "trades": paper.history(300),
            "equity": paper.equity_curve()}
    if (path / INSTANT).exists():  # its record before orders arrived a second late
        before = Paper(path, rules, read_only=True, file=INSTANT)
        view["before"] = {k: before.summary()[k] for k in ("trades", "wins", "realized")}
    if account == "ai":  # what this length's model was trained on, as the recorder has it
        view["model"] = ((live or {}).get("ai") or {}).get(horizon)
    return view


REPORT_FILES = {"history": "calibration", "recorded": "recorded", "strategies": "research",
                "making": "making", "tape": "tape", "indicators": "indicators",
                "scalp": "scalp", "timing": "timing", "btc": "btc", "edges": "edges", "ai": "ai"}


def reports(data: Path, horizon: str = "15m") -> dict:
    """One window length's latest reports, by the Research page's tabs."""
    folder = data / "reports"
    return {tab: read_json(folder / f"{name}-{horizon}-latest.json")
            for tab, name in REPORT_FILES.items()}


def folder_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):  # a file removed meanwhile
                total += (Path(root) / name).stat().st_size
    return total


def coverage(data: Path) -> dict:
    """Which days the recorder saved (with sizes), and what history holds."""
    recorded = []
    for folder in sorted(data.glob("????-??-??"), reverse=True)[:14]:
        files = {p.stem: p.stat().st_size for p in folder.glob("*.jsonl")}
        recorded.append({"day": folder.name, "bytes": sum(files.values()), "files": files})
    history = days_with(data, "windows")
    return {
        "recorded": recorded,
        "history": {"days": len(history), "first": str(history[0]) if history else None,
                    "last": str(history[-1]) if history else None},
        "total_bytes": folder_size(data) if data.exists() else 0,
    }


def recent_events(data: Path, now: float, limit: int = 60) -> list[dict]:
    rows = []
    for back in (1, 0):
        day = datetime.fromtimestamp(now - back * 86400, UTC).date()
        rows += tail_rows(data / str(day) / "events.jsonl", now - 2 * 86400)
    return sorted(rows, key=lambda r: r.get("t", 0), reverse=True)[:limit]


def log_tail(path: Path, lines: int = 40) -> list[str]:
    if not path.exists():
        return []
    out = []
    for line in _lines_backwards(path):
        out.append(line)
        if len(out) >= lines:
            break
    return list(reversed(out))
