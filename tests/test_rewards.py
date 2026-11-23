import json
from datetime import UTC, datetime

import pytest

from polybtc import rewards
from polybtc.api import Book, Level
from polybtc.making import REWARD_MAKER_RULES, desired_quotes
from polybtc.rewards import Program, RewardAccount, reward_share

PROGRAMS = {"programs": [{
    "marketSlug": "cpc-btc-updown-1d-2026-11-18-2200z",
    "timePeriods": [{"programId": "crypto_btc_updown_1d_20261110",
                     "programType": "liquidityProgram", "start": "2026-11-10T16:00:00Z",
                     "rewardPool": 400, "status": "active", "discountFactor": 0.3,
                     "targetSize": 10000, "period": "daily_event", "maxSpread": 0.03}],
    "instrumentState": "INSTRUMENT_STATE_OPEN", "eventStartTime": "2026-11-18 22:00:00+00"}],
    "nextPageToken": ""}
# The daily window's book on 2026-11-19 at 03:06 UTC
BIDS = [(0.57, 354.0), (0.56, 2605.0), (0.55, 13392.0), (0.54, 2814.0)]
ASKS = [(0.58, 289.0), (0.59, 654.0), (0.60, 10460.0), (0.61, 112.5)]


def book(slug="d", bids=BIDS, asks=ASKS):
    return Book(slug, tuple(Level(p, q) for p, q in bids), tuple(Level(p, q) for p, q in asks),
                "MARKET_STATE_OPEN", None)


def test_the_docs_discount_example():
    # 1,000 contracts at each of four prices, discount 0.3: 1,000 + 300 + 90 + 27 = 1,417
    others = [(0.49, 1000.0), (0.48, 1000.0), (0.47, 1000.0)]
    asks = [(0.51, 5000.0)]
    best = reward_share(others, asks, 4000, None, 0.3, {"bid": (0.50, 1000.0)})
    assert best["bid"] == pytest.approx(1000 / 1417)  # about 70.6%
    back = reward_share([(0.50, 1000.0)] + others[:2], asks, 4000, None, 0.3,
                        {"bid": (0.47, 1000.0)})
    assert back["bid"] == pytest.approx(27 / 1417)  # about 1.9%


def test_the_docs_max_spread_example():
    # target 1,000 and a 3.5c max spread: bids reach it at 49c, asks at 51c -> pays
    ok = reward_share([(0.49, 1000.0)], [(0.51, 1000.0)], 1000, 0.035, 0.3)
    assert ok["qualifies"] and ok["reached"] == {"bid": 0.49, "ask": 0.51}
    # asks only reach it at 57c: the midpoint is 53c, each side 4c away -> nobody is paid
    wide = reward_share([(0.49, 1000.0)], [(0.51, 400.0), (0.57, 600.0)], 1000, 0.035, 0.3)
    assert not wide["qualifies"] and wide["reached"]["ask"] == 0.57
    # a side short of the target pays nobody either
    assert not reward_share([(0.49, 900.0)], [(0.51, 1000.0)], 1000, 0.035, 0.3)["qualifies"]
    # without a max spread, each side scores on its own
    assert reward_share([(0.49, 900.0)], [], 1000, None, 0.3, {"bid": (0.49, 50.0)})["bid"] > 0


def test_orders_past_the_target_score_nothing():
    # the target is reached at 56c, so an order of ours at 55c is past it
    s = reward_share([(0.57, 400.0), (0.56, 700.0)], [(0.58, 2000.0)], 1000, None, 0.3,
                     {"bid": (0.55, 500.0)})
    assert s["bid"] == 0.0
    # joining at the best, behind 400: ours is reached first, and scores fully
    s = reward_share([(0.57, 400.0), (0.56, 700.0)], [(0.58, 2000.0)], 1000, None, 0.3,
                     {"bid": (0.57, 500.0)})
    assert s["bid"] == pytest.approx(500 / (400 + 500 + 0.3 * 700))


def test_the_real_book_and_the_programs():
    program, = rewards.parse_programs(PROGRAMS)
    assert (program.pool, program.target, program.max_spread, program.discount) == \
        (400.0, 10000.0, 0.03, 0.3)
    s = reward_share(BIDS, ASKS, program.target, program.max_spread, program.discount,
                     {"bid": (0.57, 1000.0), "ask": (0.58, 1000.0)})
    # bids reach 10,000 at 55c and asks at 60c: 2.5c each from 57.5c, inside 3c
    assert s["qualifies"] and s["reached"] == {"bid": 0.55, "ask": 0.60}
    assert s["bid"] == pytest.approx(1000 / (1354 + 0.3 * 2605 + 0.09 * 13392))
    assert s["ask"] == pytest.approx(1000 / (1289 + 0.3 * 654 + 0.09 * 10460))


def test_the_daily_window_runs_5pm_to_5pm_new_york():
    winter = datetime(2026, 11, 19, 3, 6, tzinfo=UTC).timestamp()
    start = rewards.daily_start(winter)
    assert rewards.daily_slug(start) == "cpc-btc-updown-1d-2026-11-18-2200z"
    assert rewards.daily_end(start) - start == 86400
    summer = datetime(2026, 7, 1, 21, 0, tzinfo=UTC).timestamp()
    assert rewards.daily_slug(rewards.daily_start(summer)) == "cpc-btc-updown-1d-2026-07-01-2100z"
    assert rewards.start_of_daily("cpc-btc-updown-1d-2026-11-18-2200z") == start
    assert rewards.start_of_daily("cpc-btc-updown-5m-2026-11-18-2200z") is None


def test_the_reward_maker_joins_the_best_prices():
    q = desired_quotes(None, book(), 0.0, 3600, REWARD_MAKER_RULES)
    assert [(x.side, x.price, x.size) for x in q] == [("bid", 0.57, 1000.0), ("ask", 0.58, 1000.0)]
    # holding 2,500 Up: only 500 more may be bought
    q = desired_quotes(None, book(), 2500.0, 3600, REWARD_MAKER_RULES)
    assert q[0].size == 500 and q[1].size == 1000
    assert desired_quotes(None, book(), 0.0, 1000, REWARD_MAKER_RULES) == []  # last half hour
    assert desired_quotes(None, book(bids=[(0.95, 10.0)], asks=[(0.96, 10.0)]), 0.0, 3600,
                          REWARD_MAKER_RULES) == []  # near-certain: outside the band


def test_the_reward_account_earns_fills_saves_and_settles(tmp_path):
    program = Program("d", 400.0, 10000.0, 0.03, 0.3)
    account = RewardAccount(tmp_path / "paper-rewards")
    t0 = 1_795_000_000.0
    end = int(t0) + 7200
    account.quote(t0, "d", "1d", end, None, book())
    first = account.accrue(t0, "d", book(), program)
    assert first["bid"] == 0 and first["ask"] == 0  # the orders haven't reached the exchange
    for k in range(1, 62):
        account.quote(t0 + k, "d", "1d", end, None, book())
        s = account.accrue(t0 + k, "d", book(), program)
    per_second = 400 / 86400 * (s["bid"] + s["ask"]) / 2
    assert s["qualifies"] and s["dollars"] == pytest.approx(per_second, rel=1e-3)
    assert account.earned["d"] == pytest.approx(61 * per_second, rel=1e-3)
    saved = [json.loads(line) for line in (tmp_path / "paper-rewards" / "trades.jsonl")
             .read_text().splitlines()]
    assert saved[0]["type"] == "reward" and saved[0]["seconds"] == 61
    # a seller sells 500 at 57c: 354 were ahead of us, so 146 reach our bid
    account.on_trades([{"t": t0 + 62, "slug": "d", "price": 0.57, "qty": 500.0, "time": "x",
                        "taker_side": "ORDER_SIDE_SELL"}])
    assert account.windows["d"].position == pytest.approx(146)
    again = RewardAccount(tmp_path / "paper-rewards")  # after a restart: the saved minute
    assert again.earned["d"] == pytest.approx(60 * per_second, rel=1e-3)  # (its first second
    # earned nothing), not the second since
    assert again.windows["d"].position == pytest.approx(146)
    row = account.settle("d", "up", end + 60)
    # under $1 earned: not paid, so the window made only its trade
    assert row["rewards"] == 0 and row["pnl"] == pytest.approx(146 * (1 - 0.57))
    assert row["seconds"] == 62 and row["earned"] == pytest.approx(62 * per_second, rel=0.05)
    s = account.summary()
    assert s["rewards"] == 0 and s["windows"] == 1 and s["seconds"] == 62


def test_a_skipped_second_is_still_credited():
    program = Program("d", 400.0, 10000.0, 0.03, 0.3)
    account = RewardAccount(None)
    t0 = 1_795_000_000.0
    for t in (t0, t0 + 1, t0 + 2, t0 + 4, t0 + 30):  # t0 + 3 skipped; then a long gap
        account.quote(t, "d", "1d", int(t0) + 7200, None, book())
        s = account.accrue(t, "d", book(), program)
    each = 400 / 86400 * (s["bid"] + s["ask"]) / 2
    # t0 earned nothing (orders not yet live); t0+1, t0+2: 1 s each; t0+4: 2 s; t0+30: 5 s at most
    assert account.earned["d"] == pytest.approx(each * (1 + 1 + 2 + 5), rel=1e-3)
    assert account.counted["d"][0] == 1 + 1 + 1 + 2 + 5


def test_rewards_count_once_they_reach_a_dollar(tmp_path):
    program = Program("d", 86400.0, 10000.0, 0.03, 0.3)  # $1 a second, to keep it short
    account = RewardAccount(None)
    t0 = 1_795_000_000.0
    for k in range(5):
        account.quote(t0 + k, "d", "1d", int(t0) + 7200, None, book())
        account.accrue(t0 + k, "d", book(), program)
    row = account.settle("d", "down", t0 + 7300)
    assert row["rewards"] > 1 and row["pnl"] == row["rewards"] and row["volume"] == 0
    s = account.summary()
    assert s["rewards"] == pytest.approx(row["rewards"], abs=0.01) and s["trading"] == 0
