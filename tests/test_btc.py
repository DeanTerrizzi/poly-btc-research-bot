import gzip
import json
import math
from datetime import date

import httpx
import pytest

from polybtc import btc
from polybtc.history import day_start

DAY = date(2026, 11, 16)


def fake_coinbase():
    """Answers like Coinbase: newest first, at most 300 candles, the price rising $1 a
    minute from $60,000 at the day's start."""
    calls = []

    def handle(request):
        calls.append(request.url.params)
        start = btc.datetime.strptime(request.url.params["start"], "%Y-%m-%dT%H:%M:%SZ")
        end = btc.datetime.strptime(request.url.params["end"], "%Y-%m-%dT%H:%M:%SZ")
        s = int(start.replace(tzinfo=btc.UTC).timestamp())
        e = int(end.replace(tzinfo=btc.UTC).timestamp())
        rows = []
        for t in range(e, s - 1, -60):
            p = 60_000 + (t - day_start(DAY)) / 60
            rows.append([t, p - 1, p + 1, p, p + 0.5, 2.0])
        return httpx.Response(200, json=rows[:300])

    client = btc.CoinbaseClient(httpx.Client(base_url="https://x",
                                             transport=httpx.MockTransport(handle)),
                                pacer=btc.Pacer(1000), sleep=lambda s: None)
    return client, calls


def test_a_day_is_fetched_in_chunks_and_saved(tmp_path):
    client, calls = fake_coinbase()
    rows = btc.fetch_day(client, DAY)
    assert len(rows) == 1440 and len(calls) == 5  # 300 a request
    assert rows[0][:2] == (day_start(DAY), 60_000) and rows[-1][0] == day_start(DAY) + 86340
    btc.save_day(tmp_path, DAY, rows)
    assert btc.coinbase_days(tmp_path) == [DAY]
    fetched = btc.update(tmp_path, days=2, today=date(2026, 11, 17), client=client,
                         say=lambda line: None)
    assert fetched == 1  # the 16th was already there; the 15th wasn't


def write_days(data, days, price):
    folder = data / "history" / "coinbase"
    folder.mkdir(parents=True, exist_ok=True)
    for day in days:
        with gzip.open(folder / f"{day}.csv.gz", "wt") as f:
            for m in range(1440):
                t = day_start(day) + 60 * m
                p = price(t)
                f.write(f"{t},{p},{p + 2},{p - 2},{p},1.5\n")


def wavy(t):
    return 60_000 + 300 * math.sin(t / 1800) + (t % 7)


def test_windows_are_aligned_and_settled_like_polymarket(tmp_path):
    days = [date(2026, 11, d) for d in (14, 15, 16)]
    write_days(tmp_path, days, wavy)
    s = btc.load(tmp_path)
    assert len(s.avg) == 3 * 1440 and s.avg[0] == pytest.approx(wavy(s.t0))
    ws = btc.windows(s, 5, explore={days[0], days[1]})
    assert ws and all(w.start % 300 == 0 for w in ws)  # on 5-minute boundaries
    w = ws[0]
    i = s.at(w.start)
    assert w.up == (s.avg[i + 4] >= s.avg[i - 1])  # last minute against the one before
    assert {"prev", "m1440", "body", "line", "hour", "weekday"} <= set(w.x)
    assert {w.half for w in ws} == {"explore", "check"}


def test_up_stats_and_tally():
    ws = [btc.Win(0, 5, i % 4 != 0, 0.001, "explore", {}) for i in range(400)]
    s = btc.up_stats(ws, 0.5)
    assert s["up"] == 0.75 and s["z"] == pytest.approx(0.25 / math.sqrt(0.25 / 400))
    rows = [{"key": "a", "explore": {"z": 3.0}, "check": {"z": 2.5}},
            {"key": "b", "explore": {"z": 3.0}, "check": {"z": -2.5}},
            {"key": "c", "explore": {"z": 0.5}, "check": {"z": 0.1}}]
    t = btc.tally(rows)
    assert (t["explore"], t["check"], t["both"], t["held"]) == (2, 2, 1, ["a"])


def test_coinbase_against_polymarket_results(tmp_path):
    days = [date(2026, 11, d) for d in (15, 16)]
    write_days(tmp_path, days, lambda t: 60_000 + (t - day_start(days[0])) / 60)  # rising
    s = btc.load(tmp_path)
    start = day_start(days[1]) + 3600
    folder = tmp_path / "history" / "windows"
    folder.mkdir(parents=True)
    rows = [{"slug": "a", "h": "5m", "start": start, "end": start + 300, "outcome": "up"},
            {"slug": "b", "h": "5m", "start": start + 300, "end": start + 600,
             "outcome": "down"}]
    (folder / f"{days[1]}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert btc.check_outcomes(tmp_path, s) == {"windows": 2, "agree": 0.5}


def test_report_without_candles(tmp_path):
    s = btc.analyze(tmp_path, say=lambda line: None)
    assert "polybtc-btc download" in btc.render(s)


def test_settlement_rule_against_closing_prices_and_polymarket_pricing():
    x = {"prev": 2.5, "m60": 0.0, "body": 0, "upper": 0, "lower": 0, "span": 0,
         "prev_body": 0, "volume": 1, "m240": 0, "m1440": 0, "line": 5}
    ws = [btc.Win(0, 15, True, 0.0, "explore", x, False),
          btc.Win(1, 15, True, 0.0, "explore", x, False),
          btc.Win(2, 15, False, 0.0, "check", x, True)]
    rows = {r["key"]: r for r in btc.real_price_action(ws)}
    big = rows["last window over 2 sd"]
    assert big["explore"]["settle"] == 1.0 and big["explore"]["close"] == 0.0
    assert big["check"]["n"] == 1 and big["check"]["close"] == 1.0
    pm = [(btc.Win(0, 15, True, 0.0, "polymarket", x), {"up": 0.40, "down": 0.62, "fee": 0.095}),
          (btc.Win(1, 15, False, 0.0, "polymarket", x), {"up": 0.44, "down": 0.58, "fee": 0.095})]
    priced = {r["key"]: r for r in btc.polymarket_pricing(pm)}
    r = priced["last window over 2 sd"]
    assert r["n"] == 2 and r["won"] == 0.5 and r["priced"] == pytest.approx((0.39 + 0.43) / 2)
    trial = btc.pattern_trials(pm, [("big", lambda w: True, "up")])[0]
    assert trial["n"] == 2 and trial["won"] == 0.5


def snap_prints(start):
    """As in test_strategy: a day of $2 minutes up and down in turn, then 15 straight down."""
    prints, price = {}, 60_000.0
    first = start - 86400 - 600
    for t in range(first, start):
        step = -2 if t >= start - 900 else (2 if ((t - first) // 60) % 2 else -2)
        if t % 60 == 0:
            price += step
        prints[t] = price
    return prints


def test_the_snap_back_backtest(tmp_path):
    start = day_start(date(2026, 11, 17)) + 3600
    prints = snap_prints(start)
    for day in (date(2026, 11, 15), date(2026, 11, 16), date(2026, 11, 17)):
        folder = tmp_path / "history" / "index"
        folder.mkdir(parents=True, exist_ok=True)
        rows = [{"t": t, "px": px, "n": 60} for t, px in prints.items()
                if day_start(day) <= t < day_start(day) + 86400]
        (folder / f"{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    folder = tmp_path / "history" / "windows"
    folder.mkdir(parents=True)
    (folder / "2026-11-17.jsonl").write_text(json.dumps({
        "slug": "w", "h": "15m", "start": start, "end": start + 900, "outcome": "up",
        "fee": 0.095, "to_beat": 1.0, "prices": [[start, 0.48, 0.53]]}) + "\n")
    for day in (date(2026, 11, 15), date(2026, 11, 16)):
        (folder / f"{day}.jsonl").write_text("")
    result = btc.snap_backtest(tmp_path)
    assert result["signals"] == 1
    a = result["all"]
    # bought Up at 0.48 a minute in ($0.237 fee on 10 -> $0.24), and Up won
    assert a["n"] == 1 and a["mean"] == pytest.approx(1 - 0.48 - 0.024)
