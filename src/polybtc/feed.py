"""BTC's official 1-second index, read in its own thread.

Polymarket US's index endpoint (/v1/asset-prices/history) answers in about a second however
little is asked for: 700-1,000 ms for the last 5 seconds or for a full hour (measured
2026-11-22). The recorder used to wait for it every step, so its steps ran just past the next
second and skipped it: 5-45% of seconds went unrecorded, depending on the hour. `IndexFeed` reads
it in the background instead, and each step takes whatever has arrived. Catching up a day after
a restart or a sleep (25 reads) happens here too, without holding up the recording.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from polybtc.api import MAX_CANDLES, IndexPrint, PublicClient

# Seconds per read when catching up. The API rounds a past `to` up by up to 10 s and then trims
# `from` to stay within 3600 candles, so a full 3600 would lose the first seconds.
PAGE = MAX_CANDLES - 20
FINAL_AFTER = 2  # the newest seconds can still change: read them again next time
MIN_GAP = 1.0  # seconds between the starts of two reads, at most one a second
RETRY = 2.0  # seconds to wait after a failed read


def fetch_index(client: PublicClient, start: int, now: float) -> list[IndexPrint]:
    """Every index second from `start` to now, in pages the API allows."""
    prints: list[IndexPrint] = []
    while int(now) - start + 1 > PAGE:
        end = start + PAGE - 1
        prints += client.index(start, end)
        start = end + 1
    prints += client.index(start)
    return prints


class IndexFeed:
    """Reads the index in a background thread, from where the recorder says it needs it."""

    def __init__(self, client: PublicClient, clock=time.time,
                 fetch: Callable[[PublicClient, int, float], list] = fetch_index):
        self.client = client
        self.clock = clock
        self.fetch = fetch
        self.lock = threading.Lock()
        self.start_at: int | None = None  # the next second to read
        self.batches: list[list[IndexPrint]] = []
        self.errors: list[Exception] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def want(self, start: int) -> None:
        """The recorder needs the index from `start` on (its newest final second, plus one)."""
        with self.lock:
            if self.start_at is None or start > self.start_at:
                self.start_at = start

    def drain(self) -> tuple[list[list[IndexPrint]], Exception | None]:
        """What arrived since last time, and the latest error if a read failed meanwhile."""
        with self.lock:
            batches, self.batches = self.batches, []
            error = self.errors[-1] if self.errors else None
            self.errors = []
        return batches, error

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="index-feed", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.client.close()

    def read_once(self) -> bool:
        """One read from where it's needed. False if it failed."""
        with self.lock:
            start = self.start_at
        if start is None:
            return True
        try:
            got = self.fetch(self.client, start, self.clock())
        except Exception as e:  # noqa: BLE001 - reported to the recorder, which logs it
            with self.lock:
                self.errors.append(e)
            return False
        with self.lock:
            self.batches.append(got)
            if got:  # next time, from just before the newest seconds (they can still change)
                newest = max(p.ts for p in got)
                self.start_at = max(self.start_at or 0, newest - FINAL_AFTER)
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            began = time.monotonic()
            with self.lock:
                waiting = self.start_at is None
            if waiting:
                self._stop.wait(0.05)
                continue
            ok = self.read_once()
            pause = MIN_GAP if ok else RETRY
            self._stop.wait(max(0.0, pause - (time.monotonic() - began)))
