"""Nowcast: BRTI right now, from the exchanges' live prices, checked against the feed.

The feed tells us exactly what BRTI averaged over each past minute. So each second we can
compare that with the average of our own live estimates over the same 60 seconds. The
difference is our estimate's offset from BRTI: a few exchanges' midpoints aren't quite
BRTI's consolidated order book, but the gap is steady. `Nowcast` keeps the last hour of
those differences. Their mean (`bias`) is added to every estimate, and their spread
(`error`) says how far off a corrected estimate tends to be, which the live model adds to
its uncertainty.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping

from polybtc.fairvalue import AVERAGE_PRINTS

WINDOW = 3600  # seconds of differences kept
MIN_CHECKS = 120  # fewest differences before trusting bias and error
DEFAULT_ERROR = 5.0  # dollars, until then
KEEP = 2 * 3600  # seconds of estimates kept
FILL_GAP = 5  # seconds: a gap up to this long is filled by carrying the last estimate forward


class Nowcast:
    def __init__(self, window: int = WINDOW):
        self.window = window
        self.raw: dict[int, float] = {}  # second -> the exchanges' median midpoint
        self.last: int | None = None  # the newest second in `raw`
        self.diffs: deque[tuple[int, float]] = deque()  # (second, feed - our 60 s average)
        self._sum = 0.0
        self._sum_sq = 0.0

    def add(self, second: int, estimate: float) -> None:
        """Our estimate for `second`. A second or few skipped just before get the last
        estimate carried forward, so a slow step doesn't break the minute's average."""
        if self.last is not None and 1 < second - self.last <= FILL_GAP:
            carried = self.raw[self.last]
            for missed in range(self.last + 1, second):
                self.raw[missed] = carried
        self.raw[second] = estimate
        self.last = second if self.last is None else max(self.last, second)
        if len(self.raw) > KEEP + 600:
            cutoff = second - KEEP
            self.raw = {s: v for s, v in self.raw.items() if s >= cutoff}

    def check(self, feed: Mapping[int, float], second: int) -> float | None:
        """Compare the feed at `second` with our estimates' average over the 60 seconds to it.
        Returns the difference, or None without all 60 estimates."""
        if second not in feed:
            return None
        ours = [self.raw.get(s) for s in range(second - AVERAGE_PRINTS + 1, second + 1)]
        if any(v is None for v in ours):
            return None
        diff = feed[second] - sum(ours) / AVERAGE_PRINTS
        self.diffs.append((second, diff))
        self._sum += diff
        self._sum_sq += diff * diff
        while self.diffs and self.diffs[0][0] <= second - self.window:
            _, old = self.diffs.popleft()
            self._sum -= old
            self._sum_sq -= old * old
        return diff

    @property
    def ready(self) -> bool:
        return len(self.diffs) >= MIN_CHECKS

    @property
    def bias(self) -> float:
        return self._sum / len(self.diffs) if self.ready else 0.0

    @property
    def error(self) -> float:
        if not self.ready:
            return DEFAULT_ERROR
        n = len(self.diffs)
        variance = max(0.0, self._sum_sq / n - (self._sum / n) ** 2)
        return max(0.5, math.sqrt(variance))
