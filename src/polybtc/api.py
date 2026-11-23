"""Polymarket US's public market data: the BTC Up or Down markets, their order books, and the
BTC index price they settle on. None of it needs an account or API key.

Docs: https://docs.polymarket.us/api-reference/market/overview and
https://docs.polymarket.us/api-reference/asset-prices/overview

Each market has one order book, quoted for "Yes" (Up). Buying Down means buying "No" (the
short side) at 1 - the best Yes bid.

Freshness, measured 2026-11-18: the order book and best-bid/offer endpoints are cached by
Polymarket's CDN for 30 seconds (`cache-control: max-age=30`), so they can be 30 s old. The
market itself (`/v1/market/slug/...`) and the index are not cached: the market's best bid and
ask are live, and the index runs about a second behind. Live full books need the WebSocket,
which needs API keys.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime

import httpx

GATEWAY = "https://gateway.polymarket.us"
USER_AGENT = "polybtc/0.1"
RESOLVED = "MARKET_STATUS_RESOLVED"
OPEN = "MARKET_STATE_OPEN"
MAX_CANDLES = 3600  # the most candles one asset-price request returns


class ApiError(Exception):
    """The API answered with an error, or with something we couldn't read."""


class NotFound(ApiError):
    """HTTP 404: no such market (or not any more: old windows' markets are removed)."""


@dataclass(frozen=True)
class Level:
    price: float
    qty: float


@dataclass(frozen=True)
class Book:
    """One market's order book, for Yes (Up)."""

    slug: str
    bids: tuple[Level, ...]  # best (highest) first
    asks: tuple[Level, ...]  # best (lowest) first
    state: str
    exchange_time: str | None

    @property
    def best_bid(self) -> float | None:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0].price if self.asks else None

    @property
    def is_open(self) -> bool:
        return self.state == OPEN


@dataclass(frozen=True)
class WindowMarket:
    """One window's market: its timing, the price to beat, and (once settled) the result."""

    slug: str
    horizon: str
    start: int  # unix seconds
    end: int
    price_to_beat: float | None  # set when the window starts
    settlement_price: float | None  # set when it settles
    status: str
    fee_coefficient: float
    tick: float
    min_qty: float
    best_bid: float | None = None  # live best Yes (Up) bid
    best_ask: float | None = None  # live best Yes (Up) ask

    @property
    def resolved(self) -> bool:
        return self.status == RESOLVED and self.settlement_price is not None

    @property
    def outcome(self) -> str | None:
        """'up' or 'down' once settled. Up wins ties: the rule is end >= start."""
        if not self.resolved or self.price_to_beat is None:
            return None
        return "up" if self.settlement_price >= self.price_to_beat else "down"


@dataclass(frozen=True)
class IndexPrint:
    """One second of the BTC index (the asset-price feed, close of a 1-second candle)."""

    ts: int  # unix seconds, the second's start
    price: float
    ticks: int  # 0 means the feed had no update and carried the last price forward


def _unix(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp())


def _money(obj: dict | None) -> float | None:
    if not obj or obj.get("value") in (None, ""):
        return None
    return float(obj["value"])


def _levels(rows: list[dict] | None, best_first_desc: bool) -> tuple[Level, ...]:
    levels = [Level(float(r["px"]["value"]), float(r["qty"])) for r in rows or []]
    levels.sort(key=lambda lv: lv.price, reverse=best_first_desc)
    return tuple(lv for lv in levels if lv.qty > 0)


def parse_book(data: dict) -> Book:
    md = data.get("marketData", data)
    try:
        return Book(
            slug=md["marketSlug"],
            bids=_levels(md.get("bids"), best_first_desc=True),
            asks=_levels(md.get("offers"), best_first_desc=False),
            state=md.get("state", ""),
            exchange_time=md.get("transactTime"),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise ApiError(f"couldn't read order book: {e!r}") from e


def parse_market(data: dict) -> WindowMarket:
    m = data.get("market", data)
    try:
        terms = m["assetPriceTerms"]
        return WindowMarket(
            slug=m["slug"],
            horizon=terms["horizon"],
            start=_unix(terms["windowStart"]),
            end=_unix(terms["windowEnd"]),
            price_to_beat=_money(terms.get("priceToBeat")),
            settlement_price=_money(terms.get("settlementPrice")),
            status=m.get("status", ""),
            fee_coefficient=float(m["feeCoefficient"]),
            tick=float(m.get("orderPriceMinTickSize") or 0.01),
            min_qty=float(m.get("minimumTradeQty") or 1),
            best_bid=_money(m.get("bestBidQuote")),
            best_ask=_money(m.get("bestAskQuote")),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise ApiError(f"couldn't read market: {e!r}") from e


def parse_index(data: dict) -> list[IndexPrint]:
    try:
        series = data["series"]
        if not series:
            return []
        return [
            IndexPrint(int(c["timestamp"]), float(c["close"]), int(c.get("tickCount", 0)))
            for c in series[0]["candles"]
        ]
    except (KeyError, TypeError, ValueError) as e:
        raise ApiError(f"couldn't read index prices: {e!r}") from e


def parse_price_history(data: dict) -> list[tuple[int, float, float]]:
    """(minute start, Up price, Down price) points. Up's price comes from the best ask and
    Down's from 1 - the best bid, so they're what each side cost to buy then."""
    try:
        return [
            (int(p["timestamp"]), float(p["longPrice"]), float(p["shortPrice"]))
            for p in data.get("history") or []
        ]
    except (KeyError, TypeError, ValueError) as e:
        raise ApiError(f"couldn't read price history: {e!r}") from e


class Pacer:
    """Spaces requests out to at most `per_second`, across threads."""

    def __init__(self, per_second: float, clock=time.monotonic, sleep=time.sleep):
        self.gap = 1.0 / per_second
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        with self.lock:
            now = self.clock()
            at = max(now, self.next_at)
            self.next_at = at + self.gap
        if at > now:
            self.sleep(at - now)


class PublicClient:
    """Reads Polymarket US's public endpoints. Retries briefly on rate limits and server errors.

    The Retail API allows 25 requests a second, counted per IP address.
    """

    def __init__(
        self,
        base_url: str = GATEWAY,
        timeout: float | httpx.Timeout = 10.0,
        http: httpx.Client | None = None,
        sleep=time.sleep,
        pacer: Pacer | None = None,
        attempts: int = 3,
    ):
        self.http = http or httpx.Client(
            base_url=base_url, timeout=timeout, headers={"User-Agent": USER_AGENT}
        )
        self.sleep = sleep
        self.pacer = pacer
        self.attempts = attempts

    def _get(self, path: str, params: dict | list | None = None) -> dict:
        for attempt in range(self.attempts):
            if self.pacer:
                self.pacer.wait()
            response = self.http.get(path, params=params)
            retryable = response.status_code == 429 or response.status_code >= 500
            if retryable and attempt + 1 < self.attempts:
                wait = float(response.headers.get("Retry-After") or 0.5 * 2**attempt)
                self.sleep(min(wait, 30.0))
                continue
            if response.status_code == 404:
                raise NotFound(f"GET {path}: not found")
            if response.status_code != 200:
                raise ApiError(f"GET {path}: HTTP {response.status_code} {response.text[:200]}")
            return response.json()
        raise AssertionError("unreachable")

    def market(self, slug: str) -> WindowMarket:
        return parse_market(self._get(f"/v1/market/slug/{slug}"))

    def incentives(self, params: dict) -> dict:
        """The liquidity programs (rewards.parse_programs reads them)."""
        return self._get("/v1/incentives", params)

    def markets(self, slugs: list[str]) -> list[WindowMarket]:
        """Several markets in one request (at most 150 slugs). Unknown slugs are left out."""
        params = [("slug", s) for s in slugs] + [("limit", len(slugs))]
        return [parse_market(m) for m in self._get("/v1/markets", params).get("markets") or []]

    def book(self, slug: str) -> Book:
        return parse_book(self._get(f"/v1/markets/{slug}/book"))

    def price_history(self, slug: str, start: int, end: int) -> list[tuple[int, float, float]]:
        """A market's prices about once a minute between `start` and `end` (unix seconds).
        Each point is labeled with its minute's start but was taken near its end."""
        params = {"symbol": slug, "timestamp.startTimestamp": start,
                  "timestamp.endTimestamp": end, "fidelity": 1}
        return parse_price_history(self._get("/v1/price-history", params))

    def index(self, start: int, end: int = 0, asset: str = "crypto:btc") -> list[IndexPrint]:
        """1-second BTC index prints from `start` to `end` (0 = now), at most 3600 of them.

        The newest second can still change, so callers treat it as provisional.
        """
        params = {"assets": asset, "from": start, "bucket": "ASSET_PRICE_BUCKET_1S"}
        if end:
            params["to"] = end
        return parse_index(self._get("/v1/asset-prices/history", params))

    def close(self) -> None:
        self.http.close()
