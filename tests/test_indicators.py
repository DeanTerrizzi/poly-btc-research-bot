import math
import random
from datetime import date

import pytest

from polybtc import indicators
from polybtc.calibrate import MinuteVol

T0 = 1_794_960_000  # 2026-11-18 00:00 UTC


def test_chart_indicators_on_a_steady_climb():
    prints = {T0 + s: 60_000 + 0.1 * s for s in range(0, 7200)}
    x = indicators.chart_indicators(prints, T0 + 7199, sigma=2.0)
    assert x["mom_1m"] == pytest.approx(6.0 / (2.0 * math.sqrt(60)))
    assert x["mom_1h"] > 0 and x["mom_10s"] > 0
    assert x["rsi"] == pytest.approx(1.0)  # every minute up: RSI 100
    assert x["stoch"] == pytest.approx(0.5)  # at the top of its range
    assert x["ema_cross"] > 0 and x["bollinger"] > 0
    assert abs(x["macd"]) < 0.05  # a straight line: MACD settles on its signal
    del prints[T0 + 7199 - 60 * 30]
    assert indicators.chart_indicators(prints, T0 + 7199, sigma=2.0) is None  # a hole


def test_logistic_regression_finds_known_weights():
    rng = random.Random(1)
    xs, ys = [], []
    for _ in range(20_000):
        a, b = rng.gauss(0, 1), rng.gauss(0, 1)
        p = indicators.sigmoid(0.3 + 1.5 * a - 0.8 * b)
        xs.append([1.0, a, b])
        ys.append(int(rng.random() < p))
    weights, errors = indicators.fit_logistic(xs, ys, l2=0.0)
    assert weights == pytest.approx([0.3, 1.5, -0.8], abs=0.08)
    assert all(0 < e < 0.05 for e in errors)


def row(key, left, up, market, up_price=None, down_price=None, **x):
    up_price = market + 0.01 if up_price is None else up_price
    down_price = 1 - market + 0.01 if down_price is None else down_price
    return indicators.Row(date(2026, 11, 18), key, "5m", left, up, up_price, down_price, 0.095,
                          market, {n: x.get(n, 0.0) for n in indicators.FEATURES})


def test_gain_and_trades():
    rows = [row("a", 120, 1, 0.5), row("a", 60, 1, 0.5), row("b", 120, 0, 0.5)]
    # forecasts that knew the outcomes beat a coin flip; the same ones save nothing
    gain = indicators.gain(rows, [0.9, 0.9, 0.1], [0.5, 0.5, 0.5])
    assert gain["share"] == pytest.approx(1 - math.log(1 / 0.9) / math.log(2))
    assert gain["windows"] == 2
    assert indicators.gain(rows, [0.5] * 3, [0.5] * 3)["share"] == 0
    # with chances of 0.9 / 0.9 / 0.1, Up at 0.51 is worth buying in window a (once), and Down
    # at 0.51 in window b
    t = indicators.trades(rows, [0.9, 0.9, 0.1], 0.05)
    assert t["n"] == 2 and t["won"] == 1.0
    assert t["mean"] == pytest.approx(1 - 0.51 - 0.095 * 0.51 * 0.49)


def test_day_rows_from_a_window():
    prints = {T0 - 7200 + s: 60_000 + 0.05 * s for s in range(7200 + 400)}
    vol = MinuteVol(prints, min(prints), max(prints))
    window = {"slug": "w", "h": "5m", "start": T0, "end": T0 + 300, "to_beat": 60_360.0,
              "outcome": "up", "fee": 0.095,
              "prices": [[T0 + 60 * k, 0.55, 0.47] for k in range(5)]}
    flows = {f"5m-{T0}": {0: [30.0, 10.0], 1: [5.0, 15.0]}}
    rows = indicators.day_rows(date(2026, 11, 18), [window], {f"5m-{T0 - 300}": "down"}, prints,
                               vol, flows)
    assert [r.left for r in rows] == [240, 180, 120, 60]
    first, second = rows[0], rows[1]
    assert first.market == pytest.approx(0.54) and first.up == 1
    assert first.x["last"] == -1.0
    assert first.x["flow_1m"] == pytest.approx(0.5)  # 30 bought, 10 sold in minute 0
    assert second.x["flow_1m"] == pytest.approx(-0.5)
    assert second.x["flow_all"] == pytest.approx(10 / 60)
    assert first.x["market_mom"] == 0.0  # no price a minute before the window opened


def test_report_without_history(tmp_path):
    s = indicators.analyze(tmp_path, say=lambda line: None)
    assert s["days"]["count"] == 0 and "polybtc-history" in indicators.render(s)
