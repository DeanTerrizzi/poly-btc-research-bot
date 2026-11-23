"""The trading rule: when to buy a side, given the model's chance and the market's prices.

One rule, used everywhere a trade is decided: the history and recorded-day backtests
(`calibrate.trades`) and the paper trader (`paper.py`). That's what makes paper results
comparable with the backtests.

Buy the side whose expected profit per contract after the taker fee,

    chance it wins - price - fee,

is largest, if it beats `threshold`. Up costs the best Up ask; Down costs 1 - the best Up
bid. Hold to settlement: a winning contract pays $1.

A second rule, `decide_late`, needs no model: buy the side the market is nearly sure of when
it's offered at 99c in a window's last seconds. Prices stop at 99c, so a favourite whose real
chance is higher can't cost more. On a month of Polymarket's trade tape (tape.py), a 99c
favourite in the last 30 s won 99.66% of 9,501 windows, against 99.1% to break even after the
fee. The recorder's live asks (`tape.recorded_asks`) and the paper account `paper-late` test
whether it can be bought there, with this same function.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from polybtc.fees import split_fee, taker_fee


@dataclass(frozen=True)
class Rules:
    threshold: float = 0.05  # dollars of edge per contract, after the fee
    contracts: float = 1.0  # bought per trade
    min_left: int = 0  # seconds: no new trade closer to the end than this


@dataclass(frozen=True)
class LateRules:
    min_price: float = 0.99  # buy the favourite only when it's offered at this price ...
    max_price: float = 0.99  # ... up to this one
    max_left: int = 45  # seconds: only this late in a window (the tape: 99c pays from ~45 s)
    min_left: int = 2  # and not so late that the order can't arrive
    contracts: float = 10.0
    chance: float = 0.9966  # how often a 99c favourite in the last 30 s won (trade tape, 30 days)
    order_size: float | None = 5  # contracts an order: up to 5 at 99c pay no fee (rounding)
    stop: float | None = 0.80  # sell if the favourite's bid falls to this before the end


LATE_RULES = LateRules()


@dataclass(frozen=True)
class Decision:
    side: str  # "up" or "down"
    price: float  # per contract
    fee: float  # per contract
    chance: float  # the model's chance this side wins
    edge: float  # chance - price - fee


def decide(
    p_up: float,
    up_price: float | None,
    down_price: float | None,
    theta: float,
    rules: Rules,
    seconds_left: float | None = None,
) -> Decision | None:
    """The side to buy now, or None. `up_price` is the best Up ask and `down_price` is
    1 - the best Up bid; a price outside 0-1 (or missing) can't be bought."""
    return decide_sides({"up": p_up, "down": 1 - p_up}, up_price, down_price, theta, rules,
                        seconds_left)


def decide_sides(
    chances: Mapping[str, float | None],
    up_price: float | None,
    down_price: float | None,
    theta: float,
    rules: Rules,
    seconds_left: float | None = None,
) -> Decision | None:
    """`decide` with a separate chance for each side, for fair values that aren't one number:
    say, what buyers elsewhere pay for Up and for Down."""
    if seconds_left is not None and seconds_left < rules.min_left:
        return None
    best = None
    for side, price in (("up", up_price), ("down", down_price)):
        chance = chances.get(side)
        if price is None or chance is None or not 0 < price < 1:
            continue
        fee = taker_fee(price, theta=theta)
        edge = chance - price - fee
        if edge > rules.threshold and (best is None or edge > best.edge):
            best = Decision(side, price, fee, chance, edge)
    return best


def decide_late(up_bid: float | None, up_ask: float | None, theta: float, rules: LateRules,
                seconds_left: float | None) -> Decision | None:
    """Buy the favourite now? Only in the last `max_left` seconds, only at its ask between
    `min_price` and `max_price`, and only when the other side of the book agrees which side
    is the favourite (an empty book, bid 1c and ask 99c, says nothing)."""
    if seconds_left is None or not rules.min_left <= seconds_left <= rules.max_left:
        return None
    offers = []
    if up_ask is not None and up_bid is not None and up_bid >= 0.5:
        offers.append(("up", up_ask))
    if up_bid is not None and up_ask is not None and up_ask <= 0.5:
        offers.append(("down", round(1 - up_bid, 6)))
    for side, price in offers:
        if rules.min_price - 1e-9 <= price <= rules.max_price + 1e-9 and price < 1:
            fee = split_fee(price, rules.contracts, theta, rules.order_size) / rules.contracts
            return Decision(side, price, fee, rules.chance, rules.chance - price - fee)
    return None


def late_exit(side: str, up_bid: float | None, up_ask: float | None,
              rules: LateRules) -> float | None:
    """Sell a late favourite now? If its bid has fallen to the stop (Up's bid, or for Down,
    1 - Up's ask), the price to sell at; else None. On a month of the trade tape an 80c stop
    kept the late favourite's average and took away its rare $1 losses (scalp.py)."""
    if rules.stop is None:
        return None
    bid = up_bid if side == "up" else (None if up_ask is None else round(1 - up_ask, 6))
    if bid is None or bid > rules.stop + 1e-9:
        return None
    return bid


# The 15-minute snap-back: BTC tends to come back after a big move (btc.py, two years of
# Coinbase's candles settled like the windows: after the 15 minutes before a window moved 2+
# standard deviations, the window went the other way 55% of the time after a drop and 52.75%
# after a rise, on both halves of the two years).


@dataclass(frozen=True)
class SnapRules:
    min_move: float = 2.0  # standard deviations the 15 minutes before the window must move
    chance_up: float = 0.55  # how often Up won after a drop that big (two years)
    chance_down: float = 0.5275  # how often Down won after a rise that big
    threshold: float = 0.005  # dollars a contract the chance must beat the price plus fee by
    contracts: float = 10.0
    max_elapsed: int = 60  # seconds into the window: only at its start
    lookback: int = 86400  # seconds of the feed to measure its typical move from
    min_left: int = 0


SNAP_RULES = SnapRules()


def snap_move(prints: Mapping[int, float], start: int, lookback: int = 86400) -> float | None:
    """How far the official feed moved over the 15 minutes before a window opened, in standard
    deviations of a 15-minute move (measured from its one-minute changes over `lookback`).
    F(start - 1) is the window's price to beat; F(start - 901), the one 15 minutes before."""
    from polybtc.fairvalue import realized_sigma

    now, before = prints.get(start - 1), prints.get(start - 901)
    if now is None or before is None:
        return None
    sigma = realized_sigma(prints, start - 1, lookback)
    if not sigma:
        return None
    return (now - before) / (sigma * 900 ** 0.5)


def decide_snap(move: float | None, up_bid: float | None, up_ask: float | None, theta: float,
                rules: SnapRules, elapsed: float) -> Decision | None:
    """Buy against a big move at a 15-minute window's start: Up after a drop of `min_move` or
    more, Down after a rise, if its two-year win rate beats the price plus fee by `threshold`
    (`decide_sides`, the same rule as the other accounts)."""
    if move is None or elapsed > rules.max_elapsed or abs(move) < rules.min_move:
        return None
    if move < 0:
        chances = {"up": rules.chance_up, "down": None}
    else:
        chances = {"up": None, "down": rules.chance_down}
    down_price = None if up_bid is None else round(1 - up_bid, 6)
    return decide_sides(chances, up_ask, down_price, theta,
                        Rules(rules.threshold, rules.contracts, 0))
