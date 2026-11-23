"""Fair value: the chance a window settles Up, from where BTC is now.

A window settles Up if its end price is at least its start price ("price to beat"). Each
official price is the average of the 60 one-second BRTI prints in the minute before it.

Polymarket's public 1-second index feed *is* that average, published every second: the
feed's value at second t averages the 60 prints up to t. So a window's price to beat is the
feed at start - 1, and its settlement is the feed at end - 1. On 2026-11-18 this matched to
the cent in 3,072 of 3,072 checks. Two things follow:

- The model forecasts one number, F(end - 1), from the feed up to now. No allowance for a
  feed gap is needed.
- Because the feed averages the last minute, it trails BTC's live price by about 30
  seconds. The market doesn't: its prices matched what this model would say if it could see
  about 30 seconds ahead.

The math: let B be BRTI itself, a random walk with volatility `sigma` dollars per
square-root second. F(end - 1) - F(now) is then a weighted sum of B's one-second moves
(`move_weights`): some have already happened but the average hasn't caught up with them,
and the rest are still to come. Something is known about the recent ones: each one-second
change in the feed is (B(t) - B(t - 60)) / 60, BTC's move over the minute to t. Conditioning
on the latest `lags` of those moves the forecast toward where BTC is now, and narrows it:
1 lag ("slope") uses only the latest change, and 60 ("recover") uses the last minute's worth.
For a random walk the mean and variance are then exact (`forecast_terms`). 0 lags
("lagged") ignores them. Tails are normal, or optionally Student-t.

`MODELS` are the variants `polybtc-calibrate` compares on history. `DEFAULT_MODEL` is the one
the recorder shows.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from statistics import NormalDist

from polybtc.fees import DEFAULT_THETA, taker_fee

AVERAGE_PRINTS = 60  # BRTI prints in each official price, and in each feed value
MIN_CHANGES = 10  # fewest one-minute changes to measure volatility from
MIN_COVERAGE = 0.5  # and at least this share of the lookback's minutes
_NORMAL = NormalDist()


def official_price(prints: Mapping[int, float], when: int) -> float | None:
    """The official (BRTI 60-second average) price at `when`: the feed's value a second
    before."""
    return prints.get(when - 1)


def move_weights(h: int) -> dict[int, float]:
    """How much each of B's one-second moves counts in F(now + h) - F(now), keyed by the
    move's second relative to now (0 = the move into second `now`)."""
    n = AVERAGE_PRINTS
    weights = {}
    for j in range(-n + 2, h + 1):
        later = min(max(h - j + 1, 0), n) / n  # its share in F(now + h)
        earlier = min(max(1 - j, 0), n) / n  # its share in F(now)
        if later != earlier:
            weights[j] = later - earlier
    return weights


@lru_cache(maxsize=8192)
def forecast_terms(h: int, lags: int) -> tuple[tuple[float, ...], float]:
    """For F(now + h) - F(now) with B a unit random walk, given BTC's minute moves
    M(now - k) = B(now - k) - B(now - k - 60) for k < `lags`: (betas, variance). The
    forecast's mean is the sum of betas[k] x M(now - k), and its variance is sigma^2 x
    variance. With no lags it's unconditional."""
    weights = move_weights(h)
    variance = sum(w * w for w in weights.values())
    if lags == 0:
        return (), variance
    n = AVERAGE_PRINTS
    # M(now - k) sums B's moves in seconds -k-59..-k, so it shares |a - b| fewer of them with
    # M(now - b)... and with the forecast, the weights on its seconds
    cov_mm = [[max(0, n - abs(a - b)) for b in range(lags)] for a in range(lags)]
    cov_fm = [sum(weights.get(j, 0.0) for j in range(-k - n + 1, -k + 1)) for k in range(lags)]
    betas = _solve(cov_mm, cov_fm)
    explained = sum(b * c for b, c in zip(betas, cov_fm, strict=True))
    return tuple(betas), variance - explained


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve a x = b for a symmetric positive definite `a` (Cholesky)."""
    n = len(b)
    low = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            total = a[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
            low[i][j] = math.sqrt(total) if i == j else total / low[j][j]
    y = [0.0] * n
    for i in range(n):
        y[i] = (b[i] - sum(low[i][k] * y[k] for k in range(i))) / low[i][i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (y[i] - sum(low[k][i] * x[k] for k in range(i + 1, n))) / low[i][i]
    return x


def minute_moves(prints: Mapping[int, float], now: int, lags: int) -> list[float] | None:
    """BTC's move over the minute to each of the last `lags` seconds, read off the feed's
    one-second changes: M(t) = 60 x (F(t) - F(t - 1)). None if any is missing."""
    moves = []
    for k in range(lags):
        a, b = prints.get(now - k - 1), prints.get(now - k)
        if a is None or b is None:
            return None
        moves.append(AVERAGE_PRINTS * (b - a))
    return moves


def prob_up(
    end: int,
    now: int,
    price_now: float,
    price_to_beat: float,
    sigma: float,
    prints: Mapping[int, float] | None = None,
    lags: int = 1,
    df: float | None = None,
) -> float:
    """The chance the window ending at `end` settles Up, as seen at second `now`.

    `price_now` is the feed at `now`, and `prints` the feed so far (unix second -> price).
    `sigma` is BRTI's volatility per square-root second (see `Model.combine`). `lags` is how
    many of the feed's latest one-second changes to use; with any missing it uses none.
    `df` gives Student-t tails with that many degrees of freedom (more than 2), scaled to the
    same standard deviation. None means normal.
    """
    prints = prints or {}
    h = end - 1 - now
    if h <= 0:
        final = prints.get(end - 1, price_now)
        return 1.0 if final >= price_to_beat else 0.0
    moves = minute_moves(prints, now, lags) if lags else []
    if moves is None:
        moves = []
    betas, variance = forecast_terms(h, len(moves))
    mean = price_now + sum(b * m for b, m in zip(betas, moves, strict=True))
    sd = sigma * math.sqrt(variance)
    if sd == 0:
        return 1.0 if mean >= price_to_beat else 0.0
    z = (mean - price_to_beat) / sd
    if df is None:
        return _NORMAL.cdf(z)
    return t_cdf(z * math.sqrt(df / (df - 2)), df)


def min_changes(lookback: int, step: int = 60) -> int:
    """How many changes a volatility over `lookback` needs: half its minutes, and at least 10."""
    return max(MIN_CHANGES, math.ceil(lookback // step * MIN_COVERAGE))


def realized_sigma(
    prints: Mapping[int, float], now: int, lookback: int = 7200, step: int = 60
) -> float | None:
    """The feed's volatility in dollars per square-root second, from its changes between whole
    minutes (UTC) over the last `lookback` seconds. None without enough of them.

    This is the feed's, which averages BRTI and so moves less: `Model.combine` converts it."""
    mark = now - now % step
    changes = []
    for k in range(lookback // step):
        later, earlier = prints.get(mark - k * step), prints.get(mark - (k + 1) * step)
        if later is not None and earlier is not None:
            changes.append(later - earlier)
    if len(changes) < min_changes(lookback, step):
        return None
    return math.sqrt(sum(c * c for c in changes) / len(changes) / step)


# A minute's change in the feed has variance sigma^2 x forecast_terms(60, 0)[1] where BRTI's
# would have sigma^2 x 60: this converts the feed's measured volatility into BRTI's.
FEED_TO_BRTI = math.sqrt(60 / forecast_terms(60, 0)[1])


@dataclass(frozen=True)
class Model:
    """One way to turn the feed into P(Up): which volatility, how many of the feed's latest
    changes to read BTC's live price from, and how fat the tails are."""

    name: str
    lookbacks: tuple[int, ...] = (7200,)  # volatility: the mean variance over these lookbacks
    lags: int = AVERAGE_PRINTS
    df: float | None = None  # Student-t tails with these degrees of freedom; None = normal

    def combine(self, sigma_at: Callable[[int], float | None]) -> float | None:
        """BRTI's volatility for this model, given the feed's volatility for each lookback."""
        sigmas = [sigma_at(lookback) for lookback in self.lookbacks]
        if any(s is None for s in sigmas):
            return None
        return FEED_TO_BRTI * math.sqrt(sum(s * s for s in sigmas) / len(sigmas))

    def sigma(self, prints: Mapping[int, float], now: int) -> float | None:
        return self.combine(lambda lookback: realized_sigma(prints, now, lookback))

    def prob_up(
        self,
        end: int,
        now: int,
        price_now: float,
        price_to_beat: float,
        sigma: float,
        prints: Mapping[int, float] | None = None,
    ) -> float:
        return prob_up(end, now, price_now, price_to_beat, sigma, prints, self.lags, self.df)


MINUTES_30, HOURS_1, HOURS_2, HOURS_24 = 1800, 3600, 2 * 3600, 24 * 3600
MODELS = {
    m.name: m
    for m in [
        Model("lagged-mix", (HOURS_2, HOURS_24), lags=0),
        Model("slope-mix", (HOURS_2, HOURS_24), lags=1),
        Model("recover-30m", (MINUTES_30,)),  # added 2026-11-18, after the first report
        Model("recover-1h", (HOURS_1,)),  # likewise
        Model("recover-2h", (HOURS_2,)),
        Model("recover-mix", (HOURS_2, HOURS_24)),
        Model("recover-t5-mix", (HOURS_2, HOURS_24), df=5),
    ]
}
# Chosen 2026-11-18 by Brier score on the explore days (2026-10-19 to 11-07); 2nd of 5 on check
DEFAULT_MODEL = MODELS["recover-2h"]


def prob_up_live(
    end: int,
    feed_now: int,
    feed: Mapping[int, float],
    live_now: int,
    live: Mapping[int, float],
    bias: float,
    error: float,
    price_to_beat: float,
    sigma: float,
) -> float:
    """The chance the window ending at `end` settles Up, from BTC's live price.

    `live` maps second -> the exchanges' estimate of BRTI (before adding `bias`), up to
    `live_now`; `feed` is Polymarket's feed up to `feed_now`. The settlement is the mean of
    BRTI over seconds end-60 .. end-1:
    - seconds the feed already covers come from its exact sums (60 x F(t) is the sum of the
      60 seconds to t), using our estimates for as few seconds as possible;
    - seconds after that but already past come from our estimates;
    - seconds still to come are our latest estimate plus a random walk.
    `error` is how far off a corrected estimate tends to be (see `Nowcast`). It's counted as
    if every estimate used were off by it the same way, which is the cautious choice.
    """
    first, last = end - AVERAGE_PRINTS, end - 1
    if feed_now >= last and last in feed:
        return 1.0 if feed[last] >= price_to_beat else 0.0
    here = live[live_now] + bias

    def at(second: int) -> float:
        value = live.get(second)
        return here if value is None else value + bias

    known, estimated, covered = 0.0, 0, first - 1
    if feed_now >= first and feed_now in feed:
        before = range(feed_now - AVERAGE_PRINTS + 1, first)  # in the feed's sum, not ours
        inside = range(first, feed_now + 1)
        if len(before) < len(inside):
            known = AVERAGE_PRINTS * feed[feed_now] - sum(at(s) for s in before)
            estimated = len(before)
        else:
            known = sum(at(s) for s in inside)
            estimated = len(inside)
        covered = feed_now
    for second in range(covered + 1, min(live_now, last) + 1):
        known += at(second)
        estimated += 1
    ahead = [s - live_now for s in range(max(live_now + 1, first), last + 1)]
    n = len(ahead)
    mean = (known + n * here) / AVERAGE_PRINTS
    pair_sum = sum(d * (2 * (n - 1 - k) + 1) for k, d in enumerate(ahead))  # ahead is sorted
    variance = sigma**2 * pair_sum / AVERAGE_PRINTS**2
    variance += (error * (estimated + n) / AVERAGE_PRINTS) ** 2
    if variance <= 0:
        return 1.0 if mean >= price_to_beat else 0.0
    return _NORMAL.cdf((mean - price_to_beat) / math.sqrt(variance))


# Student-t distribution, from the regularized incomplete beta function (Numerical Recipes'
# continued fraction), so we don't need scipy for one function.


def _beta_fraction(a: float, b: float, x: float) -> float:
    tiny, eps = 1e-300, 3e-14
    c, d = 1.0, 1.0 - (a + b) * x / (a + 1)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        for aa in (
            m * (b - m) * x / ((a - 1 + 2 * m) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 1 + 2 * m)),
        ):
            d = 1.0 + aa * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + aa / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1.0) < eps:
            break
    return h


def beta_inc(a: float, b: float, x: float) -> float:
    """The regularized incomplete beta function I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x)
        + b * math.log1p(-x)
    )
    if x < (a + 1) / (a + b + 2):
        return front * _beta_fraction(a, b, x) / a
    return 1.0 - front * _beta_fraction(b, a, 1 - x) / b


def t_cdf(t: float, df: float) -> float:
    """P(T <= t) for Student's t with `df` degrees of freedom."""
    tail = 0.5 * beta_inc(df / 2, 0.5, df / (df + t * t))
    return 1.0 - tail if t > 0 else tail


@dataclass(frozen=True)
class Edge:
    """What buying one contract at the current best price is worth, after the taker fee."""

    side: str  # "up" or "down"
    price: float  # what one contract costs
    fair: float  # the model's chance this side wins
    fee: float
    edge: float  # fair - price - fee: expected profit per contract, in dollars


def taker_edges(
    p_up: float, best_bid: float | None, best_ask: float | None, theta: float = DEFAULT_THETA
) -> list[Edge]:
    """Buying Up at the best Yes ask, and buying Down at 1 - the best Yes bid."""
    edges = []
    if best_ask is not None:
        fee = taker_fee(best_ask, theta=theta)
        edges.append(Edge("up", best_ask, p_up, fee, p_up - best_ask - fee))
    if best_bid is not None:
        price = 1.0 - best_bid
        fee = taker_fee(price, theta=theta)
        edges.append(Edge("down", price, 1.0 - p_up, fee, (1.0 - p_up) - price - fee))
    return edges
