from datetime import UTC, datetime

from polybtc.windows import Window, window_at


def unix(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp())


def test_five_minute_window_and_slug():
    w = window_at("5m", unix("2026-11-18T05:08:23"))
    assert w.start == unix("2026-11-18T05:05:00")
    assert w.end == unix("2026-11-18T05:10:00")
    assert w.slug == "cpc-btc-updown-5m-2026-11-18-0505z"


def test_fifteen_minute_window_and_slug():
    w = window_at("15m", unix("2026-11-18T05:08:23"))
    assert w.start == unix("2026-11-18T05:00:00")
    assert w.slug == "cpc-btc-updown-15m-2026-11-18-0500z"


def test_a_window_starts_exactly_on_its_boundary():
    assert window_at("5m", unix("2026-11-18T05:10:00")).slug.endswith("-0510z")


def test_seconds_left_and_next():
    w = Window("5m", unix("2026-11-18T23:55:00"))
    assert w.seconds_left(w.start + 100) == 200
    assert w.seconds_left(w.end + 5) == 0
    assert w.next().slug == "cpc-btc-updown-5m-2026-11-19-0000z"


def test_hourly_window_slug():
    w = window_at("1h", unix("2026-11-18T08:59:59"))
    assert w.slug == "cpc-btc-updown-1h-2026-11-18-0800z" and w.end - w.start == 3600
