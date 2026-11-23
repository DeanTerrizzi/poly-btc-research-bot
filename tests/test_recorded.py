import json
import random
from datetime import date

import pytest

from polybtc.history import day_start
from polybtc.recorded import FEED, LIVE, replay_day, report, run

DAY = date(2026, 11, 18)
T0 = day_start(DAY)


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def recorded(tmp_path):
    """Three hours as the recorder would have saved them: the feed (BRTI's minute average),
    live prices $1.50 under BRTI, quotes for an hour of 5-minute windows, and outcomes."""
    rng = random.Random(4)
    brti, price = {}, 64_000.0
    for t in range(T0, T0 + 3 * 3600):
        price += rng.gauss(0, 5.0)
        brti[t] = round(price, 2)
    feed = {t: round(sum(brti[s] for s in range(t - 59, t + 1)) / 60, 2)
            for t in range(T0 + 59, T0 + 3 * 3600)}
    folder = tmp_path / str(DAY)
    write(folder / "index.jsonl", [{"t": t, "px": px, "n": 60} for t, px in feed.items()])
    write(folder / "spot.jsonl", [{"t": t + 0.05, "est": brti[t] - 1.5, "q": {}}
                                  for t in brti])
    quotes, windows = [], []
    for start in range(T0 + 2 * 3600, T0 + 3 * 3600 - 300, 300):
        slug = f"cpc-btc-updown-5m-{start}"
        end = start + 300
        to_beat, settle = feed[start - 1], feed[end - 1]
        windows.append({"slug": slug, "h": "5m", "start": start, "end": end, "to_beat": to_beat,
                        "settle": settle, "outcome": "up" if settle >= to_beat else "down",
                        "fee": 0.095})
        quotes += [{"t": start + 0.2, "slug": slug, "h": "5m", "bid": 0.49, "ask": 0.51},
                   {"t": start + 150.2, "slug": slug, "h": "5m", "bid": 0.30, "ask": 0.33}]
    write(folder / "quotes.jsonl", quotes)
    write(folder / "windows.jsonl", windows)
    return tmp_path


def test_replay_forecasts_every_ten_seconds_with_both_models(recorded):
    points, checks = replay_day(recorded, DAY)
    assert len({p.slug for p in points}) == 11
    assert sorted({p.left for p in points})[-1] == 290 and min(p.left for p in points) == 10
    assert set(points[0].probs) == {FEED, LIVE}
    first = points[0]
    assert (first.up_price, first.down_price) == (0.51, pytest.approx(0.51))
    later = [p for p in points if p.slug == first.slug and p.left == 140][0]
    assert later.up_price == 0.33  # the quote read at that moment
    # Our live prices ran $1.50 under BRTI: the checks find it, give or take rounding
    assert sum(checks) / len(checks) == pytest.approx(1.5, abs=0.02)


def test_on_a_random_walk_the_two_models_nearly_agree(recorded):
    """Theory (see fairvalue.forecast_terms): on a pure random walk the feed's changes recover
    almost all of BTC's live price, worth about 3.6 seconds of moves. The live model's gain
    is mostly in the last minute (on 142 simulated windows, Brier 0.017 against 0.024 with 30
    seconds left). Beyond that it pays off only where real BTC isn't a random walk, which the
    recorded days measure."""
    from polybtc.calibrate import brier

    points, _ = replay_day(recorded, DAY)
    live = brier((p.probs[LIVE], p.up) for p in points)
    feed = brier((p.probs[FEED], p.up) for p in points)
    assert abs(live - feed) < 0.01


def test_report_sections(recorded):
    text = run(recorded, say=lambda s: None)
    for heading in ("Nowcast:", "Brier score", "Brier by time left", "Calibration of the live",
                    "Trades:"):
        assert heading in text


def test_no_recordings_yet(tmp_path):
    assert "No forecasts yet" in report([], [], [])
    assert "No forecasts yet" in run(tmp_path, say=lambda s: None)


def test_live_pair_check_counts_seconds_under_a_dollar(tmp_path):
    from polybtc.recorded import pair_seconds

    start = T0 + 900
    end = start + 900
    slug = "cpc-btc-updown-15m-2026-11-18-0015z"  # 00:15-00:30 UTC
    folder = tmp_path / str(DAY)
    write(folder / "spot.jsonl", [{"t": t + 0.05, "est": 1.0} for t in range(start, start + 20)])
    write(folder / "windows.jsonl", [{"slug": slug, "h": "15m", "start": start, "end": end,
                                      "to_beat": 100.0, "fee": 0.095, "outcome": "up"}])
    write(folder / "quotes.jsonl", [
        {"t": start + 0.2, "slug": slug, "h": "15m", "bid": 0.50, "ask": 0.52},
        {"t": start + 10.2, "slug": slug, "h": "15m", "bid": 0.60, "ask": 0.62}])
    # Kalshi steady at 0.50/0.52: no pair at first; once Polymarket rises, Kalshi Yes at 0.52
    # + Polymarket Down at 0.40 costs about 0.96 with fees
    write(folder / "kalshi.jsonl", [
        {"t": start + 0.3, "ticker": "K", "end": end, "strike": 100.0, "bid": 0.50,
         "bid_size": 10.0, "ask": 0.52, "ask_size": 20.0}])
    found = pair_seconds(tmp_path, DAY)
    assert found["seconds"] == 20
    assert found["sure"] == 10 and found["runs"] == [10]
    assert found["sizes"][0] == 20.0
    # Polymarket only: once Polymarket's Down cost 0.40 and Kalshi's buyers paid 0.48 for it,
    # the Kalshi-priced rule bought Down, which lost (the window ended Up)
    (day, slug_, cost, pay), = found["one_leg"]
    assert cost == pytest.approx(0.40 + 0.095 * 0.40 * 0.60) and pay == 0.0
    # an order sent then arrives a second later, and 0.40 is still there
    (day, slug_, cost, pay), = found["one_leg_late"]
    assert cost == pytest.approx(0.40 + 0.095 * 0.40 * 0.60) and found["one_leg_missed"] == 0


def test_the_kalshi_priced_rule_a_second_late_misses_a_price_that_has_gone(tmp_path):
    from polybtc.recorded import pair_seconds

    start = T0 + 900
    end = start + 900
    slug = "cpc-btc-updown-15m-2026-11-18-0015z"
    folder = tmp_path / str(DAY)
    write(folder / "spot.jsonl", [{"t": t + 0.05, "est": 1.0} for t in range(start, start + 20)])
    write(folder / "windows.jsonl", [{"slug": slug, "h": "15m", "start": start, "end": end,
                                      "to_beat": 100.0, "fee": 0.095, "outcome": "down"}])
    # Down costs 0.40 for one second (Kalshi's buyers pay 0.48), then 0.49: too dear
    write(folder / "quotes.jsonl", [
        {"t": start + 0.2, "slug": slug, "h": "15m", "bid": 0.50, "ask": 0.52},
        {"t": start + 10.2, "slug": slug, "h": "15m", "bid": 0.60, "ask": 0.62},
        {"t": start + 11.2, "slug": slug, "h": "15m", "bid": 0.51, "ask": 0.53}])
    write(folder / "kalshi.jsonl", [
        {"t": start + 0.3, "ticker": "K", "end": end, "strike": 100.0, "bid": 0.50,
         "bid_size": 10.0, "ask": 0.52, "ask_size": 20.0}])
    found = pair_seconds(tmp_path, DAY)
    (_, _, cost, pay), = found["one_leg"]  # at the price seen: bought, and won
    assert cost == pytest.approx(0.40 + 0.095 * 0.40 * 0.60) and pay == 1.0
    assert found["one_leg_late"] == [] and found["one_leg_missed"] == 1
