import math
import random
from statistics import NormalDist

import pytest

from polybtc.fairvalue import (
    FEED_TO_BRTI,
    Model,
    forecast_terms,
    minute_moves,
    move_weights,
    official_price,
    prob_up,
    realized_sigma,
    t_cdf,
    taker_edges,
)

END = 1_000_000


def feed_of(brti: list[float]) -> list[float]:
    """The feed: each second, the average of the last 60 BRTI prints."""
    return [sum(brti[i - 59 : i + 1]) / 60 for i in range(59, len(brti))]


def test_official_price_is_the_feed_a_second_before():
    assert official_price({END - 1: 64_000.5}, END) == 64_000.5
    assert official_price({}, END) is None


def test_move_weights_long_before_the_end():
    # F(now + h) - F(now) for h well over a minute: the moves the average hasn't fully
    # counted yet ramp up to 1, the moves still to come count fully, then ramp down
    w = move_weights(300)
    assert w[0] == pytest.approx(59 / 60)
    assert w[100] == 1.0
    assert w[300] == pytest.approx(1 / 60)
    assert min(w) == -58 and max(w) == 300
    assert sum(x * x for x in w.values()) == pytest.approx(300 - 20, abs=0.1)  # ~ h - 60/3


def test_forecast_terms_match_a_simulated_feed():
    """Regress simulated F(now + h) - F(now) on BTC's move over the last minute: the slope
    and the leftover variance must be what forecast_terms says."""
    rng = random.Random(5)
    for h in (30, 120):
        xs, ys = [], []
        for _ in range(3000):
            brti, price = [], 0.0
            for _ in range(60 + 60 + h):
                price += rng.gauss(0, 1)
                brti.append(price)
            feed = feed_of(brti)  # feed[k] is F at BRTI index k + 59
            now = 60  # a feed index with a full minute of BRTI before it
            xs.append(brti[now + 59] - brti[now - 1])  # B(now) - B(now - 60)
            ys.append(feed[now + h] - feed[now])
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        covariance = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
        beta = covariance / sum((x - mx) ** 2 for x in xs)
        left = sum((y - my - beta * (x - mx)) ** 2 for x, y in zip(xs, ys, strict=True)) / n
        (want_beta,), want_var = forecast_terms(h, 1)
        assert beta == pytest.approx(want_beta, abs=0.04)
        assert left == pytest.approx(want_var, rel=0.08)
        assert sum((y - my) ** 2 for y in ys) / n == pytest.approx(
            forecast_terms(h, 0)[1], rel=0.08)


def test_minute_moves_read_the_feeds_changes():
    prints = {END - 2: 63_999.0, END - 1: 64_000.0, END: 64_000.5}
    assert minute_moves(prints, END, 2) == pytest.approx([30.0, 60.0])  # 60 x each change
    assert minute_moves(prints, END, 3) is None


def test_more_lags_explain_more():
    """Each extra minute move known can only narrow the forecast; with the whole last minute
    the forecast of where BTC is now is far tighter than from the average alone."""
    variances = [forecast_terms(300, lags)[1] for lags in (0, 1, 5, 60)]
    assert variances == sorted(variances, reverse=True)
    # The part due to not knowing BTC's live price: ~20 sigma^2 with no lags (60/3)
    future_only = forecast_terms(300, 0)[1] - 20
    assert variances[-1] - future_only < 5


def test_recovering_btc_from_the_feed_on_a_simulation():
    """BTC jumps $100, then the feed (a minute's average) only gets partway there. With the
    feed's recent changes the model works out BTC is $100 up, and calls Up nearly certain."""
    brti = [64_000.0] * 120 + [64_100.0] * 20
    feed = dict(enumerate(feed_of(brti)))  # the feed only reflects 20 of 60 seconds so far
    now = max(feed)
    assert feed[now] == pytest.approx(64_000 + 100 * 20 / 60)
    sure = prob_up(now + 301, now, feed[now], 64_050, 1.0, feed, lags=60)
    lagged = prob_up(now + 301, now, feed[now], 64_050, 1.0, feed, lags=0)
    assert sure > 0.95 and lagged < 0.5


def test_even_odds_when_the_feed_sits_on_the_price_to_beat_and_is_flat():
    flat = {END - 300: 64_000.0, END - 301: 64_000.0}
    assert prob_up(END, END - 300, 64_000, 64_000, 6.0, flat) == pytest.approx(0.5)


def test_higher_price_means_more_likely_up():
    probs = [prob_up(END, END - 120, 64_000 + d, 64_000, 6.0) for d in (-70, 0, 20, 90)]
    assert probs == sorted(probs)
    assert probs[0] < 0.2 and probs[-1] > 0.8


def test_a_rising_feed_means_btc_is_already_higher():
    rising = {END - 201: 63_999.5, END - 200: 64_000.0}  # BTC up $30 over the last minute
    flat = {END - 201: 64_000.0, END - 200: 64_000.0}
    assert prob_up(END, END - 200, 64_000, 64_000, 6.0, rising) > 0.55  # about +$15 now
    assert prob_up(END, END - 200, 64_000, 64_000, 6.0, rising, lags=0) == pytest.approx(0.5)
    assert prob_up(END, END - 200, 64_000, 64_000, 6.0, flat) == pytest.approx(0.5)


def test_more_time_left_means_less_certain():
    near = prob_up(END, END - 70, 64_030, 64_000, 6.0)
    far = prob_up(END, END - 600, 64_030, 64_000, 6.0)
    assert near > far > 0.5


def test_settled_once_the_final_second_is_known():
    assert prob_up(END, END - 1, 64_010, 64_000, 6.0, {END - 1: 64_010}) == 1.0
    assert prob_up(END, END, 64_010, 64_020, 6.0, {END - 1: 63_000}) == 0.0


def test_feed_volatility_converts_to_brti():
    """On a simulated BRTI with sigma 6, the feed's one-minute changes understate it, and the
    model's conversion recovers it."""
    rng = random.Random(9)
    brti, price = [], 64_000.0
    for _ in range(4 * 3600 + 59):
        price += rng.gauss(0, 6.0)
        brti.append(price)
    feed = dict(enumerate(feed_of(brti)))
    now = max(feed)
    raw = realized_sigma(feed, now, lookback=4 * 3600 - 120)
    assert raw < 5.5  # the average moves less than BTC
    model = Model("test", (4 * 3600 - 120,))
    assert model.sigma(feed, now) == pytest.approx(6.0, rel=0.1)
    assert math.sqrt(60 / 40) == pytest.approx(FEED_TO_BRTI, rel=0.02)


def test_realized_sigma_from_minute_steps():
    prints = {t: 64_000.0 + (60.0 if (t // 60) % 2 else 0.0) for t in range(0, 3601)}
    # Every 60-second change is +-60 dollars: sigma = 60 / sqrt(60)
    assert realized_sigma(prints, 3600, lookback=3600) == pytest.approx(60 / math.sqrt(60))
    assert realized_sigma({0: 1.0}, 3600) is None


def test_t_cdf_matches_closed_forms():
    for t in (-3.0, -0.7, 0.0, 0.4, 2.5):
        # 1 degree of freedom is the Cauchy distribution; 2 has its own closed form
        assert t_cdf(t, 1) == pytest.approx(0.5 + math.atan(t) / math.pi, abs=1e-10)
        assert t_cdf(t, 2) == pytest.approx(0.5 + t / (2 * math.sqrt(2 + t * t)), abs=1e-10)
        # Many degrees of freedom: nearly normal
        assert t_cdf(t, 2000) == pytest.approx(NormalDist().cdf(t), abs=1e-3)


def test_fat_tails_give_upsets_more_chance():
    normal = prob_up(END, END - 300, 64_150, 64_000, sigma=4.0)
    fat = prob_up(END, END - 300, 64_150, 64_000, sigma=4.0, df=5)
    assert 0.5 < fat < normal


def test_model_volatility_mixes_variances():
    model = Model("test", (100, 200))
    assert model.combine({100: 3.0, 200: 4.0}.get) == pytest.approx(
        FEED_TO_BRTI * math.sqrt(12.5))
    assert model.combine({100: 3.0}.get) is None


def test_edges_include_the_fee():
    up, down = taker_edges(0.70, best_bid=0.60, best_ask=0.62, theta=0.095)
    assert up.side == "up" and up.price == 0.62
    assert up.edge == pytest.approx(0.70 - 0.62 - 0.095 * 0.62 * 0.38)
    assert down.side == "down" and down.price == pytest.approx(0.40)
    assert down.edge == pytest.approx(0.30 - 0.40 - 0.095 * 0.40 * 0.60)


def test_no_edge_without_a_price():
    assert taker_edges(0.5, None, None) == []


def test_live_model_from_btcs_live_price():
    """A minute or more before the end every second is still to come: the forecast is the
    live price plus a random walk, plus the estimate's own error."""
    from polybtc.fairvalue import prob_up_live

    end, now = END, END - 200
    live = {now: 64_040.0}
    feed = {now: 64_000.0}  # the lagging average doesn't matter here
    p = prob_up_live(end, now, feed, now, live, 0.0, 0.0, 64_000, sigma=6.0)
    ahead = list(range(140, 200))  # seconds end-60..end-1, counted from now
    pair_sum = sum(d * (2 * (59 - k) + 1) for k, d in enumerate(ahead))
    assert p == pytest.approx(NormalDist().cdf(40 / (6.0 * math.sqrt(pair_sum) / 60)))
    # The estimate's error widens it; the bias moves it
    assert 0.5 < prob_up_live(end, now, feed, now, live, 0.0, 30.0, 64_000, 6.0) < p
    assert prob_up_live(end, now, feed, now, live, -40.0, 0.0, 64_000, 6.0) == pytest.approx(0.5)


def test_live_model_matches_a_simulation_inside_the_last_minute():
    from polybtc.fairvalue import prob_up_live

    rng = random.Random(21)
    sigma, start = 5.0, 64_000.0
    brti, price = {}, start
    for t in range(END - 200, END - 25):
        price += rng.gauss(0, sigma)
        brti[t] = price
    now = END - 26  # 35 of the final minute's 60 seconds have happened
    feed = {t: sum(brti[s] for s in range(t - 59, t + 1)) / 60 for t in range(END - 140, now)}
    to_beat = brti[now] + 4.0
    model = prob_up_live(END, now - 1, feed, now, brti, 0.0, 0.0, to_beat, sigma)
    wins, paths = 0, 4000
    for _ in range(paths):
        total, p = sum(brti[s] for s in range(END - 60, now + 1)), brti[now]
        for _ in range(now + 1, END):
            p += rng.gauss(0, sigma)
            total += p
        wins += total / 60 >= to_beat
    assert model == pytest.approx(wins / paths, abs=0.025)


def test_live_model_leans_on_the_feed_for_seconds_it_covers():
    """Near the end the feed's exact sum covers most of the minute, so even estimates $50
    wrong barely move the forecast."""
    from polybtc.fairvalue import prob_up_live

    brti = {t: 64_000.0 + (t - END) * 0.5 for t in range(END - 200, END - 3)}
    feed = {t: sum(brti[s] for s in range(t - 59, t + 1)) / 60 for t in range(END - 120, END - 4)}
    wrong = {t: v + 50 for t, v in brti.items()}
    to_beat = feed[END - 5] - 0.5
    right = prob_up_live(END, END - 5, feed, END - 4, brti, 0.0, 0.5, to_beat, 5.0)
    off = prob_up_live(END, END - 5, feed, END - 4, wrong, 0.0, 0.5, to_beat, 5.0)
    assert right == pytest.approx(off, abs=0.15)


def test_live_model_is_settled_once_the_feed_has_the_final_second():
    from polybtc.fairvalue import prob_up_live

    feed = {END - 1: 64_001.0}
    assert prob_up_live(END, END - 1, feed, END, {END: 0.0}, 0, 0, 64_000, 5.0) == 1.0
    assert prob_up_live(END, END - 1, feed, END, {END: 0.0}, 0, 0, 64_002, 5.0) == 0.0
