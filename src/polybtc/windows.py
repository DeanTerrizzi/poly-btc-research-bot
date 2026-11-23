"""The BTC Up or Down windows: which one is open at a given moment, and its market's name.

A 5-minute window starts on every multiple of 5 minutes (UTC), a 15-minute window on every
multiple of 15. Polymarket US names each window's market after its start, for example
`cpc-btc-updown-5m-2026-11-18-0505z` for 05:05-05:10 UTC.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

HORIZONS = {"5m": 300, "15m": 900, "1h": 3600}


@dataclass(frozen=True, order=True)
class Window:
    horizon: str  # "5m" or "15m"
    start: int  # unix seconds, UTC

    @property
    def length(self) -> int:
        return HORIZONS[self.horizon]

    @property
    def end(self) -> int:
        return self.start + self.length

    @property
    def slug(self) -> str:
        start = datetime.fromtimestamp(self.start, UTC)
        return f"cpc-btc-updown-{self.horizon}-{start:%Y-%m-%d-%H%M}z"

    def seconds_left(self, now: float) -> float:
        return max(0.0, self.end - now)

    def next(self) -> Window:
        return Window(self.horizon, self.end)


def window_at(horizon: str, now: float) -> Window:
    """The window of this horizon that is open at `now` (unix seconds)."""
    length = HORIZONS[horizon]
    return Window(horizon, int(now // length) * length)
