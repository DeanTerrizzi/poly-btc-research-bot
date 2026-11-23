import pytest

from polybtc.nowcast import DEFAULT_ERROR, MIN_CHECKS, Nowcast


def test_check_compares_the_feed_with_our_minute_average():
    nowcast = Nowcast()
    for s in range(100, 160):
        nowcast.add(s, 64_000.0 + s - 100)  # 64,000 .. 64,059
    feed = {159: 64_032.5}  # BRTI's real average ran $3 above ours (64,029.5)
    assert nowcast.check(feed, 159) == pytest.approx(3.0)
    assert nowcast.check(feed, 160) is None  # no feed value there
    assert nowcast.check({158: 1.0}, 158) is None  # our 60 seconds to 158 aren't complete


def test_bias_and_error_once_there_are_enough_checks():
    nowcast = Nowcast()
    assert not nowcast.ready and nowcast.bias == 0 and nowcast.error == DEFAULT_ERROR
    for s in range(0, 60 + MIN_CHECKS):
        nowcast.add(s, 64_000.0)
    feed = {s: 64_002.0 + (1 if s % 2 else -1) for s in range(59, 60 + MIN_CHECKS)}
    for s in feed:
        nowcast.check(feed, s)
    assert nowcast.ready
    assert nowcast.bias == pytest.approx(2.0, abs=0.01)
    assert nowcast.error == pytest.approx(1.0, abs=0.01)


def test_old_checks_drop_out():
    nowcast = Nowcast(window=200)
    for s in range(0, 400):
        nowcast.add(s, 0.0)
    for s in range(59, 400):
        nowcast.check({s: 5.0 if s < 200 else 1.0}, s)
    assert nowcast.bias == pytest.approx(1.0)  # only the last 200 seconds count


def test_a_short_gap_is_filled_with_the_last_estimate():
    nowcast = Nowcast()
    nowcast.add(10, 100.0)
    nowcast.add(13, 103.0)
    assert [nowcast.raw[s] for s in (10, 11, 12, 13)] == [100.0, 100.0, 100.0, 103.0]
    nowcast.add(100, 200.0)  # too long a gap: left empty
    assert 50 not in nowcast.raw
    assert nowcast.last == 100
