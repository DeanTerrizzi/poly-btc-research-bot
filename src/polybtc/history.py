"""polybtc-history: downloads past windows and the BTC index from Polymarket US.

Polymarket US keeps about 30 days of the 1-second index and about 3-4 weeks of past window
markets, so this keeps our own copy before they disappear. The background service runs it
every hour. Each run fetches only complete UTC days it doesn't have yet, oldest first, since
those disappear first.

data/history/index/DAY.jsonl    every second of the index that day: {"t", "px", "n"}
data/history/windows/DAY.jsonl  every 5m and 15m window that started that day: its price to
                                beat, settlement price, outcome and fee rate, plus "prices":
                                [[minute start, Up price, Down price], ...]. Each price is what
                                buying that side cost about a minute after the minute start.
data/history/hourly/DAY.jsonl   the same for the hourly (1h) windows
data/history/kalshi/DAY.jsonl   Kalshi's 15-minute BTC markets (KXBTC15M, the same bet as the
                                15m windows): {"ticker", "start", "end", "strike", "settle",
                                "outcome", "candles": [[minute end, yes bid, yes ask, volume]]}
data/history/tape/DAY.csv.gz    every trade on the BTC windows, from Polymarket's public
                                trade tape (tape.py), unless run with --no-tape
data/history/coinbase/DAY.csv.gz  Coinbase's one-minute BTC-USD candles (btc.py), two years
                                back, unless run with --no-coinbase

After the downloads, when there's a day of windows or of the tape the AI hasn't learned from,
it retrains that length's AI (ai.py: data/ai/model-5m.json and model-15m.json, which the
recorder reloads, and the reports), unless run with --no-ai.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from polybtc.api import ApiError, IndexPrint, Pacer, PublicClient, WindowMarket
from polybtc.feed import PAGE
from polybtc.kalshi import KalshiClient, KalshiMarket
from polybtc.locking import AlreadyRunning, hold
from polybtc.windows import HORIZONS, Window

DATA_DIR = Path("data")
DAYS = 30
SLUGS_PER_REQUEST = 100


def history_dir(data: Path) -> Path:
    return data / "history"


def day_start(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


WINDOWS, HOURLY = ("5m", "15m"), ("1h",)


def windows_of(day: date, horizons: tuple[str, ...] = WINDOWS) -> list[Window]:
    """Every window of these lengths starting on this UTC day."""
    start = day_start(day)
    return [
        Window(horizon, t)
        for horizon in horizons
        for t in range(start, start + 86400, HORIZONS[horizon])
    ]


def fetch_index_day(client: PublicClient, day: date) -> list[IndexPrint]:
    start, end = day_start(day), day_start(day) + 86400 - 1
    got: dict[int, IndexPrint] = {}
    t = start
    while t <= end:
        page_end = min(t + PAGE - 1, end)
        for p in client.index(t, page_end):
            if start <= p.ts <= end:
                got[p.ts] = p
        t = page_end + 1
    return [got[t] for t in sorted(got)]


def window_row(m: WindowMarket, prices: list[tuple[int, float, float]]) -> dict:
    return {
        "slug": m.slug,
        "h": m.horizon,
        "start": m.start,
        "end": m.end,
        "to_beat": m.price_to_beat,
        "settle": m.settlement_price,
        "outcome": m.outcome,
        "fee": m.fee_coefficient,
        "prices": [list(p) for p in prices],
    }


def fetch_windows_day(client: PublicClient, day: date, workers: int = 6,
                      horizons: tuple[str, ...] = WINDOWS) -> list[dict]:
    slugs = [w.slug for w in windows_of(day, horizons)]
    markets: list[WindowMarket] = []
    for i in range(0, len(slugs), SLUGS_PER_REQUEST):
        markets += client.markets(slugs[i : i + SLUGS_PER_REQUEST])
    markets.sort(key=lambda m: (m.start, m.horizon))

    def prices(m: WindowMarket):
        return client.price_history(m.slug, m.start, m.end + 120)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        histories = list(pool.map(prices, markets))
    return [window_row(m, h) for m, h in zip(markets, histories, strict=True)]


def kalshi_row(m: KalshiMarket, candles: list) -> dict:
    return {"ticker": m.ticker, "start": m.start, "end": m.end, "strike": m.strike,
            "settle": m.settle, "outcome": m.outcome, "candles": [list(c) for c in candles]}


def fetch_kalshi_day(client: KalshiClient, day: date, workers: int = 4) -> list[dict]:
    """Kalshi's 15-minute BTC markets that started on this UTC day, with their candles."""
    start = day_start(day)
    markets = [m for m in client.markets(start + 1, start + 86400 + 900)
               if start <= m.start < start + 86400]
    markets.sort(key=lambda m: m.start)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        candles = list(pool.map(client.candles, markets))
    return [kalshi_row(m, c) for m, c in zip(markets, candles, strict=True)]


def load_kind(data: Path, kind: str, day: date) -> list[dict]:
    path = history_dir(data) / kind / f"{day}.jsonl"
    return read_rows(path) if path.exists() else []


def write_rows(path: Path, rows: list[dict]) -> None:
    """Write all rows at once: a file that exists is always complete."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        for row in rows:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def read_rows(path: Path) -> list[dict]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def load_index(data: Path, day: date) -> dict[int, float]:
    path = history_dir(data) / "index" / f"{day}.jsonl"
    if not path.exists():
        return {}
    return {r["t"]: r["px"] for r in read_rows(path)}


def load_windows(data: Path, day: date) -> list[dict]:
    path = history_dir(data) / "windows" / f"{day}.jsonl"
    return read_rows(path) if path.exists() else []


def days_with(data: Path, kind: str) -> list[date]:
    folder = history_dir(data) / kind
    if not folder.exists():
        return []
    return sorted(date.fromisoformat(p.stem) for p in folder.glob("*.jsonl"))


def update(
    client: PublicClient,
    data: Path,
    today: date,
    days: int = DAYS,
    workers: int = 6,
    say: Callable[[str], None] = print,
    kalshi: KalshiClient | None = None,
) -> int:
    """Fetch any complete day in the last `days` that's missing. Returns days fetched.
    A day that fails is reported and left for the next run."""
    root = history_dir(data)
    fetched = 0
    for back in range(days, 0, -1):
        day = today - timedelta(days=back)
        try:
            parts = _update_day(client, root, day, workers, kalshi)
        except (httpx.HTTPError, ApiError) as e:
            say(f"{day}  failed, will retry next run: {e!r}"[:300])
            continue
        if parts:
            fetched += 1
            say(f"{day}  " + ", ".join(parts))
    have = days_with(data, "windows")
    if have:
        say(f"History has windows for {len(have)} days, {have[0]} to {have[-1]}.")
    return fetched


def _update_day(client: PublicClient, root: Path, day: date, workers: int,
                kalshi: KalshiClient | None = None) -> list[str]:
    parts = []
    index_path = root / "index" / f"{day}.jsonl"
    if not index_path.exists():
        prints = fetch_index_day(client, day)
        if prints:
            write_rows(index_path, [{"t": p.ts, "px": p.price, "n": p.ticks} for p in prints])
            parts.append(f"index {len(prints):,} seconds")
    windows_path = root / "windows" / f"{day}.jsonl"
    if not windows_path.exists():
        rows = fetch_windows_day(client, day, workers)
        if rows:
            write_rows(windows_path, rows)
            settled = sum(1 for r in rows if r["outcome"])
            parts.append(f"windows {len(rows)} ({settled} settled)")
    hourly_path = root / "hourly" / f"{day}.jsonl"
    if not hourly_path.exists():
        rows = fetch_windows_day(client, day, workers, HOURLY)
        if rows:
            write_rows(hourly_path, rows)
            parts.append(f"hourly {len(rows)}")
    kalshi_path = root / "kalshi" / f"{day}.jsonl"
    if kalshi is not None and not kalshi_path.exists():
        rows = fetch_kalshi_day(kalshi, day)
        if rows:
            write_rows(kalshi_path, rows)
            parts.append(f"kalshi {len(rows)}")
    return parts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="data folder")
    parser.add_argument("--days", type=int, default=DAYS, help="how many days back to look")
    parser.add_argument("--rate", type=float, default=6.0, help="most requests a second")
    parser.add_argument("--workers", type=int, default=6, help="requests at once")
    parser.add_argument("--no-tape", action="store_true",
                        help="skip the trade tape (about 15 s and 10 MB a day)")
    parser.add_argument("--no-coinbase", action="store_true",
                        help="skip Coinbase's one-minute candles (a few seconds a day)")
    parser.add_argument("--no-ai", action="store_true",
                        help="don't retrain the AI on new days (ai.py, a minute or two)")
    args = parser.parse_args(argv)
    try:
        held = hold(args.data / ".history.lock")
    except AlreadyRunning:
        print("Already downloading history in another window or the background service.")
        return
    client = PublicClient(pacer=Pacer(args.rate), attempts=5, timeout=30.0)
    kalshi = KalshiClient(pacer=Pacer(args.rate))
    try:
        today = datetime.now(UTC).date()
        update(client, args.data, today, args.days, args.workers,
               say=lambda line: print(line, flush=True), kalshi=kalshi)
        if not args.no_tape:
            from polybtc import tape

            tape.update(args.data, say=lambda line: print(line, flush=True))
        if not args.no_coinbase:
            from polybtc import btc

            btc.update(args.data, say=lambda line: print(line, flush=True))
        if not args.no_ai:
            from polybtc import ai

            if ai.update(args.data, say=lambda line: print(line, flush=True)):
                print("Retrained the AI on the new data.", flush=True)
    finally:
        client.close()
        kalshi.close()
        held.close()


if __name__ == "__main__":
    main()
