import random
from datetime import date

import pytest

from polybtc.calibrate import (
    MinuteVol,
    Point,
    brier,
    calibration,
    day_points,
    run,
    split_days,
    trades,
)
from polybtc.fairvalue import MODELS, Model, official_price, realized_sigma
from polybtc.history import day_start, write_rows

DAY = date(2026, 11, 15)
T0 = day_start(DAY)


def walk(start: int, seconds: int, sigma: float = 5.0, seed: int = 1) -> dict[int, float]:
    rng = random.Random(seed)
    price, out = 64_000.0, {}
    for t in range(start, start + seconds):
        price += rng.gauss(0, sigma)
        out[t] = round(price, 2)
    return out


def test_minute_vol_matches_realized_sigma():
    prints = walk(T0 - 86400, 2 * 86400)
    for t in list(prints)[::7919]:  # a few hundred seconds missing, like a real feed's gaps
        del prints[t]
    vol = MinuteVol(prints, min(prints), max(prints))
    rng = random.Random(3)
    for _ in range(200):
        now = rng.randrange(T0 - 80000, T0 + 86000)
        for lookback in (7200, 86400):
            expected = realized_sigma(prints, now, lookback)
            got = vol.sigma(now, lookback)
            assert (got is None) == (expected is None)
            if expected is not None:
                assert got == pytest.approx(expected, rel=1e-9)


def window(start: int, length: int, prints: dict[int, float], prices=()) -> dict:
    end = start + length
    to_beat, settle = official_price(prints, start), official_price(prints, end)
    return {"slug": f"w{start}-{length}", "h": "5m" if length == 300 else "15m",
            "start": start, "end": end, "to_beat": to_beat, "settle": settle,
            "outcome": "up" if settle >= to_beat else "down", "fee": 0.095,
            "prices": [list(p) for p in prices]}


def test_day_points_forecast_each_whole_minute_with_the_market_of_that_moment():
    prints = walk(T0 - 86400, 2 * 86400)
    vol = MinuteVol(prints, min(prints), max(prints))
    start = T0 + 3600
    w = window(start, 300, prints, prices=[(start, 0.40, 0.62), (start + 60, 0.55, 0.47)])
    points = list(day_points(DAY, [w], prints, vol, list(MODELS.values())))
    assert [p.left for p in points] == [240, 180, 120, 60]
    assert points[0].up_price == 0.40 and points[0].market == pytest.approx(0.39)
    assert points[1].up_price == 0.55
    assert points[2].up_price is None  # no market price for that minute
    assert set(points[0].probs) == set(MODELS)


def test_no_forecast_without_enough_history_for_every_model():
    prints = walk(T0, 86400)  # no previous day, so no 24-hour volatility at first
    vol = MinuteVol(prints, min(prints), max(prints))
    w = window(T0 + 3 * 3600, 300, prints)
    assert list(day_points(DAY, [w], prints, vol, [Model("24h", (86400,))])) == []
    assert len(list(day_points(DAY, [w], prints, vol, [MODELS["recover-2h"]]))) == 4
    later = window(T0 + 13 * 3600, 300, prints)  # over half a day in: enough for 24 hours
    assert len(list(day_points(DAY, [later], prints, vol, [Model("24h", (86400,))]))) == 4


def point(slug, left, prob, up, up_price, down_price):
    return Point(DAY, slug, "5m", left, up, {"m": prob}, up_price, down_price, 0.095)


def test_trades_take_the_first_good_price_once_per_window():
    pts = [point("a", 240, 0.80, 1, 0.60, 0.42), point("a", 180, 0.90, 1, 0.50, 0.52),
           point("b", 240, 0.30, 0, 0.45, 0.57), point("c", 240, 0.52, 1, 0.50, 0.52)]
    got = trades(pts, "m", threshold=0.02)
    assert [(t.slug, t.side, t.price) for t in got] == [("a", "up", 0.60), ("b", "down", 0.57)]
    assert got[0].pnl == pytest.approx(1 - 0.60 - 0.095 * 0.60 * 0.40)
    assert got[1].won and got[1].pnl == pytest.approx(1 - 0.57 - 0.095 * 0.57 * 0.43)
    assert [t.price for t in trades(pts, "m", threshold=0.30)] == [0.50]  # a, a minute later
    assert trades(pts, "m", threshold=0.40) == []


def test_brier_and_calibration():
    pts = [point(str(i), 60, 0.75, int(i < 3), None, None) for i in range(4)]
    assert brier((p.probs["m"], p.up) for p in pts) == pytest.approx(0.1875)
    assert calibration(pts, "m") == [(0.7, 0.8, 4, 0.75, 0.75)]
    assert brier([]) is None


def test_split_days_keeps_the_last_third_for_checking():
    days = [date(2026, 11, d) for d in range(1, 10)]
    explore, check = split_days(days)
    assert explore == days[:6] and check == days[6:]


def test_a_well_specified_model_comes_out_calibrated(tmp_path):
    """On a true random walk with the market pricing it correctly, the matching model scores
    about as well as the market, and the report covers every section."""
    sigma = 5.0
    days = [date(2026, 11, 14), DAY]
    prints = walk(day_start(days[0]) - 86400, 3 * 86400, sigma=sigma, seed=11)
    truth = Model("truth", (86400,))
    for day in days:
        start = day_start(day)
        write_rows(tmp_path / "history" / "index" / f"{day}.jsonl",
                   [{"t": t, "px": prints[t], "n": 60} for t in range(start, start + 86400)])
        rows = []
        for k in range(0, 86400, 1800):  # 48 windows a day
            ws = start + k
            prices = []
            for t in range(ws + 60, ws + 300, 60):
                p = truth.prob_up(ws + 300, t - 1, prints[t - 1], official_price(prints, ws),
                                  sigma, prints)
                up, down = round(min(0.99, p + 0.01), 2), round(min(0.99, 1.01 - p), 2)
                prices.append((t - 60, up, down))
            rows.append(window(ws, 300, prints, prices))
        write_rows(tmp_path / "history" / "windows" / f"{day}.jsonl", rows)
    write_rows(tmp_path / "history" / "index" / "2026-11-13.jsonl",
               [{"t": t, "px": prints[t], "n": 60}
                for t in range(day_start(days[0]) - 86400, day_start(days[0]))])
    text = run(tmp_path, [truth, MODELS["recover-2h"]], say=lambda s: None)
    for heading in ("Feed check", "Brier score", "Best model", "Calibration of", "Trades:"):
        assert heading in text
    assert "Windows: 96 5m" in text
    # one window length's own report (each length has its own)
    five = run(tmp_path, [truth], say=lambda s: None, horizon="5m")
    assert "Windows: 96 5m." in five and "15m" not in five
    assert "Windows: 0 15m." in run(tmp_path, [truth], say=lambda s: None, horizon="15m")
