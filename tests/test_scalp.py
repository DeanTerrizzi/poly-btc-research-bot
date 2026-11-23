from collections import defaultdict
from datetime import date

import pytest

from polybtc import scalp

T0 = 1_794_960_000
DAY = date(2026, 11, 18)


def moment(t, bid, ask, end=T0 + 900, model=None, btc_z=None, kalshi=None, key="15m-x"):
    return scalp.Moment(key, DAY, "15m", t, end, bid, ask, model, btc_z, kalshi, 0.095)


def test_the_fee_is_rounded_per_order():
    assert scalp.fee(0.5, 0.095, 10) == pytest.approx(0.024)  # $0.2375 -> $0.24 on 10
    assert scalp.fee(0.5, 0.095, 1) == pytest.approx(0.02)  # 2.375c -> 2c
    assert scalp.fee(0.96, 0.095, 1) == 0.0  # 0.36c -> nothing
    assert scalp.fee(0.99, 0.095, 5) == 0.0 and scalp.fee(0.99, 0.095, 10) == pytest.approx(0.001)


def test_signals():
    prev, m = moment(T0 + 60, 0.40, 0.41), moment(T0 + 120, 0.45, 0.46, model=0.55, btc_z=2.0,
                                                    kalshi=0.50)
    assert scalp.minute_side("always", 0, m, prev) == "up"
    assert scalp.minute_side("follow", 0.03, m, prev) == "up"
    assert scalp.minute_side("fade", 0.03, m, prev) == "down"
    assert scalp.minute_side("follow", 0.10, m, prev) is None
    assert scalp.minute_side("fair", 0.05, m, prev) == "up"
    assert scalp.minute_side("btc_lag", 1.5, m, prev) is None  # the market moved with it
    assert scalp.minute_side("kalshi", 0.04, m, prev) == "up"
    sure = moment(T0 + 120, 0.95, 0.96)
    assert scalp.minute_side("drift", 0.8, sure, None) == "up"
    assert scalp.minute_side("tail", 0, sure, None) == "up"
    assert scalp.minute_side("tail", 0, moment(T0 + 120, 0.03, 0.04), None) == "down"
    assert scalp.minute_side("tail", 0, moment(T0 + 120, 0.98, 0.99), None) is None  # 99c


def test_a_scalp_pays_the_spread_and_two_fees_unless_its_target_fills():
    entry = moment(T0 + 60, 0.49, 0.50)
    flat = [moment(T0 + 120, 0.49, 0.50)]
    # bought at 0.50 + 0.024 fee, sold at 0.49 - 0.024 fee
    assert scalp.scalp_pnl("up", entry, flat, None) == pytest.approx(0.49 - 0.024 - 0.524)
    up = [moment(T0 + 120, 0.53, 0.54), moment(T0 + 180, 0.49, 0.50)]
    # a resting sell at 0.52 was reached on the way: no fee on the way out
    assert scalp.scalp_pnl("up", entry, up, 0.02) == pytest.approx(0.52 - 0.524)
    # Down: bought at 1 - 0.49, sold at 1 - 0.50
    assert scalp.scalp_pnl("down", entry, flat, None) == pytest.approx(0.50 - 0.024 - 0.534)


def test_minute_scalps_trade_once_a_window_and_exit_before_its_last_minute():
    ms = [moment(T0 + 60 * k, 0.49, 0.50) for k in range(1, 15)]
    trades = scalp.minute_scalps(ms)
    always = {r: t for r, t in trades.items() if r.signal == "always" and r.target is None}
    hold1 = next(t for r, t in always.items() if r.hold == 1)
    assert len(hold1) == 1 and hold1[0][1] == pytest.approx(0.49 - 0.024 - 0.524)
    # 5 minutes from the first moment (1 min in) ends at 6 min, before the last minute
    assert any(r.hold == 5 for r in always)


def test_judge_counts_surely_positive_rules():
    good = scalp.Rule("fair", 0.05, 1, None)
    bad = scalp.Rule("always", 0.0, 1, None)
    explore = {good: [(f"w{i}", 0.02 + 0.001 * (i % 3)) for i in range(150)],
               bad: [(f"w{i}", -0.05) for i in range(150)]}
    check = {good: [(f"v{i}", 0.01 + 0.001 * (i % 3)) for i in range(150)]}
    j = scalp.judge([good, bad], explore, check)
    assert j["sure_explore"] == 1 and j["sure_check"] == 1 and j["sure_both"] == 1
    assert j["best"] == good.name


def test_sweeps_measure_what_the_price_did_next():
    found = defaultdict(list)
    end = T0 + 300
    prints = [(T0 + 10.0, 0.50, 300, end), (T0 + 10.0, 0.52, 300, end),  # a 600-lot buy sweep
              (T0 + 16.0, 0.51, 5, end), (T0 + 41.0, 0.50, 5, end), (T0 + 71.0, 0.53, 5, end)]
    scalp._sweep_window("w", prints, found)
    assert found[(500, 5)] == [("w", pytest.approx(-0.01))]  # came back 1c after 5 s
    assert found[(500, 30)] == [("w", pytest.approx(-0.02))]
    assert found[(500, 60)] == [("w", pytest.approx(0.01))]
    assert (2000, 5) not in found


def test_report_without_data(tmp_path):
    s = scalp.analyze(tmp_path, say=lambda line: None)
    text = scalp.render(s)
    assert "round trip" in text and s["second"]["windows"] == 0


def test_stop_and_target_exits():
    cost = 0.50 + scalp.fee(0.50)
    # the bid falls through the 2c stop: sold there, as a taker
    assert scalp._exit(0.50, cost, [0.49, 0.47, 0.60], 0.04, 0.02, 0.095, 10) == \
        pytest.approx(0.47 - scalp.fee(0.47) - cost)
    # it climbs to the 4c target first: the resting sell fills, no fee
    assert scalp._exit(0.50, cost, [0.49, 0.55, 0.40], 0.04, 0.02, 0.095, 10) == \
        pytest.approx(0.54 - cost)
    # neither: sold at the end
    assert scalp._exit(0.50, cost, [0.49, 0.50], 0.04, 0.02, 0.095, 10) == \
        pytest.approx(0.50 - scalp.fee(0.50) - cost)


def test_a_stop_on_the_late_favourite_sells_a_second_after_it_triggers():
    end = T0 + 300
    prints = [(end - 20.0, 0.99, 50, end),  # bought Up at 0.99 with 20 s left
              (end - 15.0, 0.70, 10, end),  # trades at 0.70: the 80c stop triggers ...
              (end - 14.5, 0.60, 10, end),  # (too soon for the sale to arrive)
              (end - 13.8, 0.66, 10, end)]  # ... and sells a cent under this one
    got = scalp._late_stop_window(prints, "up", 0.095)
    cost = 0.99 + scalp.fee(0.99)
    assert got[None] == (pytest.approx(1 - cost), False, True)
    assert got[0.80] == (pytest.approx(0.65 - scalp.fee(0.65) - cost), True, True)
    assert got[0.50] == (pytest.approx(1 - cost), False, True)  # never traded that low
    assert scalp._late_stop_window(prints[1:], "up", 0.095) is None  # never at 99c


def test_the_fair_value_bet_with_a_stop():
    ms = [moment(T0 + 60, 0.49, 0.50, model=0.60), moment(T0 + 120, 0.44, 0.45),
          moment(T0 + 180, 0.38, 0.39)]
    for m in ms:
        m.up = 1  # Up won after all
    rows = {r["stop"]: r for r in scalp.model_stops(ms, explore={DAY})}
    cost = 0.50 + scalp.fee(0.50)
    assert rows[None]["explore"]["mean"] == pytest.approx(1 - cost)
    assert rows[0.05]["explore"]["mean"] == pytest.approx(0.44 - scalp.fee(0.44) - cost)
    assert rows[0.10]["explore"]["mean"] == pytest.approx(0.38 - scalp.fee(0.38) - cost)
