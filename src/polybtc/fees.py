"""Polymarket US trading fees (https://docs.polymarket.us/fees.md, effective 2026-11-14).

A taker (an order that fills right away against resting orders) pays
    theta x contracts x price x (1 - price)
so fees are largest at 50 cents and shrink toward 1 and 99 cents. Theta depends on the last
30 days' taker volume. Makers (resting orders that get filled) pay nothing at our volume.
Each market also reports its theta as `feeCoefficient`.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

# (30-day taker volume below this many dollars, theta)
TAKER_TIERS = [(10_000, 0.095), (50_000, 0.085), (250_000, 0.075), (float("inf"), 0.0695)]
NEW_ACCOUNT_THETA = 0.0695  # an account's first 7 days, whatever its volume
DEFAULT_THETA = TAKER_TIERS[0][1]


def taker_theta(volume_30d: float) -> float:
    for below, theta in TAKER_TIERS:
        if volume_30d < below:
            return theta
    return TAKER_TIERS[-1][1]


def taker_fee(price: float, contracts: float = 1.0, theta: float = DEFAULT_THETA) -> float:
    """The exact fee in dollars, before rounding. Use it to judge a trade's edge."""
    return theta * contracts * price * (1.0 - price)


def charged_fee(price: float, contracts: float, theta: float = DEFAULT_THETA) -> float:
    """The fee actually charged on one fill: rounded to the cent, half to even."""
    exact = Decimal(str(theta)) * Decimal(str(contracts)) * Decimal(str(price))
    exact *= Decimal(1) - Decimal(str(price))
    return float(exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


def split_fee(price: float, contracts: float, theta: float = DEFAULT_THETA,
              order_size: float | None = None) -> float:
    """The fee charged on `contracts` bought in orders of at most `order_size`, each order
    rounded on its own. Near the ends it can be nothing: at 99c an order of up to 5 contracts
    rounds to $0.00, where one of 10 is charged a cent."""
    if not order_size or contracts <= order_size:
        return charged_fee(price, contracts, theta)
    full, rest = divmod(contracts, order_size)
    fee = charged_fee(price, order_size, theta) * int(full)
    return fee + (charged_fee(price, rest, theta) if rest > 1e-9 else 0.0)
