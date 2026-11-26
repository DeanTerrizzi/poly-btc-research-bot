import json
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from polybtc.api import Book, IndexPrint, Level, WindowMarket
from polybtc.recorder import CATCH_UP, AlreadyRunning, Files, Recorder, lock, next_tick
from polybtc.spot import Quote
from polybtc.windows import HORIZONS, window_at

START = 1_794_978_000  # 2026-11-18 05:00:00 UTC: a 5m and a 15m window both start


class FakeClient:
    """Answers like Polymarket US: a BTC index that rises a dollar a second, and markets."""

    def __init__(self):
        self.calls = []
        self.books: dict[str, Book] = {}
        self.settled: set[str] = set()
        self.quotes: dict[str, tuple] = {}
        self.fail = False
        self.now = START

    def index(self, start, end=0):
        self.calls.append(("index", start, end))
        if self.fail:
            raise httpx.ConnectError("offline")
        last = end or self.now
        return [IndexPrint(t, 60_000.0 + (t - START), 60) for t in range(start, last + 1)]

    def market(self, slug):
        self.calls.append(("market", slug))
        if self.fail:
            raise httpx.ConnectError("offline")
        horizon = "15m" if "-15m-" in slug else "5m"
        started = datetime.strptime(slug[-16:], "%Y-%m-%d-%H%Mz").replace(tzinfo=UTC)
        start = int(started.timestamp())
        length = HORIZONS[horizon]
        settled = slug in self.settled
        return WindowMarket(
            slug=slug, horizon=horizon, start=start, end=start + length,
            # The feed a second before, as on Polymarket US
            price_to_beat=60_000.0 + (start - START) - 1,
            settlement_price=60_000.0 + (start + length - START) - 1 if settled else None,
            status="MARKET_STATUS_RESOLVED" if settled else "MARKET_STATUS_OPEN",
            fee_coefficient=0.095, tick=0.01, min_qty=0.01,
            best_bid=self.quotes.get(slug, (0.48, 0.52))[0],
            best_ask=self.quotes.get(slug, (0.48, 0.52))[1],
        )

    def book(self, slug):
        self.calls.append(("book", slug))
        if self.fail:
            raise httpx.ConnectError("offline")
        return self.books.get(slug) or Book(
            slug, (Level(0.48, 100),), (Level(0.52, 100),), "MARKET_STATE_OPEN", None
        )


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def by_length(make, folder, lengths=("5m", "15m")):
    """A paper account for each window length, as the recorder keeps them (split.py)."""
    from polybtc.split import open_split

    return open_split(folder, make, lengths)


@pytest.fixture
def setup(tmp_path):
    client = FakeClient()
    said = []
    recorder = Recorder(client, Files(tmp_path), say=said.append, status_every=1e9)
    return client, recorder, tmp_path / "2026-11-18", said


def index_seconds(root):
    """Every second saved in index.jsonl, across day folders, in file order."""
    return [r["t"] for path in sorted(root.glob("*/index.jsonl")) for r in rows(path)]


def test_records_index_books_and_markets(setup):
    client, recorder, day, said = setup
    client.now = START + 100
    recorder.step(START + 100)
    seconds = index_seconds(day.parent)
    # A day of history caught up at start, minus the newest seconds that can still change
    assert seconds[0] == START + 100 - CATCH_UP
    assert seconds[-1] == START + 98
    books = rows(day / "books.jsonl")
    assert {b["h"] for b in books} == {"5m", "15m"}
    assert books[0]["bids"] == [[0.48, 100]]


def test_index_catch_up_is_paged(setup):
    client, recorder, day, said = setup
    client.now = START
    recorder.step(START)
    pages = [c for c in client.calls if c[0] == "index"]
    assert len(pages) == 25
    assert all(end - start < 3600 for _, start, end in pages if end)  # every page fits
    # Every final second, once each, split into each UTC day's folder
    assert index_seconds(day.parent) == list(range(START - CATCH_UP, START - 1))
    assert rows(day / "index.jsonl")[0]["t"] == START - 5 * 3600  # midnight UTC


def test_a_restart_doesnt_save_the_same_seconds_again(setup, tmp_path):
    client, recorder, day, said = setup
    client.now = START + 50
    recorder.step(START + 50)
    recorder.files.close()
    again = Recorder(client, Files(tmp_path), say=said.append, status_every=1e9)
    client.now = START + 80
    again.step(START + 80)
    seconds = index_seconds(tmp_path)
    assert seconds == sorted(set(seconds))
    assert seconds[-1] == START + 78
    assert len(again.prints) > CATCH_UP - 100  # but it still holds the whole day in memory


def test_only_one_recorder_at_a_time(tmp_path):
    held = lock(tmp_path)
    with pytest.raises(AlreadyRunning):
        lock(tmp_path)
    held.close()
    lock(tmp_path).close()


def test_books_are_read_every_five_seconds_and_written_when_changed(setup):
    client, recorder, day, said = setup
    for t in range(START + 10, START + 16):
        client.now = t
        recorder.step(t)
    book_reads = [c for c in client.calls if c[0] == "book"]
    assert len(book_reads) == 4  # both markets at +10 and +15
    assert len(rows(day / "books.jsonl")) == 2  # unchanged at +15: not written again
    slug = window_at("5m", START).slug
    client.books[slug] = Book(slug, (Level(0.49, 50),), (Level(0.52, 100),),
                              "MARKET_STATE_OPEN", None)
    client.now = START + 20
    recorder.step(START + 20)
    assert len(rows(day / "books.jsonl")) == 3


def test_live_quotes_are_written_when_they_change(setup):
    client, recorder, day, said = setup
    slug = window_at("5m", START).slug
    seen = [(10, (0.48, 0.52)), (11, (0.48, 0.52)), (12, (0.50, 0.51)), (13, (None, 0.51))]
    for t, quote in seen:
        client.quotes[slug] = quote
        client.now = START + t
        recorder.step(START + t)
    quotes = [q for q in rows(day / "quotes.jsonl") if q["slug"] == slug]
    assert [(q["bid"], q["ask"]) for q in quotes] == [(0.48, 0.52), (0.50, 0.51), (None, 0.51)]


def test_settled_window_is_written_with_our_own_averages(setup):
    client, recorder, day, said = setup
    for t in range(START + 290, START + 312):
        client.now = t
        if t >= START + 305:
            client.settled.add(window_at("5m", START).slug)
        recorder.step(t)
    windows = rows(day / "windows.jsonl")
    assert len(windows) == 1
    w = windows[0]
    assert w["slug"] == "cpc-btc-updown-5m-2026-11-18-0500z"
    assert w["outcome"] == "up"
    # The official price at 05:00:00 is the feed's value at 04:59:59
    assert w["our_start"] == w["to_beat"] == 60_000 - 1
    assert w["our_end"] == w["settle"]


def test_a_failed_read_is_logged_and_the_rest_carries_on(setup):
    client, recorder, day, said = setup
    client.now = START + 5
    client.fail = True
    assert recorder.step(START + 5) == 3  # the index and both markets
    events = rows(day / "events.jsonl")
    assert {e["part"] for e in events} == {"index", "5m", "15m"}
    client.fail = False
    assert recorder.step(START + 6) == 0


def test_status_shows_fair_value_against_the_book(setup):
    client, recorder, day, said = setup
    client.now = START + 120
    recorder.step(START + 120)
    text = recorder.status(START + 120)
    assert "BTC 1-min avg 60,120.00" in text
    assert "fair Up" in text and "quote 0.48/0.52" in text


def test_new_window_rolls_over_and_reads_its_book_at_once(setup):
    client, recorder, day, said = setup
    client.now = START + 298
    recorder.step(START + 298)
    client.now = START + 300
    recorder.step(START + 300)
    assert recorder.markets["5m"].slug == "cpc-btc-updown-5m-2026-11-18-0505z"
    assert ("book", "cpc-btc-updown-5m-2026-11-18-0505z") in client.calls
    assert "cpc-btc-updown-5m-2026-11-18-0500z" in recorder.unsettled


def test_market_waiting_for_its_price_to_beat(setup):
    client, recorder, day, said = setup
    client.now = START + 1
    recorder.step(START + 1)
    m = recorder.markets["5m"]
    recorder.markets["5m"] = replace(m, price_to_beat=None)
    assert "waiting for the price to beat" in recorder.status(START + 1)


class FakeSpot:
    """Live exchange prices: BRTI plus a steady $2 offset, so the nowcast has one to find."""

    def __init__(self, client):
        self.client = client
        self.started = self.stopped = False
        self.problems = {"bitstamp": "ConnectError('offline')"}

    def quotes(self):
        btc = 60_000.0 + (self.client.now - START) - 2.0
        return {"coinbase": Quote(btc - 0.01, btc + 0.01, self.client.now - 0.2),
                "kraken": Quote(btc - 0.05, btc + 0.05, self.client.now - 0.4)}

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def test_live_prices_are_saved_and_used(tmp_path):
    client = FakeClient()
    spot = FakeSpot(client)
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        spot=spot)
    for t in range(START + 100, START + 200):
        client.now = t
        recorder.step(t)
    spot_rows = rows(tmp_path / "2026-11-18" / "spot.jsonl")
    assert len(spot_rows) == 100
    assert spot_rows[0]["est"] == pytest.approx(60_098.0)
    assert set(spot_rows[0]["q"]) == {"coinbase", "kraken"}
    # The fake feed at second t is 60,000 + t (a $1/s ramp) and our estimate is 2 lower. The
    # average of our estimates over the minute to t is therefore 29.5 + 2 below the feed
    assert recorder.nowcast.diffs
    assert all(diff == pytest.approx(31.5) for _, diff in recorder.nowcast.diffs)
    text = recorder.status(START + 199)
    assert "BTC live" in text and "(live)" in text and "2 exchanges" in text


def test_next_tick_lands_just_after_the_next_whole_second():
    assert next_tick(100.2) == pytest.approx(101.05)
    assert next_tick(100.01) == pytest.approx(100.05)
    assert next_tick(100.05) == pytest.approx(101.05)


def test_a_restart_reloads_the_last_hour_of_live_prices(tmp_path):
    client = FakeClient()
    first = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                     spot=FakeSpot(client))
    for t in range(START + 100, START + 400):
        client.now = t
        first.step(t)
    first.files.close()
    assert first.nowcast.ready
    again = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                     spot=FakeSpot(client))
    again._reseed(START + 401)
    client.now = START + 401
    again.step(START + 401)
    assert again.nowcast.ready and again.nowcast.bias == pytest.approx(31.5)


def test_a_missing_book_is_noted_once_not_an_error(setup):
    from polybtc.api import NotFound

    client, recorder, day, said = setup

    def missing(slug):
        raise NotFound("not found")

    client.book = missing
    for t in (START + 10, START + 90, START + 200):
        client.now = t
        assert recorder.step(t) == 0
    noted = [e for e in rows(day / "events.jsonl") if e["event"] == "book not found yet"]
    assert sorted(e["slug"] for e in noted) == sorted(
        [window_at("5m", START).slug, window_at("15m", START).slug])


def test_fair_values_snapshot_marks_and_paper_trades(tmp_path):
    """With live prices and a paper trader: fair values are saved every second, live.json
    describes the moment, a lopsided quote gets a paper trade, and the settled window keeps
    its checkpoint marks and settles the trade."""
    from polybtc.paper import Paper
    from polybtc.strategy import Rules

    client = FakeClient()
    paper = by_length(lambda f: Paper(f, Rules(threshold=0.05, contracts=10, min_left=10)),
                      tmp_path / "paper")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        spot=FakeSpot(client), paper=paper)
    slug = window_at("5m", START).slug
    # BTC rises a dollar a second, well above the price to beat, but Up is offered at 0.40
    client.quotes[slug] = (0.38, 0.40)
    for t in range(START + 30, START + 310):
        client.now = t
        if t >= START + 305:
            client.settled.add(slug)
        recorder.step(t)
    day = tmp_path / "2026-11-18"
    fair = rows(day / "fair.jsonl")
    assert fair[0]["5m"]["slug"] == slug and fair[0]["5m"]["feed"] is not None
    assert any(r["5m"]["live"] is not None for r in fair if "5m" in r)

    live = json.loads((tmp_path / "live.json").read_text())
    assert set(live) >= {"btc", "nowcast", "exchanges", "windows", "paper", "model"}
    assert live["exchanges"]["coinbase"]["used"] is True
    assert live["problems"] == {"bitstamp": "ConnectError('offline')"}
    assert live["windows"]["15m"]["to_beat"] is not None

    fills = [e for e in rows(day / "events.jsonl") if e["event"] == "paper fill"]
    assert fills and fills[0]["slug"] == slug and fills[0]["side"] == "up"
    window = [w for w in rows(day / "windows.jsonl") if w["slug"] == slug][0]
    assert set(window["marks"]) == {"240", "120", "60", "30"}
    assert window["marks"]["60"]["ask"] == 0.40
    assert paper.get("5m").closed and paper.get("5m").closed[0].won
    assert not paper.get("15m").closed  # the 15-minute account is its own
    assert set(live["paper"]) == {"5m", "15m"} and live["paper"]["5m"]["trades"] == 1


def test_a_bug_after_the_reads_is_logged_not_fatal(setup):
    client, recorder, day, said = setup

    def broken(now):
        raise ValueError("oops")

    recorder._mark = broken
    client.now = START + 50
    assert recorder.step(START + 50) == 0
    assert any(e.get("part") == "marks" for e in rows(day / "events.jsonl"))


class FakeKalshi:
    """Kalshi's identical market: same strike as the fake 15m window, Up offered at 0.40."""

    def __init__(self, client):
        self.client = client

    def open_market(self, end):
        from polybtc.kalshi import KalshiMarket

        start = end - 900
        return KalshiMarket(f"K-{end}", start, end, 60_000.0 + (start - START) - 1, None, "",
                            None, None)

    def book(self, ticker):
        from polybtc.kalshi import Book

        return Book(0.38, 500.0, 0.40, 700.0)


def test_kalshi_quotes_are_recorded_and_priced_against_polymarket(tmp_path):
    client = FakeClient()
    client.quotes[window_at("15m", START).slug] = (0.62, 0.64)  # Polymarket Up dearer
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        kalshi=FakeKalshi(client))
    for t in (START + 30, START + 31):
        client.now = t
        assert recorder.step(t) == 0
    rows_ = rows(tmp_path / "2026-11-18" / "kalshi.jsonl")
    assert len(rows_) == 1  # unchanged the second time
    assert rows_[0]["ask"] == 0.40 and rows_[0]["ask_size"] == 700.0
    live = json.loads((tmp_path / "live.json").read_text())
    pair = live["arbitrage"]
    # Kalshi Yes at 0.40 + Polymarket Down at 1 - 0.62 = 0.38: 0.78 before fees
    assert pair["legs"] == "Kalshi Yes + Polymarket Down" and pair["profit"] > 0.15


def test_the_kalshi_priced_account_buys_on_polymarket_only(tmp_path):
    from polybtc.paper import KALSHI_RULES, Paper

    client = FakeClient()
    # Polymarket's Up is 0.62/0.64, so Down costs 0.38; Kalshi's buyers pay 0.60 for Down
    client.quotes[window_at("15m", START).slug] = (0.62, 0.64)
    account = by_length(lambda f: Paper(f, KALSHI_RULES), tmp_path / "paper-kalshi", ("15m",))
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        kalshi=FakeKalshi(client), paper_kalshi=account)
    client.now = START + 30
    recorder.step(START + 30)
    position = account.open[window_at("15m", START).slug]
    assert position.side == "down" and position.price == pytest.approx(0.38)
    assert position.chance == pytest.approx(0.60)
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["paper_kalshi"]["15m"]["open"] == 1
    assert live["windows"]["15m"]["paper_kalshi"]["side"] == "down"


def test_orders_arrive_a_second_late(tmp_path):
    """The recorder's taker accounts send orders that reach the exchange at the next second:
    filled there if the price is no worse than the one seen, missed if it has gone."""
    from polybtc.paper import KALSHI_RULES, Paper

    client = FakeClient()
    slug = window_at("15m", START).slug
    client.quotes[slug] = (0.62, 0.64)  # Down costs 0.38; Kalshi's buyers pay 0.60 for it
    account = by_length(lambda f: Paper(f, KALSHI_RULES, delay=1.0), tmp_path / "paper-kalshi",
                        ("15m",))
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        kalshi=FakeKalshi(client), paper_kalshi=account)
    client.now = START + 30
    recorder.step(START + 30)
    assert slug not in account.open  # on its way
    client.quotes[slug] = (0.58, 0.60)  # a second later Down costs 0.42: gone
    client.now = START + 31
    recorder.step(START + 31)
    assert slug not in account.open
    client.now = START + 32  # the rule tried again at 0.42, and that price is still there
    recorder.step(START + 32)
    assert account.open[slug].price == pytest.approx(0.42)
    events = [e["event"] for e in rows(tmp_path / "2026-11-18" / "events.jsonl")]
    assert events.count("paper-kalshi miss") == 1 and events.count("paper-kalshi fill") == 1
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["paper_kalshi"]["15m"]["missed"] == 1


def test_a_stop_loss_order_also_arrives_a_second_late(tmp_path):
    from polybtc.paper import Paper
    from polybtc.strategy import LATE_RULES

    client = FakeClient()
    slug = window_at("5m", START).slug
    late = by_length(lambda f: Paper(f, LATE_RULES, delay=1.0), tmp_path / "paper-late")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        paper_late=late)
    client.quotes[slug] = (0.98, 0.99)
    for t in (START + 262, START + 263):  # sent, then filled at 0.99
        client.now = t
        recorder.step(t)
    assert late.open[slug].price == 0.99
    client.quotes[slug] = (0.75, 0.77)  # the bid falls through 80c: the sale goes out
    client.now = START + 270
    recorder.step(START + 270)
    assert slug in late.open
    client.quotes[slug] = (0.70, 0.72)  # and sells at the bid a second later
    client.now = START + 271
    recorder.step(START + 271)
    closed = late.get("5m").closed[0]
    # 10 at 0.70 in two orders of 5 ($0.09975 -> $0.10 each), bought for $9.90
    assert closed.outcome == "stopped" and closed.pnl == pytest.approx(7.00 - 0.20 - 9.90)


class FakeStream:
    """Polymarket's live stream: a deeper, fresher book for the 5m window, and one trade."""

    def __init__(self):
        from polybtc.stream import TradePrint

        self.watching = []
        self.trades = [TradePrint(START + 20.5, window_at("5m", START).slug, 0.51, 30.0,
                                  "2026-11-18T05:00:20Z", "ORDER_SIDE_SELL",
                                  "ORDER_INTENT_SELL_LONG", "ORDER_SIDE_BUY",
                                  "ORDER_INTENT_BUY_LONG")]

    def watch(self, slugs):
        self.watching = list(slugs)

    def book(self, slug):
        if slug != window_at("5m", START).slug:
            return None
        return Book(slug, (Level(0.50, 300.0),), (Level(0.51, 250.0),), "MARKET_STATE_OPEN",
                    "2026-11-18T05:00:20Z")

    def drain_trades(self):
        trades, self.trades = self.trades, []
        return trades

    def state(self):
        return {"connected": True, "problem": None, "age": 0.1, "messages": 9, "markets": []}


def test_the_live_stream_is_preferred_and_its_trades_saved(tmp_path):
    client = FakeClient()
    stream = FakeStream()
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        stream=stream)
    client.now = START + 21
    recorder.step(START + 21)
    day = tmp_path / "2026-11-18"
    assert set(stream.watching) == {window_at("5m", START).slug, window_at("15m", START).slug}
    quote = [q for q in rows(day / "quotes.jsonl") if q["h"] == "5m"][0]
    assert (quote["bid"], quote["ask"]) == (0.50, 0.51)  # the stream's, not the public 0.48/0.52
    assert recorder.markets["5m"].best_ask == 0.51
    trade, = rows(day / "trades.jsonl")
    assert trade["h"] == "5m" and trade["taker_intent"] == "ORDER_INTENT_BUY_LONG"
    books = [b for b in rows(day / "books.jsonl") if b["h"] == "5m"]
    assert books[0]["asks"] == [[0.51, 250.0]]
    # the 15m window has no stream book, so it falls back to the public one
    assert ("book", window_at("15m", START).slug) in client.calls
    assert ("book", window_at("5m", START).slug) not in client.calls
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["stream"]["connected"] is True


class MakerStream(FakeStream):
    """A live 15m book with a wide spread (0.30 / 0.50), and trades handed in by the test."""

    def __init__(self):
        super().__init__()
        self.trades = []

    def book(self, slug):
        if slug != window_at("15m", START).slug:
            return None
        return Book(slug, (Level(0.30, 100.0),), (Level(0.50, 100.0),), "MARKET_STATE_OPEN",
                    None)


def test_the_paper_market_maker_quotes_fills_on_real_trades_and_settles(tmp_path):
    from polybtc.making import MakerAccount
    from polybtc.stream import TradePrint

    client = FakeClient()
    stream = MakerStream()
    maker = by_length(MakerAccount, tmp_path / "paper-maker")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        kalshi=FakeKalshi(client), stream=stream, maker=maker,
                        clock=lambda: client.now + 0.4)
    slug = window_at("15m", START).slug
    client.now = START + 30
    recorder.step(START + 30)
    # Kalshi's midpoint is 0.39, so the maker rests a bid at 0.38 and an ask at 0.40
    working = maker.working(slug)
    assert (working["bid"], working["ask"]) == (0.38, 0.40) and working["bid_queue"] == 0
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["windows"]["15m"]["maker"]["bid"] == 0.38
    assert live["maker"]["15m"]["fills"] == 0
    # someone sells 4 Up at 0.30: our better bid would have bought them
    stream.trades = [TradePrint(START + 31.0, slug, 0.30, 4.0, "x", "ORDER_SIDE_BUY",
                                "ORDER_INTENT_UNDEFINED", "ORDER_SIDE_SELL",
                                "ORDER_INTENT_SELL_LONG")]
    client.now = START + 31
    recorder.step(START + 31)
    assert maker.get("15m").windows[slug].position == 4
    saved = rows(tmp_path / "paper-maker" / "15m" / "trades.jsonl")
    assert saved[0]["type"] == "fill" and saved[0]["price"] == 0.38 and saved[0]["fair"] == 0.39
    # the window ends and settles Up (the fake BTC rises all along)
    client.settled.add(slug)
    for t in range(START + 905, START + 912):
        client.now = t
        recorder.step(t)
    assert maker.get("15m").settled[slug]["pnl"] == pytest.approx(4 * (1 - 0.38))
    events = [e for e in rows(tmp_path / "2026-11-18" / "events.jsonl")
              if e["event"] == "paper-maker settle"]
    assert events and events[0]["fills"] == 1


class LateStream(FakeStream):
    """A live 5m book where Up is nearly sure: 100 contracts bid at 0.99, nothing offered."""

    def __init__(self):
        super().__init__()
        self.trades = []

    def book(self, slug):
        if slug != window_at("5m", START).slug:
            return None
        return Book(slug, (Level(0.99, 100.0),), (), "MARKET_STATE_OPEN", None)


def test_the_late_favourite_accounts(tmp_path):
    """In the 5m window's last 30 s: the taker buys Up when it's offered at 0.99 (the public
    quote), and the maker rests a 0.99 bid behind the 100 already there, filled once a seller
    gets through them. Up wins (the fake BTC rises all along)."""
    from polybtc.making import LATE_MAKER_RULES, MakerAccount
    from polybtc.paper import Paper
    from polybtc.strategy import LATE_RULES
    from polybtc.stream import TradePrint

    client = FakeClient()
    stream = LateStream()
    slug = window_at("5m", START).slug
    late = by_length(lambda f: Paper(f, LATE_RULES), tmp_path / "paper-late")
    maker = by_length(lambda f: MakerAccount(f, LATE_MAKER_RULES), tmp_path / "paper-maker-late")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        stream=stream, paper_late=late, maker_late=maker,
                        clock=lambda: client.now + 0.4)
    client.now = START + 260  # 40 s left: too early for either
    recorder.step(START + 260)
    assert slug not in late.open and maker.working(slug)["bid"] is None
    client.now = START + 275  # 25 s left
    recorder.step(START + 275)
    assert maker.working(slug)["bid"] == 0.99 and maker.working(slug)["bid_queue"] == 100
    # the stream's book has no ask, so the taker can't buy yet; then Up is offered at 0.99
    assert slug not in late.open
    stream.book = lambda s: None  # (the stream drops; the public quote shows 0.98 / 0.99)
    client.quotes[slug] = (0.98, 0.99)
    client.now = START + 276
    recorder.step(START + 276)
    position = late.open[slug]
    assert (position.side, position.price, position.contracts) == ("up", 0.99, 10)
    # a seller sells 104 at 0.99: through the 100 ahead, 4 reach the maker's bid... but the
    # stream is down, so the maker isn't quoting: it filled nothing
    stream.book = LateStream().book
    stream.trades = [TradePrint(START + 277.0, slug, 0.99, 104.0, "x", "ORDER_SIDE_BUY",
                                "ORDER_INTENT_UNDEFINED", "ORDER_SIDE_SELL",
                                "ORDER_INTENT_SELL_LONG")]
    client.now = START + 278
    recorder.step(START + 278)
    assert maker.get("5m").windows[slug].position == 0  # cancelled while the book was gone
    recorder.step(START + 279)  # back in line, at the back again
    stream.trades = [TradePrint(START + 280.0, slug, 0.99, 104.0, "y", "ORDER_SIDE_BUY",
                                "ORDER_INTENT_UNDEFINED", "ORDER_SIDE_SELL",
                                "ORDER_INTENT_SELL_LONG")]
    client.now = START + 281
    recorder.step(START + 281)
    assert maker.get("5m").windows[slug].position == 4
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["windows"]["5m"]["paper_late"]["price"] == 0.99
    assert live["windows"]["5m"]["maker_late"]["position"] == 4
    client.settled.add(slug)
    for t in range(START + 305, START + 312):
        client.now = t
        recorder.step(t)
    # two orders of 5 at 99c: no fee
    closed = late.get("5m").closed
    assert closed[0].won and closed[0].pnl == pytest.approx(10 * 0.01)
    assert maker.get("5m").settled[slug]["pnl"] == pytest.approx(4 * 0.01)


def test_the_late_favourite_is_stopped_out_when_its_bid_falls(tmp_path):
    from polybtc.paper import Paper
    from polybtc.strategy import LATE_RULES

    client = FakeClient()
    slug = window_at("5m", START).slug
    late = by_length(lambda f: Paper(f, LATE_RULES), tmp_path / "paper-late")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        paper_late=late)
    client.quotes[slug] = (0.98, 0.99)
    client.now = START + 262  # 38 s left: inside the 45 s
    recorder.step(START + 262)
    assert late.open[slug].price == 0.99 and late.open[slug].fee == 0
    client.quotes[slug] = (0.75, 0.77)  # the favourite's bid falls through 80c
    client.now = START + 270
    recorder.step(START + 270)
    assert slug not in late.open
    closed = late.get("5m").closed[0]
    assert closed.outcome == "stopped"
    # sold 10 at 0.75 in two orders of 5 ($0.089 -> $0.09 each), bought for $9.90
    assert closed.pnl == pytest.approx(7.50 - 0.18 - 9.90)
    assert Paper(tmp_path / "paper-late" / "5m", LATE_RULES).history()[0]["status"] == \
        "stopped"
    client.settled.add(slug)
    for t in range(START + 305, START + 310):
        client.now = t
        recorder.step(t)
    assert len(late.get("5m").closed) == 1  # not settled a second time


def test_the_snap_back_account_buys_against_a_big_move(tmp_path):
    """The fake feed rises $1 a second without a break, so the 15 minutes before the 15m
    window rose about 3.9 standard deviations: the account buys Down at its start, if cheap."""
    from polybtc.paper import Paper
    from polybtc.strategy import SNAP_RULES

    client = FakeClient()
    slug = window_at("15m", START).slug
    snap = by_length(lambda f: Paper(f, SNAP_RULES), tmp_path / "paper-snap", ("15m",))
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        paper_snap=snap)
    client.quotes[slug] = (0.55, 0.57)  # Down costs 1 - 0.55 = 0.45
    client.now = START + 10
    recorder.step(START + 10)
    position = snap.open[slug]
    assert (position.side, position.price, position.contracts) == ("down", 0.45, 10)
    assert recorder.snap_moves[slug] > 3
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["windows"]["15m"]["paper_snap"]["side"] == "down"
    assert live["paper_snap"]["15m"]["open"] == 1


def test_no_snap_back_after_the_first_minute(tmp_path):
    from polybtc.paper import Paper
    from polybtc.strategy import SNAP_RULES

    client = FakeClient()
    snap = by_length(lambda f: Paper(f, SNAP_RULES), tmp_path / "paper-snap", ("15m",))
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        paper_snap=snap)
    client.quotes[window_at("15m", START).slug] = (0.55, 0.57)
    client.now = START + 90
    recorder.step(START + 90)
    assert not snap.open


DAILY = "cpc-btc-updown-1d-2026-11-17-2200z"  # open at START: 22:00 UTC the day before
DAILY_END = START + 17 * 3600


class RewardClient(FakeClient):
    """FakeClient, plus the daily window's market and its reward program."""

    def incentives(self, params):
        self.calls.append(("incentives", params["query"]))
        return {"programs": [{"marketSlug": DAILY, "timePeriods": [{
            "rewardPool": 400, "status": "active", "discountFactor": 0.3, "targetSize": 10000,
            "period": "daily_event", "maxSpread": 0.03}]}]}

    def market(self, slug):
        if "-1d-" not in slug:
            return super().market(slug)
        self.calls.append(("market", slug))
        settled = slug in self.settled
        return WindowMarket(slug=slug, horizon="1d", start=DAILY_END - 86400, end=DAILY_END,
                            price_to_beat=60_000.0, settlement_price=61_000.0 if settled else None,
                            status="MARKET_STATUS_RESOLVED" if settled else "MARKET_STATUS_OPEN",
                            fee_coefficient=0.095, tick=0.01, min_qty=0.01)


class RewardStream(FakeStream):
    """The daily window's live book (the real one from 2026-11-19), trades from the test."""

    def __init__(self):
        super().__init__()
        self.trades = []

    def book(self, slug, max_age=5.0):
        if slug != DAILY:
            return None
        return Book(slug, (Level(0.57, 354.0), Level(0.56, 2605.0), Level(0.55, 13392.0)),
                    (Level(0.58, 289.0), Level(0.59, 654.0), Level(0.60, 10460.0)),
                    "MARKET_STATE_OPEN", None)


def test_the_reward_maker_quotes_the_daily_window_and_earns_its_share(tmp_path):
    from polybtc.rewards import RewardAccount
    from polybtc.stream import TradePrint

    client = RewardClient()
    stream = RewardStream()
    account = RewardAccount(tmp_path / "paper-rewards")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        stream=stream, rewards=account, clock=lambda: client.now + 0.4)
    for t in (START + 30, START + 31):
        client.now = t
        recorder.step(t)
    assert DAILY in stream.watching and ("incentives", "btc-updown-1d") in client.calls
    working = account.working(DAILY)
    assert (working["bid"], working["ask"]) == (0.57, 0.58) and working["bid_queue"] == 354
    day = tmp_path / "2026-11-18"
    saved = rows(day / "rewards.jsonl")
    assert saved[0]["bids"][0] == [0.57, 354.0] and saved[0]["ours"] == [0.0, 0.0]
    assert saved[1]["q"] is True and saved[1]["ours"][0] == pytest.approx(
        1000 / (1354 + 0.3 * 2605 + 0.09 * 13392), abs=1e-4)
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["rewards"]["slug"] == DAILY and live["rewards"]["program"]["pool"] == 400
    assert live["rewards"]["summary"]["seconds"] == 2
    # a seller sells 500 at 0.57: through the 354 ahead, 146 reach our bid
    stream.trades = [TradePrint(START + 32.0, DAILY, 0.57, 500.0, "x", "ORDER_SIDE_BUY",
                                "ORDER_INTENT_UNDEFINED", "ORDER_SIDE_SELL",
                                "ORDER_INTENT_SELL_LONG")]
    client.now = START + 32
    recorder.step(START + 32)
    assert account.windows[DAILY].position == pytest.approx(146)
    assert rows(day / "trades.jsonl")[-1]["h"] == "1d"
    # the day ends Up (61,000 against 60,000): the fill pays, the rewards (under $1) don't
    client.settled.add(DAILY)
    recorder._settle_daily(DAILY_END + 31)
    row = account.settled[DAILY]
    assert row["pnl"] == pytest.approx(146 * (1 - 0.57)) and row["rewards"] == 0
    assert row["seconds"] == 3


def test_a_stopped_reward_maker_only_settles_what_it_holds(tmp_path):
    from polybtc.rewards import RewardAccount
    from polybtc.stream import TradePrint

    client = RewardClient()
    stream = RewardStream()
    account = RewardAccount(tmp_path / "paper-rewards")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        stream=stream, rewards=account, clock=lambda: client.now + 0.4)
    for t in (START + 30, START + 31):
        client.now = t
        recorder.step(t)
    stream.trades = [TradePrint(START + 32.0, DAILY, 0.57, 500.0, "x", "ORDER_SIDE_BUY",
                                "ORDER_INTENT_UNDEFINED", "ORDER_SIDE_SELL",
                                "ORDER_INTENT_SELL_LONG")]
    client.now = START + 32
    recorder.step(START + 32)
    assert account.windows[DAILY].position == pytest.approx(146)
    # stopped: its orders come out, it earns nothing more and saves no more books
    recorder.rewards_quoting = False
    seconds = account.summary()["seconds"]
    books = len(rows(tmp_path / "2026-11-18" / "rewards.jsonl"))
    client.now = START + 40
    recorder.step(START + 40)
    stream.trades = [TradePrint(START + 45.0, DAILY, 0.57, 2000.0, "y", "ORDER_SIDE_BUY",
                                "ORDER_INTENT_UNDEFINED", "ORDER_SIDE_SELL",
                                "ORDER_INTENT_SELL_LONG")]
    client.now = START + 45
    recorder.step(START + 45)
    assert account.windows[DAILY].position == pytest.approx(146)  # no more fills
    assert account.summary()["seconds"] == seconds
    assert len(rows(tmp_path / "2026-11-18" / "rewards.jsonl")) == books
    assert DAILY in stream.watching  # still marking what it holds
    # the day it held still settles; then it's done with the daily window
    client.settled.add(DAILY)
    recorder._settle_daily(DAILY_END + 31)
    assert account.settled[DAILY]["pnl"] == pytest.approx(146 * (1 - 0.57))
    client.now = START + 50
    recorder.step(START + 50)
    assert DAILY not in stream.watching


def ai_recorder(tmp_path, nudge=3.0):
    """A recorder with the AI and its account, and a saved model that adds `nudge` to the
    market's log-odds of Up everywhere (one tree, a single leaf)."""
    from polybtc import ai
    from polybtc.paper import AI_RULES, Paper

    for length in ("5m", "15m"):  # one model for each window length
        ai.save_model(tmp_path, ai.Booster(ai.NAMES, [nudge]),
                      {"days": ["2026-11-01", "2026-11-17"], "moments": 1000},
                      {"windows": "2026-11-17", "tape": "2026-11-17"}, length)
    client = FakeClient()
    account = by_length(lambda f: Paper(f, AI_RULES), tmp_path / "paper-ai")
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        stream=FakeStream(), ai=ai.Live(ai.ai_dir(tmp_path)),
                        paper_ai=account)
    return client, recorder, account


def test_the_ai_account_buys_what_its_model_says(tmp_path):
    client, recorder, account = ai_recorder(tmp_path)
    for t in (START + 1, START + 30, START + 61):
        client.now = t
        recorder.step(t)
        if t < START + 61:
            assert not account.open  # not in a window's first minute
    five = account.open[window_at("5m", START).slug]
    assert (five.side, five.price, five.contracts) == ("up", 0.51, 10)  # the stream's ask
    assert five.chance > 0.9
    assert window_at("15m", START).slug in account.open
    live = json.loads((tmp_path / "live.json").read_text())
    assert live["windows"]["5m"]["ai"] > 0.9
    assert live["windows"]["5m"]["paper_ai"]["side"] == "up"
    assert live["ai"]["5m"]["trained"] and live["ai"]["15m"]["days"] == ["2026-11-01",
                                                                          "2026-11-17"]
    assert live["paper_ai"]["5m"]["open"] == 1 and live["paper_ai"]["15m"]["open"] == 1
    fair = rows(tmp_path / "2026-11-18" / "fair.jsonl")
    assert fair[0]["5m"]["ai"] is None and fair[-1]["5m"]["ai"] > 0.9


def test_the_ai_skips_a_window_it_didnt_watch_from_the_start(tmp_path):
    client, recorder, account = ai_recorder(tmp_path)
    client.now = START + 70
    recorder.step(START + 70)
    assert recorder.ai_chance == {"5m": None, "15m": None}
    assert not account.open


def test_the_ai_doesnt_buy_when_it_agrees_with_the_market(tmp_path):
    client, recorder, account = ai_recorder(tmp_path, nudge=0.0)
    for t in (START + 1, START + 61):
        client.now = t
        recorder.step(t)
    assert recorder.ai_chance["5m"] == pytest.approx(0.505)  # the stream's midpoint
    assert not account.open


def test_a_slow_step_is_logged_with_what_took_the_time(tmp_path):
    clock = {"t": 0.0}

    class SlowClient(FakeClient):
        def book(self, slug):
            clock["t"] += 4.0  # a read that takes 4 s
            return super().book(slug)

    client = SlowClient()
    recorder = Recorder(client, Files(tmp_path), say=lambda s: None, status_every=1e9,
                        timer=lambda: clock["t"])
    client.now = START + 30
    recorder.step(START + 30)
    slow = [e for e in rows(tmp_path / "2026-11-18" / "events.jsonl")
            if e["event"] == "slow step"]
    assert slow and slow[0]["seconds"] == 8.0  # both windows' books
    assert slow[0]["parts"] == {"5m": 4.0, "15m": 4.0}


def test_it_keeps_the_mac_awake_on_mains_power_while_it_runs():
    from polybtc.recorder import stay_awake

    started = []
    stay_awake(4321, which=lambda name: f"/usr/bin/{name}",
               start=lambda cmd, **kw: started.append(cmd))
    assert started == [["/usr/bin/caffeinate", "-s", "-w", "4321"]]  # AC only; ends with us
    assert stay_awake(4321, which=lambda name: None) is None  # not a Mac: nothing to do
