import pytest

from polybtc.strategy import Rules, decide


def test_buys_the_side_with_the_bigger_edge_after_the_fee():
    d = decide(0.70, up_price=0.60, down_price=0.42, theta=0.095, rules=Rules(threshold=0.02))
    assert d.side == "up" and d.price == 0.60
    assert d.edge == pytest.approx(0.70 - 0.60 - 0.095 * 0.60 * 0.40)
    d = decide(0.30, up_price=0.45, down_price=0.57, theta=0.095, rules=Rules(threshold=0.02))
    assert d.side == "down" and d.chance == pytest.approx(0.70)


def test_nothing_below_the_threshold_or_without_a_price():
    assert decide(0.52, 0.50, 0.52, 0.095, Rules(threshold=0.05)) is None
    assert decide(0.90, None, None, 0.095, Rules()) is None
    assert decide(0.999, 1.0, 0.0, 0.095, Rules(threshold=0.0)) is None  # 0 and 1 can't fill


def test_no_new_trade_near_the_end():
    rules = Rules(threshold=0.02, min_left=15)
    assert decide(0.9, 0.6, 0.42, 0.095, rules, seconds_left=10) is None
    assert decide(0.9, 0.6, 0.42, 0.095, rules, seconds_left=20).side == "up"


def test_the_late_favourite_rule():
    from polybtc.strategy import LATE_RULES, decide_late

    d = decide_late(0.98, 0.99, 0.095, LATE_RULES, 40)  # 45 s or less left
    assert (d.side, d.price) == ("up", 0.99)
    assert d.fee == 0 and d.edge == pytest.approx(LATE_RULES.chance - 0.99)  # orders of 5
    assert decide_late(0.98, 0.99, 0.095, LATE_RULES, 50) is None  # too early
    assert decide_late(0.98, 0.99, 0.095, LATE_RULES, 1) is None  # too late to arrive
    assert decide_late(0.97, 0.98, 0.095, LATE_RULES, 20) is None  # 98c: not this rule's price
    d = decide_late(0.01, 0.02, 0.095, LATE_RULES, 20)  # Down offered at 1 - 0.01
    assert (d.side, d.price) == ("down", 0.99)
    assert decide_late(0.01, 0.99, 0.095, LATE_RULES, 20) is None  # an empty book says nothing
    assert decide_late(None, 0.99, 0.095, LATE_RULES, 20) is None


def test_the_late_favourite_stop():
    from polybtc.strategy import LATE_RULES, late_exit

    assert late_exit("up", 0.79, 0.81, LATE_RULES) == 0.79
    assert late_exit("up", 0.85, 0.86, LATE_RULES) is None
    assert late_exit("down", 0.20, 0.25, LATE_RULES) == pytest.approx(0.75)  # Down's bid
    assert late_exit("up", None, 0.5, LATE_RULES) is None  # no bid: nothing to sell into


def test_fees_on_split_orders():
    from polybtc.fees import split_fee

    assert split_fee(0.99, 10, 0.095, 5) == 0.0 and split_fee(0.99, 10, 0.095) == 0.01
    assert split_fee(0.5, 10, 0.095, 5) == pytest.approx(0.24)  # 2 x $0.11875 -> 2 x $0.12
    assert split_fee(0.5, 7, 0.095, 5) == pytest.approx(0.12 + 0.05)  # 5 + 2


def snap_prints(start, drop=True):
    """A day of the feed moving $2 a minute, up and down in turn, then 15 minutes straight
    down (or up) into `start`: a 15-minute move of 30 against a typical one of about 7.7."""
    prints, price = {}, 60_000.0
    for t in range(start - 86400 - 600, start):
        minute = (t - (start - 86400 - 600)) // 60
        last15 = t >= start - 900
        step = (-2 if drop else 2) if last15 else (2 if minute % 2 else -2)
        if t % 60 == 0:
            price += step
        prints[t] = price
    return prints


def test_the_snap_back_rule():
    from polybtc.strategy import SNAP_RULES, decide_snap, snap_move

    start = 1_794_960_000
    move = snap_move(snap_prints(start), start)
    assert move == pytest.approx(-30 / (2 / 60 ** 0.5 * 30), rel=0.02)  # about -3.9 sd
    d = decide_snap(move, 0.47, 0.48, 0.095, SNAP_RULES, 10)
    assert (d.side, d.price) == ("up", 0.48) and d.chance == 0.55  # after a drop: Up
    assert decide_snap(move, 0.52, 0.53, 0.095, SNAP_RULES, 10) is None  # too dear
    assert decide_snap(move, 0.47, 0.48, 0.095, SNAP_RULES, 70) is None  # too late
    assert decide_snap(-1.5, 0.47, 0.48, 0.095, SNAP_RULES, 10) is None  # too small a move
    up = snap_move(snap_prints(start, drop=False), start)
    d = decide_snap(up, 0.55, 0.56, 0.095, SNAP_RULES, 10)  # after a rise: Down at 1 - 0.55
    assert (d.side, d.price) == ("down", 0.45)
    assert snap_move({}, start) is None
