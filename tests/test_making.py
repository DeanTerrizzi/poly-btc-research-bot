import pytest

from polybtc.api import Book, Level
from polybtc.making import (
    MakerRules,
    MakerWindow,
    Quote,
    desired_quotes,
    maker_fair,
    queue_ahead,
)

END = 1_794_978_900


def book(bids=((0.49, 200.0),), asks=((0.50, 150.0),)):
    return Book("s", tuple(Level(p, q) for p, q in bids), tuple(Level(p, q) for p, q in asks),
                "MARKET_STATE_OPEN", None)


RULES = MakerRules(edge=0.01, size=10, max_position=50, skew=0.0005, stop_before_end=30,
                   latency=0.3)


def test_quotes_sit_an_edge_either_side_of_fair_value():
    quotes = desired_quotes(0.555, book(bids=((0.53, 100),), asks=((0.58, 100),)), 0, 300, RULES)
    assert [(q.side, q.price, q.size) for q in quotes] == [("bid", 0.54, 10), ("ask", 0.57, 10)]


def test_quotes_never_cross_the_book():
    # fair value 0.60 but the book is 0.49/0.50: the bid can't go above 0.49 (it would take)
    quotes = desired_quotes(0.60, book(), 0, 300, RULES)
    bid, ask = quotes
    assert bid.price == 0.49 and ask.price == 0.61


def test_holding_up_leans_both_quotes_lower_and_caps_buying():
    flat = desired_quotes(0.555, book(bids=((0.40, 1),), asks=((0.70, 1),)), 0, 300, RULES)
    long = desired_quotes(0.555, book(bids=((0.40, 1),), asks=((0.70, 1),)), 40, 300, RULES)
    assert long[0].price < flat[0].price and long[1].price < flat[1].price
    full = desired_quotes(0.555, book(bids=((0.40, 1),), asks=((0.70, 1),)), 50, 300, RULES)
    assert [q.side for q in full] == ["ask"]  # at the limit: only selling
    near = desired_quotes(0.555, book(bids=((0.40, 1),), asks=((0.70, 1),)), 46, 300, RULES)
    assert near[0].size == 4  # the bid only for what's left under the limit


def test_no_quotes_near_the_end_or_at_extreme_prices():
    assert desired_quotes(0.5, book(), 0, 20, RULES) == []
    assert desired_quotes(0.97, book(), 0, 300, RULES) == []
    assert desired_quotes(None, book(), 0, 300, RULES) == []


def test_queue_ahead_is_what_rests_at_that_price():
    b = book(bids=((0.49, 200), (0.48, 75)))
    assert queue_ahead(b, "bid", 0.48) == 75 and queue_ahead(b, "bid", 0.47) == 0


def test_a_fill_waits_for_the_queue_ahead():
    w = MakerWindow("s", END, RULES)
    w.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), book(), 0.505)
    bid = w.working("bid")
    assert bid.price == 0.49 and bid.queue == 200
    assert w.on_trade(100.1, 0.49, 50, "ORDER_SIDE_SELL") == []  # not there yet (latency)
    assert w.on_trade(101.0, 0.49, 150, "ORDER_SIDE_SELL") == []  # 200 ahead, 150 traded
    fills = w.on_trade(102.0, 0.49, 54, "ORDER_SIDE_SELL")  # 4 more than the queue
    assert [(f.side, f.price, f.qty) for f in fills] == [("buy", 0.49, 4)]
    assert w.position == 4 and w.cash == pytest.approx(-1.96)


def test_a_trade_through_our_price_fills_it_all():
    w = MakerWindow("s", END, RULES)
    w.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), book(), 0.505)
    # someone sold 5 at 0.47: with our bid in the way they'd have sold those 5 to us
    fills = w.on_trade(101.0, 0.47, 5, "ORDER_SIDE_SELL")
    assert fills[0].qty == 5 and w.position == 5
    assert w.on_trade(101.5, 0.52, 3, "ORDER_SIDE_SELL") == []  # above our bid: not ours


def test_buying_takers_fill_our_ask():
    w = MakerWindow("s", END, RULES)
    b = book(asks=((0.52, 0),))
    w.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), b, 0.505)
    ask = w.working("ask")
    assert ask.price == 0.52
    fills = w.on_trade(101.0, 0.52, 30, "ORDER_SIDE_BUY")
    assert fills[0].side == "sell" and fills[0].qty == 10 and w.position == -10


def test_a_moved_quote_can_still_fill_until_its_cancel_lands():
    w = MakerWindow("s", END, RULES)
    w.requote(100.0, desired_quotes(0.505, book(bids=((0.49, 0),)), 0, 300, RULES),
              book(bids=((0.49, 0),)), 0.505)
    # fair value drops: the bid moves to 0.47, but the 0.49 cancel takes 0.3 s to land
    w.requote(101.0, desired_quotes(0.485, book(bids=((0.49, 0),)), 0, 300, RULES),
              book(bids=((0.49, 0),)), 0.485)
    assert w.on_trade(101.2, 0.49, 3, "ORDER_SIDE_SELL")[0].price == 0.49  # picked off
    assert w.on_trade(101.4, 0.49, 3, "ORDER_SIDE_SELL") == []  # cancelled by then


def test_settlement():
    w = MakerWindow("s", END, RULES)
    w.position, w.cash = 10, -4.9  # bought 10 Up at 0.49
    assert w.settle("up") == pytest.approx(5.1) and w.settle("down") == pytest.approx(-4.9)


def test_fair_value_prefers_kalshi_for_the_same_15m_bet():
    k = {"strike": 100.0, "bid": 0.60, "ask": 0.62}
    assert maker_fair("15m", 0.55, k, 100.0) == pytest.approx(0.61)
    assert maker_fair("15m", 0.55, k, 101.0) == 0.55  # a different starting price
    assert maker_fair("5m", 0.55, k, 100.0) == 0.55
    assert maker_fair("15m", 0.55, {**k, "ask": None}, 100.0) == 0.55


def test_one_taker_order_sweeping_through_our_price_fills_us_once():
    w = MakerWindow("s", END, RULES)
    w.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), book(), 0.505)  # bid 0.49
    # one seller: 150 at 0.49 (the queue was 200, so 50 had left), then 3 at 0.48. With us at
    # the back of the 0.49 line, those last 3 would have been ours instead.
    fills = w.on_taker(101.0, "ORDER_SIDE_SELL", [(0.49, 150), (0.48, 3)])
    assert [(f.price, f.qty) for f in fills] == [(0.49, 3)]
    # a bigger seller: everything at 0.49 and 40 more below: our 10 are filled, once
    w2 = MakerWindow("s", END, RULES)
    w2.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), book(), 0.505)
    fills = w2.on_taker(101.0, "ORDER_SIDE_SELL", [(0.49, 200), (0.48, 30), (0.47, 10)])
    assert [(f.price, f.qty) for f in fills] == [(0.49, 10)] and w2.position == 10


def test_a_tiny_trade_better_than_the_book_fills_only_its_size():
    w = MakerWindow("s", END, RULES)
    b = book(bids=((0.47, 100),), asks=((0.53, 100),))
    w.requote(100.0, desired_quotes(0.50, b, 0, 300, RULES), b, 0.50)  # bid 0.49, alone
    fills = w.on_trade(101.0, 0.47, 2, "ORDER_SIDE_SELL")  # sold 2 at 0.47: we were first
    assert fills[0].qty == 2 and fills[0].price == 0.49 and fills[0].edge == pytest.approx(0.01)


def test_cancels_ahead_shorten_the_line_but_newcomers_dont_lengthen_it():
    w = MakerWindow("s", END, RULES)
    w.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), book(), 0.505)
    w.on_book(101.0, book(bids=((0.49, 30),)))
    assert w.working("bid").queue == 30
    w.on_book(102.0, book(bids=((0.49, 500),)))
    assert w.working("bid").queue == 30


def test_the_book_moving_through_our_order_fills_it():
    w = MakerWindow("s", END, RULES)
    w.requote(100.0, desired_quotes(0.505, book(), 0, 300, RULES), book(), 0.505)  # bid 0.49
    fills = w.on_book(101.0, book(bids=((0.47, 50),), asks=((0.48, 4), (0.49, 20))))
    assert [(f.how, f.price, f.qty) for f in fills] == [("crossed", 0.49, 10)]


def test_the_account_quotes_fills_settles_and_reloads(tmp_path):
    from polybtc.making import MakerAccount

    account = MakerAccount(tmp_path / "maker", RULES)
    slug = "cpc-btc-updown-5m-2026-11-18-1015z"
    b = book(bids=((0.49, 0),), asks=((0.52, 0),))
    account.quote(100.0, slug, "5m", 400, 0.505, b)
    assert account.working(slug)["bid"] == 0.49 and account.working(slug)["ask"] == 0.52
    fills = account.on_trades([
        {"t": 101.0, "slug": slug, "price": 0.49, "qty": 4, "time": "a",
         "taker_side": "ORDER_SIDE_SELL"},
        {"t": 101.0, "slug": slug, "price": 0.48, "qty": 9, "time": "a",
         "taker_side": "ORDER_SIDE_SELL"},
        {"t": 101.5, "slug": "another", "price": 0.5, "qty": 9, "time": "b",
         "taker_side": "ORDER_SIDE_SELL"}])
    assert [(f.side, f.qty) for f in fills] == [("buy", 10)]
    assert account.summary({slug: 0.5})["unrealized"] == pytest.approx(10 * 0.5 - 4.9)
    reloaded = MakerAccount(tmp_path / "maker", RULES)
    assert reloaded.windows[slug].position == 10 and reloaded.summary()["fills"] == 1
    assert reloaded.history()[0]["fills"] == 1
    row = account.settle(slug, "up", 500.0)
    assert row["pnl"] == pytest.approx(5.1)
    s = MakerAccount(tmp_path / "maker", RULES).summary()
    assert s["realized"] == pytest.approx(5.1) and s["windows"] == 1 and s["open"] == 0
    assert s["avg_edge"] == pytest.approx(0.015)


def test_no_live_book_means_no_resting_orders():
    from polybtc.making import MakerAccount

    account = MakerAccount(None, RULES)
    account.quote(100.0, "s", "5m", 400, 0.505, book())
    account.quote(101.0, "s", "5m", 400, 0.505, None)
    assert account.working("s")["bid"] is None and account.working("s")["ask"] is None


def test_taker_orders_group_prints_of_one_order():
    from polybtc.making import taker_orders

    rows = [{"t": 1, "slug": "a", "price": 0.5, "qty": 1, "time": "x", "taker_side": "S"},
            {"t": 1, "slug": "a", "price": 0.49, "qty": 2, "time": "x", "taker_side": "S"},
            {"t": 2, "slug": "a", "price": 0.5, "qty": 3, "time": "y", "taker_side": "S"}]
    assert [len(o[3]) for o in taker_orders(rows)] == [2, 1]


def test_joining_never_steps_in_front_of_the_best_price():
    from dataclasses import replace

    join = replace(RULES, improve=False)
    b = book(bids=((0.45, 100),), asks=((0.55, 100),))
    bid, ask = desired_quotes(0.50, b, 0, 300, join)
    assert (bid.price, ask.price) == (0.45, 0.55)  # joins both lines
    bid, ask = desired_quotes(0.44, b, 0, 300, join)
    assert (bid.price, ask.price) == (0.43, 0.55)  # behind the best bid when fair is lower


def test_fair_value_sources():
    k = {"strike": 100.0, "bid": 0.60, "ask": 0.62}
    b = book(bids=((0.58, 300.0),), asks=((0.60, 100.0),))
    # microprice leans toward the thinner side: 0.58*100/400 + 0.60*300/400 = 0.595
    assert maker_fair("15m", 0.55, k, 100.0, "market", b) == pytest.approx(0.595)
    assert maker_fair("15m", 0.55, k, 100.0, "model", b) == 0.55
    assert maker_fair("15m", 0.55, k, 100.0, "blend", b) == pytest.approx((0.61 + 0.595) / 2)
    assert maker_fair("5m", None, None, None, "blend", b) == pytest.approx(0.595)
    assert maker_fair("5m", 0.55, None, None, "market", None) is None


def test_keeping_a_place_in_line_while_close_enough():
    from dataclasses import replace

    keep = replace(RULES, keep_within=0.01)
    b = book(bids=((0.45, 100),), asks=((0.60, 100),))
    w = MakerWindow("s", END, keep)
    w.requote(100.0, desired_quotes(0.50, b, 0, 300, keep), b, 0.50)  # bid 0.49, ask 0.51
    first = w.working("bid")
    w.requote(101.0, desired_quotes(0.51, b, 0, 300, keep), b, 0.51)  # would be 0.50: 1c off
    assert w.working("bid") is first  # kept, with its place
    w.requote(102.0, desired_quotes(0.48, b, 0, 300, keep), b, 0.48)  # 0.49 is now above fair
    assert w.working("bid").price == 0.47


def test_the_late_favourite_bid():
    from polybtc.making import LATE_MAKER_RULES as LATE

    up_sure = book(bids=((0.99, 4000), (0.98, 900)), asks=())
    assert desired_quotes(None, up_sure, 0, 20, LATE) == [Quote("bid", 0.99, 10)]
    assert desired_quotes(None, up_sure, 0, 45, LATE) == []  # not yet: only the last 30 s
    assert desired_quotes(None, up_sure, 0, 1, LATE) == []  # too late to arrive
    assert desired_quotes(None, up_sure, 50, 20, LATE) == []  # holding the most it may
    # Up offered at 0.99: a bid there would take it, so the maker only waits
    offered = book(bids=((0.98, 900),), asks=((0.99, 30),))
    assert desired_quotes(None, offered, 0, 20, LATE) == []
    # Down nearly sure: bid for Down at 0.99 = ask for Up at 0.01
    down_sure = book(bids=(), asks=((0.01, 5000), (0.02, 300)))
    assert desired_quotes(None, down_sure, 0, 20, LATE) == [Quote("ask", 0.01, 10)]
    # a contested market: nothing
    assert desired_quotes(None, book(), 0, 20, LATE) == []


def test_the_late_bid_waits_behind_the_line_at_99c():
    from polybtc.making import LATE_MAKER_RULES as LATE

    up_sure = book(bids=((0.99, 4000),), asks=())
    w = MakerWindow("s", END, LATE)
    w.requote(END - 20.0, desired_quotes(None, up_sure, 0, 20, LATE), up_sure, None)
    assert w.working("bid").queue == 4000
    assert w.on_trade(END - 15.0, 0.99, 3000, "ORDER_SIDE_SELL") == []  # 1,000 still ahead
    fills = w.on_trade(END - 10.0, 0.99, 1004, "ORDER_SIDE_SELL")
    assert [(f.side, f.price, f.qty) for f in fills] == [("buy", 0.99, 4)]
    assert w.settle("up") == pytest.approx(4 * 0.01)
