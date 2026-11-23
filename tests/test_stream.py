import json
import threading
import time

from test_auth import new_keys
from websockets.sync.server import serve

from polybtc.stream import MarketStream, parse_trade

BOOK = {"requestId": "md:s1", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
        "marketData": {"marketSlug": "s1", "state": "MARKET_STATE_OPEN",
                       "bids": [{"px": {"value": "0.55", "currency": "USD"}, "qty": "120"}],
                       "offers": [{"px": {"value": "0.56", "currency": "USD"}, "qty": "80"}],
                       "transactTime": "2026-11-18T10:00:00Z"}}
TRADE = {"requestId": "tr:s1", "subscriptionType": "SUBSCRIPTION_TYPE_TRADE",
         "trade": {"marketSlug": "s1", "price": {"value": "0.56", "currency": "USD"},
                   "quantity": {"value": "25", "currency": "USD"},
                   "tradeTime": "2026-11-18T10:00:01Z",
                   "maker": {"side": "ORDER_SIDE_SELL", "intent": "ORDER_INTENT_SELL_LONG"},
                   "taker": {"side": "ORDER_SIDE_BUY", "intent": "ORDER_INTENT_BUY_LONG"}}}


class FakePolymarket:
    """A local markets socket: refuses a handshake without the signed headers, answers each
    subscription with a book or a trade."""

    def __init__(self, public_key):
        self.public_key = public_key
        self.received = []
        self.handshakes = []
        self.server = serve(self.handle, "localhost", 0, process_request=self.check)
        self.port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def check(self, connection, request):
        import base64

        h = request.headers
        self.handshakes.append(dict(h))
        try:
            message = f"{h['X-PM-Timestamp']}GET/v1/ws/markets".encode()
            self.public_key.verify(base64.b64decode(h["X-PM-Signature"]), message)
        except Exception:
            return connection.respond(401, "bad signature\n")
        return None

    def handle(self, ws):
        for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            sub = msg.get("subscribe")
            if sub and sub["subscriptionType"].endswith("MARKET_DATA"):
                ws.send(json.dumps(BOOK))
            elif sub and sub["subscriptionType"].endswith("TRADE"):
                ws.send(json.dumps(TRADE))

    def close(self):
        self.server.shutdown()


def wait_for(condition, seconds=8.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_stream_signs_its_handshake_and_keeps_books_and_trades():
    keys, public = new_keys()
    server = FakePolymarket(public)
    stream = MarketStream(keys, url=f"ws://localhost:{server.port}")
    stream.watch(["s1"])
    stream.start()
    try:
        assert wait_for(lambda: stream.book("s1") is not None)
        book = stream.book("s1")
        assert (book.best_bid, book.best_ask, book.asks[0].qty) == (0.55, 0.56, 80.0)
        assert wait_for(lambda: len(stream._trades) >= 1)
        trade, = stream.drain_trades()
        assert trade.taker_intent == "ORDER_INTENT_BUY_LONG" and trade.qty == 25.0
        assert stream.drain_trades() == []
        kinds = [m["subscribe"]["subscriptionType"] for m in server.received if "subscribe" in m]
        assert kinds == ["SUBSCRIPTION_TYPE_MARKET_DATA", "SUBSCRIPTION_TYPE_TRADE"]
        stream.watch(["s2"])  # the window rolled over
        assert wait_for(lambda: any("unsubscribe" in m for m in server.received))
        assert {m["unsubscribe"]["requestId"] for m in server.received if "unsubscribe" in m} \
            == {"md:s1", "tr:s1"}
        assert stream.book("s1") is None
    finally:
        stream.stop()
        server.close()


def test_a_refused_handshake_is_reported():
    keys, _ = new_keys()
    _, other_public = new_keys()
    server = FakePolymarket(other_public)  # won't accept these keys
    stream = MarketStream(keys, url=f"ws://localhost:{server.port}")
    stream.start()
    try:
        assert wait_for(lambda: stream.problem is not None)
        assert not stream.connected
    finally:
        stream.stop()
        server.close()


def test_parse_trade():
    t = parse_trade(TRADE["trade"], 1.0)
    assert (t.slug, t.price, t.maker_side) == ("s1", 0.56, "ORDER_SIDE_SELL")
