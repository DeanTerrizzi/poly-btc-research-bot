"""BTC's live price, from exchanges that BRTI is built from.

Polymarket's feed is BRTI's 60-second average, so it trails BTC by about 30 seconds, and the
market doesn't. So the bot also reads the live best bid and ask on four of BRTI's constituent
exchanges. All are free and need no account:

  coinbase   Coinbase Exchange WebSocket ticker, about 10 updates a second
  kraken     Kraken WebSocket v2 ticker, sent whenever its best bid or ask changes
  cryptocom  Crypto.com WebSocket ticker (it requires answering its heartbeats)
  bitstamp   Bitstamp REST ticker, read once a second: its WebSocket order book sends
             about 44 KB a second, ~4 GB a day

Gemini, also a constituent, is left out: on 2026-11-18 its BTC/USD book had a $1,000 spread.

`Spot` runs them all in one background thread and reconnects each by itself, which matters
after the Mac sleeps. `estimate` is the median midpoint of the fresh quotes with a sane spread.
Exchanges differ by a few dollars (Crypto.com ran about $18 high), so the median ignores one
that's off, and the recorder measures and removes the estimate's remaining offset from BRTI
(see `Nowcast`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import statistics
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import httpx
import websockets

USER_AGENT = "polybtc/0.1"
MAX_AGE = 10.0  # seconds: an exchange's quote older than this is left out
MAX_SPREAD = 0.0005  # and so is one whose spread is wider than this share of its price
SILENCE = 30.0  # seconds with no WebSocket message before reconnecting
RETRY_MAX = 30.0  # longest wait between reconnection attempts
STREAMED_ENOUGH = 2  # streamed quotes needed to leave the polled ones out of the estimate


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float
    at: float  # when we received it (unix seconds)

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2


# Each parser takes one decoded message and returns (bid, ask), or None if it carries none.


def parse_coinbase(msg: dict) -> tuple[float, float] | None:
    if msg.get("type") == "ticker" and msg.get("best_bid") and msg.get("best_ask"):
        return float(msg["best_bid"]), float(msg["best_ask"])
    return None


def parse_kraken(msg: dict) -> tuple[float, float] | None:
    if msg.get("channel") == "ticker" and msg.get("data"):
        row = msg["data"][0]
        if row.get("bid") and row.get("ask"):
            return float(row["bid"]), float(row["ask"])
    return None


def parse_cryptocom(msg: dict) -> tuple[float, float] | None:
    result = msg.get("result") or {}
    if result.get("channel") == "ticker" and result.get("data"):
        row = result["data"][0]
        if row.get("b") and row.get("k"):
            return float(row["b"]), float(row["k"])
    return None


def parse_bitstamp(data: dict) -> tuple[float, float] | None:
    if data.get("bid") and data.get("ask"):
        return float(data["bid"]), float(data["ask"])
    return None


@dataclass(frozen=True)
class Socket:
    url: str
    subscribe: dict
    parse: Callable[[dict], tuple[float, float] | None]


SOCKETS = {
    "coinbase": Socket(
        "wss://ws-feed.exchange.coinbase.com",
        {"type": "subscribe", "product_ids": ["BTC-USD"], "channels": ["ticker"]},
        parse_coinbase,
    ),
    "kraken": Socket(
        "wss://ws.kraken.com/v2",
        {"method": "subscribe",
         "params": {"channel": "ticker", "symbol": ["BTC/USD"], "event_trigger": "bbo"}},
        parse_kraken,
    ),
    "cryptocom": Socket(
        "wss://stream.crypto.com/exchange/v1/market",
        {"id": 1, "method": "subscribe", "params": {"channels": ["ticker.BTC_USD"]}},
        parse_cryptocom,
    ),
}
POLLS = {"bitstamp": ("https://www.bitstamp.net/api/v2/ticker/btcusd/", parse_bitstamp)}
SOURCES = tuple(SOCKETS) + tuple(POLLS)


def usable(quotes: Mapping[str, Quote], now: float) -> dict[str, Quote]:
    """The quotes fresh enough and tight enough to trust."""
    return {
        name: q for name, q in quotes.items()
        if now - q.at <= MAX_AGE and 0 <= q.ask - q.bid <= MAX_SPREAD * q.mid
    }


def in_estimate(quotes: Mapping[str, Quote], now: float) -> dict[str, Quote]:
    """The quotes the estimate uses: the streamed ones when at least STREAMED_ENOUGH are usable,
    since a quote polled once a second runs late. Measured 2026-11-18: Bitstamp's polled price
    moved 1-2 s after Coinbase's, Kraken's, Crypto.com's and Polymarket's own quotes, and as one
    of four in the median it held the live estimate back exactly when BTC moved. Otherwise
    every usable quote."""
    good = usable(quotes, now)
    streamed = {name: q for name, q in good.items() if name in SOCKETS}
    return streamed if len(streamed) >= STREAMED_ENOUGH else good


def estimate(quotes: Mapping[str, Quote], now: float) -> float | None:
    """BTC's live price: the median midpoint of the quotes `in_estimate`, or None if none."""
    mids = [q.mid for q in in_estimate(quotes, now).values()]
    return statistics.median(mids) if mids else None


class Spot:
    """Keeps the latest quote from each exchange, updated from a background thread."""

    def __init__(
        self,
        sockets: Mapping[str, Socket] = SOCKETS,
        polls: Mapping[str, tuple[str, Callable]] = POLLS,
        clock: Callable[[], float] = time.time,
        poll_every: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,  # tests replace the network
    ):
        self.transport = transport
        self.sockets = dict(sockets)
        self.polls = dict(polls)
        self.clock = clock
        self.poll_every = poll_every
        self._quotes: dict[str, Quote] = {}
        self.problems: dict[str, str] = {}  # source -> its latest connection problem
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def quotes(self) -> dict[str, Quote]:
        with self._lock:
            return dict(self._quotes)

    def _set(self, name: str, bid_ask: tuple[float, float] | None) -> None:
        if bid_ask:
            with self._lock:
                self._quotes[name] = Quote(bid_ask[0], bid_ask[1], self.clock())

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="spot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        loop = self._loop
        if loop and not loop.is_closed():
            def cancel_all():
                for task in asyncio.all_tasks(loop):
                    task.cancel()
            with contextlib.suppress(RuntimeError):  # the loop closed meanwhile
                loop.call_soon_threadsafe(cancel_all)
        if self._thread:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(self._main())
        except asyncio.CancelledError:
            pass
        finally:
            self._loop.close()

    async def _main(self) -> None:
        jobs = [self._keep(name, lambda n=name: self._listen(n)) for name in self.sockets]
        jobs += [self._keep(name, lambda n=name: self._poll(n)) for name in self.polls]
        await asyncio.gather(*jobs)

    async def _keep(self, name: str, connect: Callable[[], Awaitable[None]]) -> None:
        """Run one source forever, waiting longer after each failure (up to 30 s)."""
        wait = 1.0
        while True:
            began = time.monotonic()
            try:
                await connect()
                self.problems[name] = "disconnected"
            except asyncio.CancelledError:
                raise
            except Exception as e:  # any network trouble: note it, wait, reconnect
                self.problems[name] = repr(e)[:200]
            if time.monotonic() - began > 60:
                wait = 1.0  # it had been working
            await asyncio.sleep(wait)
            wait = min(RETRY_MAX, wait * 2)

    async def _listen(self, name: str) -> None:
        socket = self.sockets[name]
        async with websockets.connect(
            socket.url, open_timeout=10, ping_interval=20, ping_timeout=20,
            max_size=2**22, user_agent_header=USER_AGENT,
        ) as ws:
            if name == "cryptocom":
                await asyncio.sleep(1)  # Crypto.com asks clients to wait a second first
            await ws.send(json.dumps(socket.subscribe))
            while True:
                # A connection that goes quiet (say, across a sleep) gets replaced
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=SILENCE))
                if msg.get("method") == "public/heartbeat":
                    await ws.send(json.dumps({"id": msg["id"],
                                              "method": "public/respond-heartbeat"}))
                    continue
                self._set(name, socket.parse(msg))
                self.problems.pop(name, None)

    async def _poll(self, name: str) -> None:
        url, parse = self.polls[name]
        async with httpx.AsyncClient(timeout=5, headers={"User-Agent": USER_AGENT},
                                     transport=self.transport) as http:
            while True:
                response = await http.get(url)
                response.raise_for_status()
                self._set(name, parse(response.json()))
                self.problems.pop(name, None)
                await asyncio.sleep(self.poll_every)
