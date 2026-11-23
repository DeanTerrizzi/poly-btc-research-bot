"""Polymarket US's live market WebSocket: order books and trades as they happen (needs API keys).

wss://api.polymarket.us/v1/ws/markets (docs.polymarket.us/api-reference/websocket/markets).
The handshake carries the same signed headers as a REST request, for "GET" and the socket's
path. Each market gets two subscriptions: MARKET_DATA, the full order book with every update,
and TRADE, each trade with its maker's and taker's side.

`MarketStream` runs in a background thread with its own reconnecting loop, like `spot.Spot`.
The recorder tells it which markets to watch (`watch`) each second, and reads the latest book
(`book`) and the trades since it last asked (`drain_trades`). Without keys there's no stream,
and the recorder carries on with the public, delayed data.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass

import websockets

from polybtc.api import ApiError, Book, parse_book
from polybtc.auth import Keys

URL = "wss://api.polymarket.us/v1/ws/markets"
PATH = "/v1/ws/markets"
SILENCE = 30.0  # seconds without any message before reconnecting
RETRY_MAX = 60.0
BOOK_FRESH = 5.0  # seconds: an older book isn't used


@dataclass(frozen=True)
class TradePrint:
    received: float  # when we got it (unix seconds)
    slug: str
    price: float
    qty: float
    time: str  # the exchange's trade time
    maker_side: str
    maker_intent: str
    taker_side: str
    taker_intent: str


def _value(obj) -> float | None:
    if isinstance(obj, dict):
        obj = obj.get("value")
    return None if obj in (None, "") else float(obj)


def parse_trade(trade: dict, received: float) -> TradePrint:
    maker, taker = trade.get("maker") or {}, trade.get("taker") or {}
    return TradePrint(received, trade["marketSlug"], _value(trade.get("price")) or 0.0,
                      _value(trade.get("quantity")) or 0.0, trade.get("tradeTime", ""),
                      maker.get("side", ""), maker.get("intent", ""), taker.get("side", ""),
                      taker.get("intent", ""))


def subscribe(request_id: str, kind: str, slug: str) -> str:
    return json.dumps({"subscribe": {"requestId": request_id,
                                     "subscriptionType": f"SUBSCRIPTION_TYPE_{kind}",
                                     "marketSlugs": [slug]}})


def unsubscribe(request_id: str) -> str:
    return json.dumps({"unsubscribe": {"requestId": request_id}})


class MarketStream:
    def __init__(self, keys: Keys, url: str = URL, clock=time.time):
        self.keys = keys
        self.url = url
        self.clock = clock
        self._lock = threading.Lock()
        self._wanted: set[str] = set()
        self._books: dict[str, tuple[Book, float]] = {}
        self._trades: list[TradePrint] = []
        self.connected = False
        self.problem: str | None = None
        self.last_message: float | None = None
        self.messages = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    # What the recorder uses

    def watch(self, slugs: Iterable[str]) -> None:
        """The markets to follow from now on (the open windows)."""
        with self._lock:
            self._wanted = set(slugs)
            self._books = {s: b for s, b in self._books.items() if s in self._wanted}

    def book(self, slug: str, max_age: float = BOOK_FRESH) -> Book | None:
        """The latest book for `slug`, if the stream is up and it's recent."""
        with self._lock:
            found = self._books.get(slug)
        if found is None or not self.connected or self.clock() - found[1] > max_age:
            return None
        return found[0]

    def drain_trades(self) -> list[TradePrint]:
        with self._lock:
            trades, self._trades = self._trades, []
        return trades

    def state(self) -> dict:
        age = None if self.last_message is None else round(self.clock() - self.last_message, 1)
        return {"connected": self.connected, "problem": self.problem, "age": age,
                "messages": self.messages, "markets": sorted(self._wanted)}

    # Running

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="market-stream", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        loop = self._loop
        if loop and not loop.is_closed():
            def cancel_all():
                for task in asyncio.all_tasks(loop):
                    task.cancel()
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(cancel_all)
        if self._thread:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(self._keep())
        except asyncio.CancelledError:
            pass
        finally:
            self._loop.close()

    async def _keep(self) -> None:
        wait = 1.0
        while True:
            began = time.monotonic()
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # network trouble, a refused handshake: note it, retry
                self.problem = repr(e)[:300]
            self.connected = False
            if time.monotonic() - began > 120:
                wait = 1.0
            await asyncio.sleep(wait)
            wait = min(RETRY_MAX, wait * 2)

    async def _session(self) -> None:
        headers = self.keys.headers("GET", PATH)
        async with websockets.connect(self.url, additional_headers=headers, open_timeout=10,
                                      ping_interval=20, ping_timeout=20,
                                      max_size=2**23) as ws:
            self.connected = True
            self.problem = None
            subscribed: set[str] = set()
            last_heard = time.monotonic()
            while True:
                with self._lock:
                    wanted = set(self._wanted)
                for slug in wanted - subscribed:
                    await ws.send(subscribe(f"md:{slug}", "MARKET_DATA", slug))
                    await ws.send(subscribe(f"tr:{slug}", "TRADE", slug))
                for slug in subscribed - wanted:
                    await ws.send(unsubscribe(f"md:{slug}"))
                    await ws.send(unsubscribe(f"tr:{slug}"))
                subscribed = wanted
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except TimeoutError:
                    if time.monotonic() - last_heard > SILENCE:
                        raise ConnectionError("the stream went quiet") from None
                    continue
                last_heard = time.monotonic()
                self._handle(json.loads(raw))

    def _handle(self, msg: dict) -> None:
        now = self.clock()
        self.last_message = now
        self.messages += 1
        if "error" in msg:
            self.problem = str(msg.get("error"))[:300]
        elif "marketData" in msg:
            try:
                book = parse_book(msg)
            except ApiError as e:
                self.problem = str(e)[:300]
                return
            with self._lock:
                if book.slug in self._wanted:
                    self._books[book.slug] = (book, now)
        elif "trade" in msg:
            with contextlib.suppress(KeyError, TypeError, ValueError):
                trade = parse_trade(msg["trade"], now)
                with self._lock:
                    self._trades.append(trade)
