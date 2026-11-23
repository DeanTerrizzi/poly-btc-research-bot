import pytest

from polybtc.kalshi import best_pair, parse_book, parse_market, taker_fee


def test_parse_book_turns_no_bids_into_yes_asks():
    book = parse_book({"orderbook_fp": {
        "yes_dollars": [["0.3800", "100.00"], ["0.4000", "1978.46"], ["0.3900", "5"]],
        "no_dollars": [["0.5800", "10"], ["0.5900", "7597.37"]]}})
    assert (book.bid, book.bid_size) == (0.40, 1978.46)
    assert book.ask == pytest.approx(0.41) and book.ask_size == 7597.37
    empty = parse_book({"orderbook_fp": {"yes_dollars": [], "no_dollars": None}})
    assert empty.bid is None and empty.ask is None


def test_parse_market_reads_sizes_and_outcome():
    m = parse_market({"ticker": "K", "open_time": "2026-11-18T08:45:00Z",
                      "close_time": "2026-11-18T09:00:00Z", "floor_strike": 64652.02,
                      "result": "yes", "expiration_value": "64700.10",
                      "yes_bid_dollars": "0.55", "yes_ask_dollars": "0.56",
                      "yes_bid_size_fp": "4135.55", "yes_ask_size_fp": "3647.87"})
    assert m.end - m.start == 900 and m.outcome == "up"
    assert m.settle == 64700.10 and m.yes_ask_size == 3647.87


def test_best_pair_picks_the_cheaper_way_round():
    # Polymarket 0.40/0.42 for Up, Kalshi 0.47/0.48: Up on Polymarket + No on Kalshi
    pair = best_pair(0.40, 0.42, 0.095, 0.47, 0.48, 900, 800)
    assert pair["legs"] == "Polymarket Up + Kalshi No" and pair["size"] == 900
    expected = 0.42 + 0.095 * 0.42 * 0.58 + 0.53 + taker_fee(0.53)
    assert pair["cost"] == pytest.approx(expected)
    assert pair["profit"] == pytest.approx(1 - expected) and pair["profit"] > 0


def test_no_pair_when_prices_are_missing():
    assert best_pair(None, None, 0.095, 0.5, 0.51) is None


def test_downloads_retry_a_refused_read_but_the_recorder_doesnt():
    """A download waits and retries a 429; the recorder's once-a-second reads (attempts=1)
    give up at once, since waiting inside its step stalls everything else it records."""
    import httpx

    from polybtc.kalshi import BASE, KalshiClient

    def client(attempts):
        calls, waits = [], []

        def answer(request):
            calls.append(request.url.path)
            return httpx.Response(429 if len(calls) == 1 else 200, json={"ok": True})

        http = httpx.Client(base_url=BASE, transport=httpx.MockTransport(answer))
        return KalshiClient(http=http, sleep=waits.append, attempts=attempts), calls, waits

    patient, calls, waits = client(5)
    assert patient._get("/markets") == {"ok": True} and len(calls) == 2 and waits == [1.0]
    quick, calls, waits = client(1)
    with pytest.raises(httpx.HTTPStatusError):
        quick._get("/markets")
    assert len(calls) == 1 and waits == []
