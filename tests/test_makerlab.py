import json

import pytest

from polybtc import makerlab

START = 1_794_978_000  # 2026-11-18 05:00:00 UTC
SLUG = "cpc-btc-updown-5m-2026-11-18-0500z"


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def data(tmp_path):
    """One recorded 5m window: the model says 0.50 throughout, the book is 0.45 / 0.55, a
    seller sells 20 at 0.45 a minute in, and Down wins."""
    day = tmp_path / "2026-11-18"
    seconds = range(START, START + 300)
    write(day / "fair.jsonl", [{"t": t + 0.05, "5m": {"slug": SLUG, "live": 0.5, "feed": 0.5,
                                                      "bid": 0.45, "ask": 0.55}}
                               for t in seconds])
    write(day / "books.jsonl", [{"t": START + 0.05, "slug": SLUG, "h": "5m",
                                 "state": "MARKET_STATE_OPEN", "bids": [[0.45, 100]],
                                 "asks": [[0.55, 100]], "x": None}])
    write(day / "quotes.jsonl", [{"t": START + 0.05, "slug": SLUG, "h": "5m", "bid": 0.45,
                                  "ask": 0.55},
                                 {"t": START + 65.0, "slug": SLUG, "h": "5m", "bid": 0.40,
                                  "ask": 0.42}])
    write(day / "trades.jsonl", [{"t": START + 60.2, "slug": SLUG, "h": "5m", "price": 0.45,
                                  "qty": 20.0, "time": "a", "maker_side": "ORDER_SIDE_BUY",
                                  "maker_intent": "ORDER_INTENT_UNDEFINED",
                                  "taker_side": "ORDER_SIDE_SELL",
                                  "taker_intent": "ORDER_INTENT_SELL_LONG"}])
    write(day / "windows.jsonl", [{"slug": SLUG, "h": "5m", "start": START,
                                   "end": START + 300, "to_beat": 60_000.0,
                                   "settle": 59_990.0, "outcome": "down", "fee": 0.095}])
    return tmp_path


def test_the_real_makers_results_and_markouts(data):
    s = makerlab.analyze(data, say=lambda line: None)
    groups = {g["name"]: g for g in s["flow"]["groups"]}
    # the resting bid bought 20 Up at 0.45 and Down won: -0.45 a contract
    assert groups["all"]["contracts"] == 20 and groups["all"]["mean"] == pytest.approx(-0.45)
    assert groups["5m 120-300s left"]["n"] == 1
    # ten seconds later the midpoint was 0.41: the seller knew something
    assert s["flow"]["markouts"]["10"]["mean"] == pytest.approx(0.41 - 0.45)


def test_our_replayed_maker_is_filled_first_at_its_better_bid(data):
    s = makerlab.analyze(data, say=lambda line: None)
    default = s["replay"][0]
    assert default["name"].startswith("default")
    # fair 0.50: bid 0.49, ahead of the book's 0.45, so the seller's 20 would have hit us
    assert default["fills"] == 1 and default["volume"] == 10
    assert default["windows"]["n"] == 1
    assert default["windows"]["mean"] == pytest.approx(-4.90)
    assert default["edge"]["mean"] == pytest.approx(0.01)
    # 3c from fair: bid 0.47, still ahead of 0.45
    wide = next(r for r in s["replay"] if r["name"] == "3c from fair")
    assert wide["volume"] == 10 and wide["windows"]["mean"] == pytest.approx(-4.70)
    text = makerlab.render(s)
    assert "Too few to tell" in text and "default (1c, Kalshi for 15m)" in text


def test_no_streamed_days_says_how_to_get_them(tmp_path):
    s = makerlab.analyze(tmp_path, say=lambda line: None)
    assert s["flow"] is None and "API keys" in makerlab.render(s)


def test_who_moves_first(tmp_path):
    """The model moves first and Polymarket follows a second later: the peak is at k = +1."""
    import random

    random.seed(1)
    day = tmp_path / "2026-11-18"
    model, rows = [0.5], []
    for _ in range(299):
        model.append(min(0.9, max(0.1, model[-1] + random.gauss(0, 0.01))))
    for i, t in enumerate(range(START, START + 299)):
        pm = model[i - 1] if i else model[0]
        rows.append({"t": t + 0.05, "5m": {"slug": SLUG, "live": model[i], "feed": model[i],
                                           "bid": pm - 0.005, "ask": pm + 0.005}})
    write(day / "fair.jsonl", rows)
    write(day / "trades.jsonl", [{"t": START + 1.0, "slug": SLUG, "h": "5m", "price": 0.5,
                                  "qty": 1.0, "time": "a", "maker_side": "ORDER_SIDE_BUY",
                                  "taker_side": "ORDER_SIDE_SELL"}])
    s = makerlab.analyze(tmp_path, say=lambda line: None)
    row = s["lead_lag"]["5m"]["model"]
    lags = s["lead_lag"]["lags"]
    assert lags[row.index(max(row))] == 1 and max(row) > 0.95
    assert "Who moves first" in makerlab.render(s)


def test_every_trade_on_the_tape_with_true_sides_where_sent(tmp_path):
    """Three tape trades in one window, two of them sent by the stream: the true side where
    the stream sent one, the tape's guess where it didn't, and how still the price was."""
    import gzip
    from datetime import UTC, datetime

    def stamp(t):
        return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    tape_dir = tmp_path / "history" / "tape"
    tape_dir.mkdir(parents=True)
    prints = [(START + 10, 0.50, 10, "b"), (START + 100, 0.55, 20, "b"),
              (START + 280, 0.60, 30, "s")]
    with gzip.open(tape_dir / "2026-11-18.csv.gz", "wt") as f:
        for t, price, qty, side in prints:
            f.write(f"{t:.3f},5m,{START},{price},{qty},{side}\n")
    write(tmp_path / "2026-11-18" / "trades.jsonl", [
        {"t": START + 10.2, "slug": SLUG, "h": "5m", "price": 0.50, "qty": 10,
         "time": stamp(START + 10), "maker_side": "ORDER_SIDE_SELL"},
        {"t": START + 280.2, "slug": SLUG, "h": "5m", "price": 0.60, "qty": 30,
         "time": stamp(START + 280), "maker_side": "ORDER_SIDE_BUY"}])
    write(tmp_path / "2026-11-18" / "windows.jsonl", [
        {"slug": SLUG, "h": "5m", "start": START, "end": START + 300, "to_beat": 1.0,
         "outcome": "up", "fee": 0.095}])
    r = makerlab.whole_tape(tmp_path, say=lambda s: None)
    g = r["groups"]
    assert g["sent"]["contracts"] == 40 and g["hidden"]["contracts"] == 20
    assert g["sent"]["mean"] == pytest.approx((10 * -0.5 + 30 * 0.4) / 40)
    assert g["hidden"]["mean"] == pytest.approx(-0.45)  # guessed: the maker sold Up at 0.55
    assert g["all"]["mean"] == pytest.approx((10 * -0.5 + 20 * -0.45 + 30 * 0.4) / 60)
    assert r["guessed_right"] == 1.0
    first = r["step_aside"][1]  # a maker out for 0.1 s after each change keeps the first only
    assert first["seconds"] == 0.1 and first["share"] == pytest.approx(10 / 60)
    assert r["still"][0]["share"] == pytest.approx(50 / 60)  # both later trades moved the price
