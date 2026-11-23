"""Kalshi's public market data, for its 15-minute BTC market (series KXBTC15M).

Kalshi's KXBTC15M is the same bet as Polymarket US's 15-minute window: "If the simple average
of the sixty seconds of CF Benchmarks' BRTI before [the end] is at least the simple average of
the sixty seconds of CF Benchmarks' BRTI before [the start], then the market resolves to Yes",
on the same quarter hours. On 2026-11-18 its strikes and settlement values matched Polymarket
US's to the cent. So Yes on Kalshi plus Down on Polymarket (or Up plus No) pays exactly $1,
whichever way BTC goes.

Fees (KXBTC15M's fee_type is "quadratic", so makers pay none): a taker pays
0.07 x contracts x price x (1 - price), rounded up to the cent per order.

Reading needs no account: https://api.elections.kalshi.com/trade-api/v2 (docs.kalshi.com).
The market endpoints are cached by Kalshi's CDN (5 s for one market, 15 s for lists); the
order book (/markets/{ticker}/orderbook) isn't, so live quotes come from there (`book`).
Tickers name the window's end in New York time (KXBTC15M-26NOV180400 ends 04:00 EST), so this
works from each market's close_time instead.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

import httpx

from polybtc.api import Pacer

BASE = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"
TAKER = 0.07


def taker_fee(price: float, contracts: float = 1.0) -> float:
    """Kalshi's taker fee before its round-up to the cent (per order)."""
    return TAKER * contracts * price * (1 - price)


def pair_options(pm_bid: float | None, pm_ask: float | None, theta: float,
                 k_bid: float | None, k_ask: float | None, k_bid_size: float | None = None,
                 k_ask_size: float | None = None) -> list[dict]:
    """The two pairs that pay exactly $1 between Polymarket's 15-minute window and Kalshi's
    identical market, with their cost after taker fees (Kalshi's before its round-up):
    Polymarket Up + Kalshi No, and Kalshi Yes + Polymarket Down. "size" is what Kalshi offered
    at that price; Polymarket's size isn't known live without its WebSocket."""
    from polybtc.fees import taker_fee as pm_fee

    options = []
    if pm_ask is not None and k_bid is not None and 0 < pm_ask < 1 and 0 < k_bid < 1:
        pm, kn = pm_ask, 1 - k_bid
        options.append({"legs": "Polymarket Up + Kalshi No", "pm": pm, "kalshi": kn,
                        "size": k_bid_size,
                        "cost": pm + pm_fee(pm, theta=theta) + kn + taker_fee(kn)})
    if pm_bid is not None and k_ask is not None and 0 < pm_bid < 1 and 0 < k_ask < 1:
        pm, ky = 1 - pm_bid, k_ask
        options.append({"legs": "Kalshi Yes + Polymarket Down", "pm": pm, "kalshi": ky,
                        "size": k_ask_size,
                        "cost": ky + taker_fee(ky) + pm + pm_fee(pm, theta=theta)})
    return [{**o, "profit": 1 - o["cost"]} for o in options]


def best_pair(pm_bid: float | None, pm_ask: float | None, theta: float,
              k_bid: float | None, k_ask: float | None, k_bid_size: float | None = None,
              k_ask_size: float | None = None) -> dict | None:
    """The cheaper of `pair_options`, or None without prices."""
    options = pair_options(pm_bid, pm_ask, theta, k_bid, k_ask, k_bid_size, k_ask_size)
    return min(options, key=lambda o: o["cost"]) if options else None


def _unix(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _dollars(value) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


@dataclass(frozen=True)
class KalshiMarket:
    ticker: str
    start: int  # unix seconds (open_time)
    end: int  # close_time
    strike: float | None  # floor_strike: BRTI's 60-second average at the start
    settle: float | None  # expiration_value, once settled
    result: str  # "yes", "no" or "" while open
    yes_bid: float | None
    yes_ask: float | None
    yes_bid_size: float | None = None  # contracts at the best bid
    yes_ask_size: float | None = None

    @property
    def outcome(self) -> str | None:
        return {"yes": "up", "no": "down"}.get(self.result)


def parse_market(m: dict) -> KalshiMarket:
    return KalshiMarket(
        ticker=m["ticker"], start=_unix(m["open_time"]), end=_unix(m["close_time"]),
        strike=_dollars(m.get("floor_strike")), settle=_dollars(m.get("expiration_value")),
        result=m.get("result") or "", yes_bid=_dollars(m.get("yes_bid_dollars")),
        yes_ask=_dollars(m.get("yes_ask_dollars")),
        yes_bid_size=_dollars(m.get("yes_bid_size_fp")),
        yes_ask_size=_dollars(m.get("yes_ask_size_fp")),
    )


@dataclass(frozen=True)
class Book:
    """Kalshi's top of book, in Yes terms. Kalshi lists bids for Yes and bids for No; a No bid
    at p is a Yes ask at 1 - p."""

    bid: float | None
    bid_size: float | None
    ask: float | None
    ask_size: float | None


def parse_book(data: dict) -> Book:
    book = data.get("orderbook_fp") or {}

    def best(levels):
        levels = [(float(p), float(q)) for p, q in levels or [] if float(q) > 0]
        return max(levels) if levels else (None, None)

    yes_bid, yes_size = best(book.get("yes_dollars"))
    no_bid, no_size = best(book.get("no_dollars"))
    return Book(yes_bid, yes_size, None if no_bid is None else round(1 - no_bid, 6), no_size)


def parse_candles(data: dict) -> list[tuple[int, float | None, float | None, float]]:
    """(minute end, yes bid at its close, yes ask at its close, contracts traded)."""
    out = []
    for c in data.get("candlesticks") or []:
        bid = _dollars((c.get("yes_bid") or {}).get("close_dollars"))
        ask = _dollars((c.get("yes_ask") or {}).get("close_dollars"))
        out.append((int(c["end_period_ts"]), bid, ask, float(c.get("volume_fp") or 0)))
    return out


class KalshiClient:
    """Kalshi's public API. Downloads retry a refused (429) or failed (5xx) request, waiting
    1, 2, 4, 8 s; the recorder's once-a-second reads use attempts=1 and a short timeout, since
    waiting inside its step stalls everything else it records (seen: 5-17 s stalls)."""

    def __init__(self, http: httpx.Client | None = None, pacer: Pacer | None = None,
                 sleep=time.sleep, attempts: int = 5, timeout: float | httpx.Timeout = 30.0):
        self.http = http or httpx.Client(base_url=BASE, timeout=timeout,
                                         headers={"User-Agent": "polybtc/0.1"})
        self.pacer = pacer
        self.sleep = sleep
        self.attempts = attempts

    def _get(self, path: str, params: dict | None = None) -> dict:
        for attempt in range(self.attempts):
            if self.pacer:
                self.pacer.wait()
            response = self.http.get(path, params=params)
            if (response.status_code == 429 or response.status_code >= 500) and \
                    attempt + 1 < self.attempts:
                self.sleep(min(30.0, 1.0 * 2**attempt))
                continue
            response.raise_for_status()
            return response.json()
        raise AssertionError("unreachable")

    def markets(self, start: int, end: int, status: str = "settled",
                series: str = SERIES) -> list[KalshiMarket]:
        """Markets of the series closing between `start` and `end` (unix seconds)."""
        out, cursor = [], None
        while True:
            params = {"series_ticker": series, "status": status, "min_close_ts": start,
                      "max_close_ts": end, "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            page = self._get("/markets", params)
            out += [parse_market(m) for m in page.get("markets") or []]
            cursor = page.get("cursor")
            if not cursor:
                return out

    def open_market(self, end: int, series: str = SERIES) -> KalshiMarket | None:
        """The open market of the series that closes at `end` (unix seconds). The list is
        cached up to 15 s, so a market just opened may not be there yet."""
        page = self._get("/markets", {"series_ticker": series, "status": "open", "limit": 20})
        markets = [parse_market(m) for m in page.get("markets") or []]
        return next((m for m in markets if m.end == end), None)

    def book(self, ticker: str, depth: int = 3) -> Book:
        """The live top of the order book (uncached)."""
        return parse_book(self._get(f"/markets/{ticker}/orderbook", {"depth": depth}))

    def market(self, ticker: str) -> KalshiMarket:
        return parse_market(self._get(f"/markets/{ticker}")["market"])

    def candles(self, market: KalshiMarket,
                series: str = SERIES) -> list[tuple[int, float | None, float | None, float]]:
        """One candle a minute through the market's life."""
        data = self._get(f"/series/{series}/markets/{market.ticker}/candlesticks",
                         {"start_ts": market.start, "end_ts": market.end, "period_interval": 1})
        return parse_candles(data)

    def trades(self, market: KalshiMarket, late: int = 120) -> dict:
        """The market's trades, added up: contracts by the side the taker bought, by phase
        ("late" is the last `late` seconds) and by the price the taker paid (to 0.1c)."""
        added: dict = {"yes": {"early": {}, "late": {}}, "no": {"early": {}, "late": {}}}
        cursor = None
        while True:
            params = {"ticker": market.ticker, "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            page = self._get("/markets/trades", params)
            for t in page.get("trades") or []:
                side = t.get("taker_outcome_side") or t.get("taker_side")
                if side not in ("yes", "no"):
                    continue
                price = float(t["yes_price_dollars"] if side == "yes" else t["no_price_dollars"])
                phase = "late" if market.end - _unix(t["created_time"]) <= late else "early"
                key = f"{price:.3f}"
                bucket = added[side][phase]
                bucket[key] = round(bucket.get(key, 0.0) + float(t.get("count_fp") or 0), 4)
            cursor = page.get("cursor")
            if not cursor or not page.get("trades"):
                return added

    def close(self) -> None:
        self.http.close()
