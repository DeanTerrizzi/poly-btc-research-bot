import pytest

from polybtc.api import WindowMarket
from polybtc.paper import Paper
from polybtc.strategy import Rules

END = 1_794_978_300


def market(slug="w1", bid=0.55, ask=0.57, ptb=64_000.0):
    return WindowMarket(slug, "5m", END - 300, END, ptb, None, "MARKET_STATUS_OPEN", 0.095,
                        0.01, 0.01, best_bid=bid, best_ask=ask)


@pytest.fixture
def paper(tmp_path):
    return Paper(tmp_path / "paper", Rules(threshold=0.05, contracts=10, min_left=10))


def test_buys_once_per_window_when_the_edge_is_big_enough(paper):
    assert paper.consider(END - 200, market(), p_up=0.60) is None  # edge too small
    bought = paper.consider(END - 150, market(), p_up=0.72)
    assert bought.side == "up" and bought.price == 0.57 and bought.contracts == 10
    assert bought.fee == 0.23  # 0.095 x 10 x 0.57 x 0.43 = 0.2328, to the cent
    assert paper.consider(END - 100, market(), p_up=0.95) is None  # already traded


def test_buys_down_at_one_minus_the_bid(paper):
    bought = paper.consider(END - 150, market(bid=0.55, ask=0.57), p_up=0.30)
    assert bought.side == "down" and bought.price == pytest.approx(0.45)


def test_no_trade_in_the_last_seconds_or_before_the_price_to_beat(paper):
    assert paper.consider(END - 5, market(), p_up=0.95) is None
    assert paper.consider(END - 150, market(ptb=None), p_up=0.95) is None


def test_settles_and_keeps_score(paper):
    paper.consider(END - 150, market("a"), p_up=0.80)  # Up at 0.57
    paper.consider(END - 150, market("b"), p_up=0.20)  # Down at 0.45
    won = paper.settle("a", "up", END + 5)
    lost = paper.settle("b", "up", END + 5)
    assert won.pnl == pytest.approx(10 - 5.70 - 0.23)
    assert lost.pnl == pytest.approx(-(4.50 + 0.24))  # fee 0.095 x 10 x 0.45 x 0.55 = 0.235
    s = paper.summary()
    assert s["trades"] == 2 and s["wins"] == 1 and s["open"] == 0
    assert s["equity"] == pytest.approx(1000 + won.pnl + lost.pnl)
    assert sorted(r["status"] for r in paper.history()) == ["lost", "won"]
    curve = paper.equity_curve()
    assert curve[0][1] == 1000 and curve[-1][1] == pytest.approx(s["equity"])


def test_open_positions_are_marked_at_the_midpoint(paper):
    paper.consider(END - 150, market("a"), p_up=0.80)  # 10 Up at 0.57 + 0.23 fee
    s = paper.summary({"a": 0.70})
    assert s["unrealized"] == pytest.approx(7.00 - 5.93)
    assert s["open"] == 1


def test_a_restart_remembers_trades(tmp_path):
    first = Paper(tmp_path, Rules(threshold=0.05, contracts=10))
    first.consider(END - 150, market("a"), p_up=0.80)
    first.consider(END - 150, market("b"), p_up=0.80)
    first.settle("a", "down", END + 5)
    again = Paper(tmp_path, Rules(threshold=0.05, contracts=10))
    assert set(again.open) == {"b"} and len(again.closed) == 1
    assert again.consider(END - 100, market("a"), p_up=0.99) is None  # still traded once
    settled = again.settle_from({"b": "up"}, END + 9)
    assert [c.position.slug for c in settled] == ["b"] and not again.open


def test_read_only_never_writes(tmp_path):
    viewer = Paper(tmp_path, read_only=True)
    viewer.consider(END - 150, market(), p_up=0.95)
    assert not (tmp_path / "trades.jsonl").exists()


# Orders that arrive a second late (the recorder's accounts since 2026-11-23)

RULES_10 = Rules(threshold=0.05, contracts=10, min_left=10)


def delayed(folder):
    return Paper(folder, RULES_10, delay=1.0)


def test_an_order_fills_a_second_later_at_that_price_or_better(tmp_path):
    import json

    paper = delayed(tmp_path)
    t = END - 150
    assert paper.consider(t, market(), p_up=0.72) is None  # sent: on its way
    assert "w1" in paper.pending and "w1" not in paper.traded
    assert paper.consider(t + 0.5, market(), p_up=0.95) is None  # one order at a time
    assert paper.arrive(t + 0.5, [market()]) == []  # not there yet
    (kind, position), = paper.arrive(t + 1, [market(bid=0.54, ask=0.56)])  # cheaper by then
    assert kind == "fill" and position.price == 0.56 and position.t == t + 1
    assert position.edge == pytest.approx(0.72 - 0.57 - 0.095 * 0.57 * 0.43 + 0.01, abs=1e-5)
    row = json.loads((tmp_path / "trades.jsonl").read_text().splitlines()[-1])
    assert row["sent"] == t and row["seen"] == 0.57
    assert paper.consider(t + 2, market(), p_up=0.95) is None  # once per window


def test_an_order_that_finds_the_price_gone_is_missed_and_may_try_again(tmp_path):
    paper = delayed(tmp_path)
    t = END - 150
    paper.consider(t, market(), p_up=0.72)  # Up at 0.57
    (kind, row), = paper.arrive(t + 1, [market(bid=0.60, ask=0.62)])
    assert kind == "miss" and (row["seen"], row["price"]) == (0.57, 0.62)
    assert paper.summary()["missed"] == 1 and not paper.open
    paper.consider(t + 1, market(bid=0.60, ask=0.62), p_up=0.80)  # still worth it at 0.62
    (kind, position), = paper.arrive(t + 2, [market(bid=0.60, ask=0.62)])
    assert kind == "fill" and position.price == 0.62
    again = delayed(tmp_path)  # a restart remembers both
    assert again.summary()["missed"] == 1 and "w1" in again.traded


def test_an_order_whose_window_has_gone_or_checked_too_late_is_missed(tmp_path):
    paper = delayed(tmp_path)
    paper.consider(END - 150, market("a"), p_up=0.95)
    (kind, row), = paper.arrive(END - 149, [])  # its window isn't open any more
    assert kind == "miss" and row["price"] is None
    paper.consider(END - 150, market("b"), p_up=0.95)
    (kind, _), = paper.arrive(END - 140, [market("b")])  # nine seconds late (a slow step)
    assert kind == "miss" and not paper.open


def test_a_stop_loss_sells_a_second_later_at_the_bid_then(tmp_path):
    from polybtc.fees import charged_fee

    paper = delayed(tmp_path)
    t = END - 150
    paper.consider(t, market(), p_up=0.72)
    paper.arrive(t + 1, [market()])  # holds 10 Up at 0.57
    assert paper.stop_out(t + 5, "w1", 0.50, 0.095) is None  # the sale is on its way
    assert "w1" in paper.open and paper.arrive(t + 5.5, [market(bid=0.40, ask=0.42)]) == []
    (kind, closed), = paper.arrive(t + 6, [market(bid=0.45, ask=0.47)])  # at the bid then
    assert kind == "stop" and closed.outcome == "stopped"
    assert closed.payout == pytest.approx(4.50 - charged_fee(0.45, 10))
    assert paper.settle("w1", "up", END + 5) is None  # sold already


def test_fills_made_at_the_price_seen_are_kept_apart_once(tmp_path):
    from polybtc.paper import INSTANT, archive_instant

    folder = tmp_path / "paper"
    Paper(folder / "5m", RULES_10).consider(END - 150, market(), p_up=0.72)  # filled at once
    late = delayed(folder / "15m")
    late.consider(END - 150, market(), p_up=0.72)
    late.arrive(END - 149, [market()])  # filled a second late
    assert archive_instant(folder) == [folder / "5m" / INSTANT]
    assert not (folder / "5m" / "trades.jsonl").exists()
    assert (folder / "15m" / "trades.jsonl").exists()  # already second-late: left alone
    kept = Paper(folder / "5m", RULES_10, read_only=True, file=INSTANT)
    assert set(kept.open) == {"w1"}  # still readable, open position and all
    fresh = delayed(folder / "5m")  # starts again, with second-late orders
    assert not fresh.traded
    fresh.consider(END - 150, market(), p_up=0.72)
    fresh.arrive(END - 149, [market()])
    assert archive_instant(folder) == []  # once only
