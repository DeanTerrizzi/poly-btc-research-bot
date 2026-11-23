from datetime import UTC, date, datetime

import httpx

from polybtc.api import IndexPrint, WindowMarket
from polybtc.history import (
    day_start,
    fetch_index_day,
    fetch_kalshi_day,
    load_index,
    load_kind,
    load_windows,
    update,
    windows_of,
)
from polybtc.kalshi import KalshiMarket

DAY = date(2026, 11, 15)


class FakeHistory:
    """Polymarket US's history: the index exists from `index_from`, markets from `markets_from`."""

    def __init__(self, index_from=0, markets_from=0, fail_prices=False):
        self.index_from = index_from
        self.markets_from = markets_from
        self.fail_prices = fail_prices
        self.calls = []

    def index(self, start, end=0):
        self.calls.append(("index", start, end))
        # Like the API, round a past `to` up to 10 s
        end = end + (-end % 10)
        return [IndexPrint(t, 60_000.0 + t % 1000, 60)
                for t in range(max(start, self.index_from), end + 1)]

    def markets(self, slugs):
        self.calls.append(("markets", len(slugs)))
        out = []
        for slug in slugs:
            horizon = slug.split("-")[3]
            start = int(datetime.strptime(slug[-16:], "%Y-%m-%d-%H%Mz")
                        .replace(tzinfo=UTC).timestamp())
            if start < self.markets_from:
                continue
            length = {"5m": 300, "15m": 900, "1h": 3600}[horizon]
            out.append(WindowMarket(slug, horizon, start, start + length, 100.0, 101.0,
                                    "MARKET_STATUS_RESOLVED", 0.095, 0.01, 0.01))
        return out

    def price_history(self, slug, start, end):
        if self.fail_prices:
            raise httpx.ConnectError("offline")
        return [(start, 0.5, 0.51), (start + 60, 0.6, 0.41)]


def test_a_day_has_288_five_minute_and_96_fifteen_minute_windows():
    ws = windows_of(DAY)
    assert sum(w.horizon == "5m" for w in ws) == 288
    assert sum(w.horizon == "15m" for w in ws) == 96
    assert ws[0].slug == "cpc-btc-updown-5m-2026-11-15-0000z"


def test_index_day_is_complete_and_never_spills_into_the_next():
    prints = fetch_index_day(FakeHistory(), DAY)
    assert [p.ts for p in prints] == list(range(day_start(DAY), day_start(DAY) + 86400))


def test_update_downloads_missing_days_and_skips_ones_it_has(tmp_path):
    client = FakeHistory()
    said = []
    assert update(client, tmp_path, date(2026, 11, 17), days=2, say=said.append) == 2
    assert len(load_index(tmp_path, date(2026, 11, 15))) == 86400
    windows = load_windows(tmp_path, date(2026, 11, 16))
    assert len(windows) == 384
    assert windows[0]["outcome"] == "up"
    assert windows[0]["prices"][1] == [windows[0]["start"] + 60, 0.6, 0.41]
    batches = [n for kind, n, *_ in client.calls if kind == "markets"]
    # 384 5m and 15m windows a day, 100 slugs a request; then the day's 24 hourly windows
    assert batches == [100, 100, 100, 84, 24] * 2
    assert len(load_kind(tmp_path, "hourly", date(2026, 11, 16))) == 24
    client.calls.clear()
    assert update(client, tmp_path, date(2026, 11, 17), days=2, say=said.append) == 0
    assert client.calls == []  # nothing fetched twice


def test_days_older_than_polymarket_keeps_are_not_written(tmp_path):
    client = FakeHistory(index_from=day_start(DAY) + 86400, markets_from=day_start(DAY) + 86400)
    update(client, tmp_path, date(2026, 11, 17), days=2, say=lambda s: None)
    assert load_index(tmp_path, DAY) == {} and load_windows(tmp_path, DAY) == []
    assert load_windows(tmp_path, date(2026, 11, 16))


def test_a_failed_day_leaves_no_file_so_the_next_run_retries(tmp_path):
    said = []
    assert update(FakeHistory(fail_prices=True), tmp_path, date(2026, 11, 17), days=2,
                  say=said.append) == 0
    assert not (tmp_path / "history" / "windows").exists()
    assert sum("failed, will retry" in s for s in said) == 2  # both days tried, neither kept
    assert update(FakeHistory(), tmp_path, date(2026, 11, 17), days=2, say=said.append) == 2


class FakeKalshi:
    def markets(self, start, end, status="settled"):
        ds = day_start(DAY)
        return [KalshiMarket(f"K-{t}", t, t + 900, 100.0, 101.0, "yes", None, None)
                for t in range(ds - 900, ds + 86400, 900)]  # one from the day before, too

    def candles(self, market):
        return [(market.start + 60, 0.48, 0.5, 10.0)]


def test_kalshi_day_keeps_only_markets_that_started_that_day():
    rows = fetch_kalshi_day(FakeKalshi(), DAY)
    assert len(rows) == 96 and rows[0]["start"] == day_start(DAY)
    assert rows[0]["outcome"] == "up" and rows[0]["candles"][0][1:] == [0.48, 0.5, 10.0]


def test_update_downloads_kalshi_when_given(tmp_path):
    update(FakeHistory(), tmp_path, date(2026, 11, 16), days=1, say=lambda s: None,
           kalshi=FakeKalshi())
    assert len(load_kind(tmp_path, "kalshi", DAY)) == 96
