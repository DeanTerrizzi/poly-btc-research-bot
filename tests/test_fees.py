import pytest

from polybtc.fees import charged_fee, taker_fee, taker_theta


@pytest.mark.parametrize(
    ("price", "expected"),
    # The worked examples in https://docs.polymarket.us/fees.md (tier 4, 100 contracts)
    [(0.10, 0.63), (0.50, 1.74), (0.30, 1.46), (0.90, 0.63)],
)
def test_matches_polymarkets_examples(price, expected):
    assert charged_fee(price, 100, theta=0.0695) == expected


def test_fee_is_largest_at_fifty_cents():
    assert taker_fee(0.50) == pytest.approx(0.095 * 0.25)
    assert taker_fee(0.50) > taker_fee(0.30) > taker_fee(0.05)


def test_tiers():
    assert taker_theta(0) == 0.095
    assert taker_theta(10_000) == 0.085
    assert taker_theta(249_999) == 0.075
    assert taker_theta(5_000_000) == 0.0695


def test_rounding_is_to_the_cent_half_to_even():
    assert charged_fee(0.5, 2) == 0.05  # 0.0475
    assert charged_fee(0.5, 1, theta=0.1) == 0.02  # exactly 0.025: down to the even cent
    assert charged_fee(0.5, 3, theta=0.1) == 0.08  # exactly 0.075: up to the even cent
