import json
import math
from datetime import date

import pytest

from polybtc import edges
from polybtc.api import Book, Level
from polybtc.history import day_start

PROGRAM = {"programs": [{"marketSlug": "cpc-btc-updown-1d-2026-11-18-2200z", "timePeriods": [{
    "rewardPool": 400, "status": "active", "discountFactor": 0.3, "targetSize": 10000,
    "maxSpread": 0.03}]}]}


class FakeClient:
    def incentives(self, params):
        return PROGRAM

    def book(self, slug):
        return Book(slug, (Level(0.57, 354.0), Level(0.56, 2605.0), Level(0.55, 13392.0)),
                    (Level(0.58, 289.0), Level(0.59, 654.0), Level(0.60, 10460.0)),
                    "MARKET_STATE_OPEN", None)


def test_the_normal_inverse():
    for p in (0.001, 0.02, 0.3, 0.5, 0.77, 0.99):
        assert edges._phi(edges._phi_inv(p)) == pytest.approx(p, abs=1e-6)


def test_rewards_on_todays_book():
    now = 1_795_100_000  # 2026-11-19 03:33 UTC: the window that began 2026-11-18 22:00
    r = edges.daily_rewards(FakeClient(), now)
    assert r["qualifies"] and r["pool"] == 400
    opts = {(o["ticks"], o["size"]): o for o in r["options"]}
    best = opts[(0, 1000)]
    share = (1000 / (1354 + 0.3 * 2605 + 0.09 * 13392) + 1000 / (1289 + 0.3 * 654 + 0.09 * 10460))
    assert best["per_day"] == pytest.approx(400 * share / 2)
    assert best["capital"] == pytest.approx(1000 * 0.57 + 1000 * 0.42)
    assert opts[(1, 1000)]["per_day"] < best["per_day"]
    assert "Liquidity rewards" in edges.render({"rewards": r})


def test_rewards_over_recorded_books(tmp_path):
    folder = tmp_path / "2026-11-19"
    folder.mkdir()
    rows = [{"t": 1_795_100_000 + k, "slug": "d", "bids": [[0.57, 354.0], [0.55, 13392.0]],
             "asks": [[0.58, 289.0], [0.60, 10460.0]]} for k in range(3)]
    rows.append({"t": 1_795_100_003, "slug": "d", "bids": [[0.57, 354.0]],
                 "asks": [[0.58, 289.0]]})  # too thin to reach the target: pays nobody
    (folder / "rewards.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    r = edges.recorded_rewards(tmp_path)
    assert r["seconds"] == 4 and r["paid"] == 0.75
    opts = {(o["ticks"], o["size"]): o for o in r["options"]}
    assert opts[(0, 1000)]["per_day"] > 0
    assert "recorded seconds" in edges.render({"rewards_recorded": r})


def write(data, kind, day, rows):
    folder = data / "history" / kind
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_hourly_windows_against_the_market(tmp_path):
    day = date(2026, 11, 17)
    t0 = day_start(day)
    prices = {t: 60_000 + 40 * math.sin(t / 900) + (t % 13) for t in range(t0, t0 + 4 * 3600)}
    write(tmp_path, "index", day, [{"t": t, "px": px, "n": 60} for t, px in prices.items()])
    start = t0 + 2 * 3600
    end = start + 3600
    to_beat = prices[start - 1]
    up = prices[end - 1] >= to_beat
    w = {"slug": "h", "h": "1h", "start": start, "end": end, "to_beat": to_beat,
         "outcome": "up" if up else "down", "fee": 0.095,
         # the market's price every minute: 50/50 with a 2c spread
         "prices": [[start + 60 * k, 0.51, 0.51] for k in range(60)]}
    write(tmp_path, "hourly", day, [w])
    h = edges.hourly(tmp_path, say=lambda line: None)
    assert h["windows"] == 1
    halves = [b for b in h["brier"].values() if b["market"] is not None]
    assert halves and halves[0]["market"] == pytest.approx(0.25)
    assert halves[0]["model"] is not None


def test_report_without_data(tmp_path):
    s = edges.analyze(tmp_path, say=lambda line: None, live=False)
    assert s["hourly"] is None and s["sisters"] is None
    assert edges.render(s).startswith("Edges")
