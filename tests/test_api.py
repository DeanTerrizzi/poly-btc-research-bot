import httpx
import pytest
from samples import BOOK, INDEX, MARKET_NOT_STARTED, MARKET_OPEN, MARKET_RESOLVED

from polybtc.api import ApiError, PublicClient, parse_book, parse_index, parse_market


def test_open_market():
    m = parse_market(MARKET_OPEN)
    assert m.slug == "cpc-btc-updown-5m-2026-11-18-0505z"
    assert m.horizon == "5m"
    assert m.end - m.start == 300
    assert m.price_to_beat == 64328.84
    assert m.fee_coefficient == 0.095
    assert not m.resolved and m.outcome is None


def test_resolved_market_settles_down():
    m = parse_market(MARKET_RESOLVED)
    assert m.resolved
    assert m.outcome == "down"  # 64,358.26 < 64,363.38


def test_up_wins_a_tie():
    data = {"market": {**MARKET_RESOLVED["market"]}}
    terms = data["market"]["assetPriceTerms"] = {**MARKET_RESOLVED["market"]["assetPriceTerms"]}
    terms["settlementPrice"] = terms["priceToBeat"]
    assert parse_market(data).outcome == "up"


def test_market_before_its_window_has_no_price_to_beat():
    assert parse_market(MARKET_NOT_STARTED).price_to_beat is None


def test_book_best_prices():
    b = parse_book(BOOK)
    assert b.best_bid == 0.32 and b.best_ask == 0.33
    assert b.asks[0].qty == 4.0
    assert b.is_open


def test_empty_book_side():
    data = {"marketData": {**BOOK["marketData"], "offers": []}}
    assert parse_book(data).best_ask is None


def test_index_prints():
    prints = parse_index(INDEX)
    assert [p.price for p in prints] == [64343.37, 64343.68]
    assert prints[1].ticks == 0


def test_unreadable_market_raises():
    with pytest.raises(ApiError):
        parse_market({"market": {"slug": "x"}})


def test_client_retries_a_rate_limit():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=BOOK)

    http = httpx.Client(base_url="https://example.test", transport=httpx.MockTransport(handler))
    client = PublicClient(http=http, sleep=lambda s: None)
    assert client.book("cpc-btc-updown-5m-2026-11-18-0505z").best_bid == 0.32
    assert len(calls) == 2


def test_client_raises_on_not_found():
    http = httpx.Client(base_url="https://example.test",
                        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="no")))
    with pytest.raises(ApiError):
        PublicClient(http=http).market("nope")
