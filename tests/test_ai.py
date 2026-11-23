import gzip
import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

import pytest

from polybtc import ai
from polybtc.api import WindowMarket
from polybtc.calibrate import MinuteVol
from polybtc.windows import window_at

START = 1_794_978_000  # 2026-11-18 05:00:00 UTC: a 5m and a 15m window both start
DAY = date(2026, 11, 18)


def wiggly_feed(first: int, last: int) -> dict[int, float]:
    """A feed that wanders, so volatility and moves aren't all alike."""
    return {t: 60_000 + 25 * math.sin(t / 97) + 9 * math.sin(t / 13) + 0.01 * (t - START)
            for t in range(first, last + 1)}


def window(start: int = START, horizon: str = "5m") -> dict:
    end = start + (300 if horizon == "5m" else 900)
    prices = [[ts, round(0.40 + 0.03 * k, 2), round(0.58 - 0.03 * k, 2)]
              for k, ts in enumerate(range(start - 120, end, 60))]
    return {"slug": window_at(horizon, start).slug, "h": horizon, "start": start, "end": end,
            "to_beat": None, "outcome": "up", "fee": 0.095, "prices": prices}


def test_features_by_hand():
    prints = {t: 60_000.0 + (t - START) for t in range(START - 7300, START + 300)}
    vols = lambda lookback: 1.0  # noqa: E731
    x = ai.features("5m", START + 300, START + 60, 60_000.0, 0.40, 0.44, prints, START + 59,
                    vols, 0.40, 0.0)
    sigma = ai.DEFAULT_MODEL.combine(vols)
    assert x["market"] == pytest.approx(math.log(0.42 / 0.58))
    assert x["spread"] == pytest.approx(0.04)
    assert (x["left"], x["long"]) == (240, 0.0)
    assert x["gap"] == pytest.approx(59 / (sigma * math.sqrt(240)))
    assert x["mom_1m"] == pytest.approx(60 / (sigma * math.sqrt(60)))
    assert x["market_mom"] == pytest.approx(math.log(0.42 / 0.58) - math.log(0.40 / 0.60))
    assert x["calm"] == 0.0
    assert list(x) == ai.NAMES
    # A hole in the feed where a move is measured from: no moment
    del prints[START + 59 - 900]
    assert ai.features("5m", START + 300, START + 60, 60_000.0, 0.40, 0.44, prints, START + 59,
                       vols, None, 0.0) is None


def test_trade_pace_reads_the_same_on_part_of_the_trades():
    assert ai.trade_pace(100, 300, 180) == pytest.approx(0.0)  # the last minute was average
    busy = ai.trade_pace(3000, 6000, 180)
    assert busy == pytest.approx(math.log(1.5), abs=0.001)  # 1.5 times the average minute
    # The live stream carries about two thirds of the tape's trades: nearly the same reading
    assert ai.trade_pace(2000, 4000, 180) == pytest.approx(busy, abs=0.01)


def test_tape_days_run_from_5_pm_new_york():
    assert ai.tape_day_of(1794866400) == date(2026, 11, 17)  # 22:00 UTC on the 16th
    assert ai.tape_day_of(1794866399) == date(2026, 11, 16)
    assert ai.tape_day_of(START) == date(2026, 11, 18)


def test_live_features_match_the_history_ones():
    """The same window, read from history (minute prices, the tape) and live (each second's
    quote, the stream's trades): the same features at every whole minute."""
    w = window()
    prints = wiggly_feed(START - 7400, w["end"])
    w["to_beat"] = prints[START - 1]
    minutes = {0: 120.0, 1: 300.0, 2: 50.0, 3: 80.0, 4: 10.0}
    history = list(ai.window_moments(DAY, w, prints, MinuteVol(prints, min(prints), max(prints)),
                                     minutes))
    assert [m.left for m in history] == [240, 180, 120, 60]

    live = ai.Live(Path("/nonexistent"))
    prices = {ts: (up, down) for ts, up, down in w["prices"]}
    trades = [(START + 60 * m + 30, qty) for m, qty in minutes.items()]
    fed = 0
    got = []
    for s in range(START, w["end"]):
        while fed < len(trades) and trades[fed][0] < s:
            live.on_trades([{"t": trades[fed][0], "slug": w["slug"], "h": "5m",
                             "qty": trades[fed][1]}])
            fed += 1
        up, down = prices[(s // 60) * 60 - 60]  # the quote then, as history reads it
        bid, ask = round(1 - down, 6), up
        live.on_quote(w["slug"], s, bid, ask)
        if (s - START) % 60 == 0 and s - START >= 60 and w["end"] - s >= 60:
            market = WindowMarket(w["slug"], "5m", START, w["end"], w["to_beat"], None,
                                  "MARKET_STATUS_OPEN", 0.095, 0.01, 0.01, bid, ask)
            got.append(live.moment(s, market, prints, s - 1))
    assert len(got) == len(history)
    for live_x, m in zip(got, history, strict=True):
        assert live_x == pytest.approx(m.x, rel=1e-9, abs=1e-9)


def test_live_skips_moments_it_never_learned_from():
    w = window()
    prints = wiggly_feed(START - 7400, w["end"])
    live = ai.Live(Path("/nonexistent"))
    market = WindowMarket(w["slug"], "5m", START, w["end"], prints[START - 1], None,
                          "MARKET_STATUS_OPEN", 0.095, 0.01, 0.01, 0.48, 0.52)
    live.on_quote(w["slug"], START + 1, 0.48, 0.52)
    assert live.moment(START + 30, market, prints, START + 29) is None  # first minute
    assert live.moment(START + 250, market, prints, START + 249) is None  # last minute
    assert live.moment(START + 120, market, prints, START + 119) is not None
    late = ai.Live(Path("/nonexistent"))
    late.on_quote(w["slug"], START + 100, 0.48, 0.52)  # started after the window opened
    assert late.moment(START + 120, market, prints, START + 119) is None


def planted(n: int, seed: int, day: date) -> list[ai.Moment]:
    """Moments where Up wins 70% of the time when `gap` is positive and 30% when not, though
    the market always says 50%."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        x = [rng.gauss(0, 1) for _ in ai.NAMES]
        up = int(rng.random() < (0.7 if x[ai.NAMES.index("gap")] > 0 else 0.3))
        out.append(ai.Moment(day, f"5m-{seed}-{i}", "5m", 120, up, 0.51, 0.51, 0.095, 0.5, x))
    return out


def test_the_trees_learn_a_pattern_the_market_missed():
    model, info = ai.fit(planted(4000, 1, DAY), planted(2000, 2, DAY + timedelta(days=1)))
    assert info["trees"] > 5
    assert info["valid_loss"] < info["market_valid_loss"] - 0.02
    x = [0.0] * len(ai.NAMES)
    x[ai.NAMES.index("gap")] = 1.0
    assert model.prob(0.5, x) > 0.62
    x[ai.NAMES.index("gap")] = -1.0
    assert model.prob(0.5, x) < 0.38
    assert max(info["importance"], key=info["importance"].get) == "gap"


def test_on_noise_the_trees_stay_near_the_market():
    rng = random.Random(5)

    def noise(n, day):
        out = []
        for i in range(n):
            market = rng.uniform(0.2, 0.8)
            out.append(ai.Moment(day, f"k{i}", "5m", 120, int(rng.random() < market), market,
                                 1 - market, 0.095, market, [rng.gauss(0, 1) for _ in ai.NAMES]))
        return out

    valid = noise(2000, DAY + timedelta(days=1))
    model, _ = ai.fit(noise(4000, DAY), valid)
    assert sum(abs(model.prob(m.market, m.x) - m.market) for m in valid) / len(valid) < 0.02


def test_a_saved_model_gives_the_same_chances(tmp_path):
    rows = planted(3000, 3, DAY)
    model, info = ai.fit(rows, trees=10)
    info["days"] = [str(DAY), str(DAY)]
    ai.save_model(tmp_path, model, info, {"windows": "2026-11-18", "tape": "2026-11-18"}, "5m")
    loaded, meta = ai.load_model(ai.model_path(tmp_path, "5m"))
    assert meta["horizon"] == "5m" and not ai.model_path(tmp_path, "15m").exists()
    assert meta["sources"] == {"windows": "2026-11-18", "tape": "2026-11-18"}
    for r in rows[:200]:
        assert loaded.prob(r.market, r.x) == pytest.approx(model.prob(r.market, r.x), abs=1e-8)
    # A model made for other features isn't used
    payload = json.loads(ai.model_path(tmp_path, "5m").read_text())
    payload["features"] = ["something else"]
    ai.model_path(tmp_path, "5m").write_text(json.dumps(payload))
    assert ai.load_model(ai.model_path(tmp_path, "5m")) is None


def test_walk_forward_trains_only_on_earlier_days(monkeypatch):
    days = [DAY - timedelta(days=k) for k in range(19, -1, -1)]
    moments = [m for k, d in enumerate(days) for m in planted(5, k, d)]
    seen = []

    def fake_train(rows, seed=1):
        seen.append(sorted({r.day for r in rows}))
        return ai.Booster(ai.NAMES, []), {"trees": 0}

    monkeypatch.setattr(ai, "train", fake_train)
    tested, probs, folds = ai.walk_forward(moments, say=lambda s: None)
    assert sorted({m.day for m in tested}) == days[ai.MIN_TRAIN:]
    assert len(folds) == math.ceil((len(days) - ai.MIN_TRAIN) / ai.STEP)
    for trained, fold in zip(seen, folds, strict=True):
        assert trained == days[:days.index(date.fromisoformat(fold["test"][0]))]
    assert probs == [m.market for m in tested]  # no trees: the market's own price


def test_retrains_only_when_theres_a_new_day(tmp_path):
    windows = tmp_path / "history" / "windows"
    windows.mkdir(parents=True)
    (windows / "2026-11-17.jsonl").write_text("")
    tape = tmp_path / "history" / "tape"
    tape.mkdir()
    with gzip.open(tape / "2026-11-17.csv.gz", "wt") as f:
        f.write("")
    assert ai.needs_training(tmp_path, "5m")  # no model yet
    ai.save_model(tmp_path, ai.Booster(ai.NAMES, []), {},
                  {"windows": "2026-11-17", "tape": "2026-11-17"}, "5m")
    assert not ai.needs_training(tmp_path, "5m")
    assert ai.needs_training(tmp_path, "15m")  # each length's model is its own
    (windows / "2026-11-18.jsonl").write_text("")
    assert ai.needs_training(tmp_path, "5m")


def test_the_report_says_when_theres_no_edge():
    rows = planted(400, 7, DAY)
    s = ai.summarize(rows, rows, [r.market for r in rows], [], {}, {})
    assert s["overall"]["gain"]["share"] == pytest.approx(0.0)
    tone, text = ai.verdict(s)
    assert tone == "warn" and "No edge yet" in text
    assert "No edge yet" in ai.render(s)
    empty = ai.summarize(rows, [], [], [], {}, {})
    assert ai.verdict(empty)[0] == "warn" and "Not enough days" in ai.render(empty)
