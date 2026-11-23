import json
import threading
import time

import httpx
import pytest
from websockets.sync.server import serve

from polybtc.spot import (
    Quote,
    Socket,
    Spot,
    estimate,
    in_estimate,
    parse_bitstamp,
    parse_coinbase,
    parse_cryptocom,
    parse_kraken,
    usable,
)

# Trimmed from real messages, 2026-11-18
COINBASE = {"type": "ticker", "product_id": "BTC-USD", "price": "64635.71",
            "best_bid": "64635.71", "best_ask": "64635.72", "time": "2026-11-18T06:22:56.809403Z"}
KRAKEN = {"channel": "ticker", "type": "update",
          "data": [{"symbol": "BTC/USD", "bid": 64632.8, "ask": 64632.9, "last": 64632.8}]}
CRYPTOCOM = {"id": -1, "method": "subscribe", "code": 0,
             "result": {"instrument_name": "BTC_USD", "channel": "ticker",
                        "data": [{"b": "64653.74", "k": "64653.75", "a": "64649.66"}]}}
BITSTAMP = {"timestamp": "1794983014", "last": "64644.23", "bid": "64644.23", "ask": "64644.24"}


def test_parsers_read_best_bid_and_ask():
    assert parse_coinbase(COINBASE) == (64635.71, 64635.72)
    assert parse_kraken(KRAKEN) == (64632.8, 64632.9)
    assert parse_cryptocom(CRYPTOCOM) == (64653.74, 64653.75)
    assert parse_bitstamp(BITSTAMP) == (64644.23, 64644.24)


def test_parsers_skip_other_messages():
    assert parse_coinbase({"type": "subscriptions"}) is None
    assert parse_kraken({"channel": "status", "data": [{"system": "online"}]}) is None
    assert parse_cryptocom({"id": 1, "method": "public/heartbeat"}) is None


def test_estimate_is_the_median_of_fresh_tight_quotes():
    now = 1000.0
    quotes = {
        "coinbase": Quote(64_635.71, 64_635.72, now - 0.2),
        "kraken": Quote(64_632.8, 64_632.9, now - 0.5),
        "cryptocom": Quote(64_653.74, 64_653.75, now - 1.0),  # high, but the median shrugs
        "bitstamp": Quote(64_644.23, 64_644.24, now - 0.9),
        "stale": Quote(60_000.0, 60_000.1, now - 60),
        "wide": Quote(64_242.83, 65_249.98, now),  # like Gemini's book that night
    }
    assert set(usable(quotes, now)) == {"coinbase", "kraken", "cryptocom", "bitstamp"}
    # three streamed quotes: the polled one (a second or two late) is left out
    assert set(in_estimate(quotes, now)) == {"coinbase", "kraken", "cryptocom"}
    assert estimate(quotes, now) == pytest.approx(64_635.715)
    # with only one streamed quote fresh, the polled one is needed after all
    fewer = {k: quotes[k] for k in ("coinbase", "bitstamp")}
    assert estimate(fewer, now) == pytest.approx((64_635.715 + 64_644.235) / 2)
    assert estimate({}, now) is None


class FakeExchange:
    """A local WebSocket server: answers a subscription with ticker messages, and drops the
    first connection after one message to test reconnecting."""

    def __init__(self, messages, heartbeat=False):
        self.messages = messages
        self.heartbeat = heartbeat
        self.connections = 0
        self.subscriptions = []
        self.heartbeat_replies = []
        self.server = serve(self.handle, "localhost", 0)
        self.port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handle(self, ws):
        self.connections += 1
        first = self.connections == 1
        self.subscriptions.append(json.loads(ws.recv()))
        if self.heartbeat:
            ws.send(json.dumps({"id": 77, "method": "public/heartbeat", "code": 0}))
            self.heartbeat_replies.append(json.loads(ws.recv()))
        for message in self.messages:
            ws.send(json.dumps(message))
            if first:
                return  # drop the connection
        time.sleep(5)

    def close(self):
        self.server.shutdown()


def wait_for(condition, seconds=8.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_spot_listens_and_reconnects():
    exchange = FakeExchange([COINBASE, {**COINBASE, "best_bid": "64700.00",
                                        "best_ask": "64700.01"}])
    sockets = {"coinbase": Socket(f"ws://localhost:{exchange.port}", {"subscribe": 1},
                                  parse_coinbase)}
    spot = Spot(sockets=sockets, polls={})
    spot.start()
    try:
        assert wait_for(lambda: "coinbase" in spot.quotes())
        assert wait_for(lambda: exchange.connections >= 2)  # it came back after the drop
        assert wait_for(lambda: spot.quotes()["coinbase"].bid == 64_700.00)
        assert exchange.subscriptions[0] == {"subscribe": 1}
    finally:
        spot.stop()
        exchange.close()


def test_spot_answers_cryptocom_heartbeats():
    exchange = FakeExchange([CRYPTOCOM], heartbeat=True)
    sockets = {"cryptocom": Socket(f"ws://localhost:{exchange.port}", {"subscribe": 1},
                                   parse_cryptocom)}
    spot = Spot(sockets=sockets, polls={})
    spot.start()
    try:
        assert wait_for(lambda: "cryptocom" in spot.quotes())
        assert exchange.heartbeat_replies[0] == {"id": 77, "method": "public/respond-heartbeat"}
    finally:
        spot.stop()
        exchange.close()


def test_spot_polls_rest_tickers():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=BITSTAMP))
    spot = Spot(sockets={}, polls={"bitstamp": ("https://example.test/ticker", parse_bitstamp)},
                poll_every=0.05, transport=transport)
    spot.start()
    try:
        assert wait_for(lambda: "bitstamp" in spot.quotes())
        assert spot.quotes()["bitstamp"].mid == pytest.approx(64_644.235)
    finally:
        spot.stop()
