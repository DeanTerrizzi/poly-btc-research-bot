import gzip
import json

import httpx
import pytest

from polybtc import tape

START = 1_794_866_400  # 2026-11-16 22:00:00 UTC = 17:00 New York
SLUG = "cpc-btc-updown-5m-2026-11-16-2200z"
TAPE = """Transaction Time,Symbol,Last Price,Last Quantity
2026-11-16T17:00:00.001394671-05:00,aec-cbb-grmbst-uk-2026-11-16,0.02,2.0000000000
2026-11-16T17:00:00.090557745-05:00,cpc-btc-updown-5m-2026-11-16-2200z,0.32,67.0000000000
2026-11-16T17:00:00.090557745-05:00,cpc-btc-updown-5m-2026-11-16-2200z,0.33,50.0000000000
2026-11-16T17:00:01.5-05:00,cpc-btc-updown-5m-2026-11-16-2200z,0.31,5.0000000000
2026-11-16T17:00:02-05:00,cpc-btc-updown-5m-2026-11-16-2200z,0.31,1.5000000000
2026-11-16T17:00:03.000000001-05:00,cpc-btc-updown-1d-2026-11-16-2200z,0.5,9.0000000000
2026-11-16T17:00:04.25-05:00,cpc-btc-updown-15m-2026-11-16-2200z,0.40,20.0000000000
"""


def test_times_are_parsed_to_the_nanosecond_line():
    t = tape.parse_time("2026-11-16T17:00:00.090557745-05:00")
    assert abs(t - (START + 0.090557745)) < 1e-6
    assert tape.parse_time("2026-11-16T17:00:02-05:00") == START + 2


def test_only_btc_windows_are_kept_with_guessed_sides():
    rows = [r.rstrip("\n").split(",") for r in tape.filter_lines(TAPE.splitlines())]
    assert [r[1] for r in rows] == ["5m", "5m", "5m", "5m", "15m"]  # no 1d, no other markets
    assert rows[0][:5] == ["1794866400.091", "5m", str(START), "0.32", "67"]
    # one order climbing from 0.32 to 0.33: a buyer; then 0.31 below it: a seller; then the
    # same price again: the tick rule keeps the last side
    assert [r[5] for r in rows[:4]] == ["b", "b", "s", "s"]
    assert rows[3][4] == "1.5"
    assert rows[4][5] == ""  # the first trade in its market: unknown


def manifest_client(files):
    def handle(request):
        if request.url.path == tape.MANIFEST:
            return httpx.Response(200, json={"files": [
                {"filename": name, "eTag": tag} for name, (tag, _) in files.items()]})
        name = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, text=files[name][1])
    transport = httpx.MockTransport(handle)
    return tape.TapeClient(httpx.Client(base_url="https://x", transport=transport))


def test_download_saves_new_days_once_and_again_when_republished(tmp_path):
    files = {"20261117-time-and-sales.csv": ("e1", TAPE),
             "20261001-time-and-sales.csv": ("e0", TAPE)}  # before BTC's windows: skipped
    said = []
    assert tape.update(tmp_path, manifest_client(files), say=said.append) == 1
    path = tmp_path / "history" / "tape" / "2026-11-17.csv.gz"
    with gzip.open(path, "rt") as f:
        assert len(f.read().splitlines()) == 5
    assert tape.update(tmp_path, manifest_client(files), say=said.append) == 0
    files["20261117-time-and-sales.csv"] = ("e2", TAPE)
    assert tape.update(tmp_path, manifest_client(files), say=said.append) == 1
    assert tape.tape_days(tmp_path) == [tape.date(2026, 11, 17)]


def write_tape(data, day, rows):
    folder = data / "history" / "tape"
    folder.mkdir(parents=True, exist_ok=True)
    with gzip.open(folder / f"{day}.csv.gz", "wt") as f:
        for r in rows:
            f.write(",".join(str(x) for x in r) + "\n")


def write_windows(data, day, rows):
    folder = data / "history" / "windows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def month(tmp_path):
    """Three tape days, two 5m windows a day. In each, someone buys Up at 0.97 with 50 s left,
    buys Down at 0.02 with 20 s left, buys Up at 0.99 with 5 s left and sells it there with 4 s
    left. Up wins every window but one (the last day's second)."""
    for i in range(3):
        day = tape.date(2026, 11, 15 + i)
        base = START - (2 - i) * 86400
        rows, windows = [], []
        for j in range(2):
            start = base + j * 300
            end = start + 300
            rows += [(end - 50, "5m", start, 0.97, 40, "b"),
                     (end - 20, "5m", start, 0.98, 7, "s"),
                     (end - 5, "5m", start, 0.99, 120, "b"),
                     (end - 4, "5m", start, 0.99, 30, "s")]
            lost = i == 2 and j == 1
            windows.append({"slug": f"w{i}{j}", "h": "5m", "start": start, "end": end,
                            "to_beat": 100.0, "settle": 90.0 if lost else 110.0,
                            "outcome": "down" if lost else "up", "fee": 0.095})
        write_tape(tmp_path, day, rows)
        write_windows(tmp_path, tape.datetime.fromtimestamp(base, tape.UTC).date(), windows)
    return tmp_path


def test_late_favourites_at_each_price(month):
    s = tape.analyze(month, say=lambda line: None)
    assert s["days"]["count"] == 3 and s["windows"] == 6
    marks = {(r["left"], r["price"]): r for r in s["marks"]}
    r = marks[(10, 0.99)]
    # Up at 0.99 with 5 s left in every window: bought there at 0.99 plus a 0.01 fee on 10
    # contracts, it won 5 windows and lost 1
    assert r["all"]["n"] == 6 and r["all"]["losses"] == 1
    assert r["all"]["cost"] == pytest.approx(0.991)
    assert r["all"]["mean"] == pytest.approx((5 * 0.009 - 0.991) / 6)
    assert r["explore"]["n"] == 4 and r["check"]["n"] == 2  # two days explore, one check
    assert r["break_even"] == pytest.approx(0.009)
    assert marks[(60, 0.97)]["all"]["cost"] == pytest.approx(0.973)  # 50 s left, at 0.97
    assert marks[(30, 0.97)]["all"] is None
    # a sale at 0.98 with 20 s left counts too: who started the trade doesn't matter here
    assert marks[(30, 0.98)]["all"]["n"] == 6
    assert s.get("best") is None  # 4 explore windows: too few to choose from


def test_long_shots_whoever_bought_them(month):
    s = tape.analyze(month, say=lambda line: None)
    shots = {(r["h"], r["bucket"]): r for r in s["longshots"]}
    # Up at 0.98 with 20 s left: Down was the long shot at 0.02, and it won 1 window of 6
    r = shots[("5m", "10-30s")]
    assert r["contracts"] == 42 and r["windows"] == 6
    assert r["won"] == pytest.approx(1 / 6) and r["mean"] == pytest.approx(1 / 6 - 0.02)
    assert shots[("5m", "0-10s")]["contracts"] == 900
    assert shots[("5m", "0-10s")]["price"] == pytest.approx(0.01)
    assert {(r["h"], r["bucket"]) for r in s["makers"]} >= {("5m", "0-10s"), ("5m", "30-60s")}
    assert "Long shots" in tape.render(s)


def test_could_the_favourite_be_bought(tmp_path):
    """The recorder's live quotes: an ask for Up at 0.99 with 100 s left and again with 8 s
    left, and Up won."""
    start = START
    end = start + 300
    slug = "cpc-btc-updown-5m-2026-11-16-2200z"
    day = tmp_path / "2026-11-16"
    day.mkdir()
    quotes = [{"t": end - 100.0, "slug": slug, "h": "5m", "bid": 0.97, "ask": 0.99},
              {"t": end - 50.0, "slug": slug, "h": "5m", "bid": 0.98, "ask": None},
              {"t": end - 8.0, "slug": slug, "h": "5m", "bid": 0.98, "ask": 0.99}]
    (day / "quotes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in quotes))
    write_windows(tmp_path, tape.date(2026, 11, 16), [
        {"slug": slug, "h": "5m", "start": start, "end": end, "to_beat": 100.0,
         "settle": 110.0, "outcome": "up", "fee": 0.095}])
    asks = tape.recorded_asks(tmp_path)
    rows = {(r["left"], r["price"]): r for r in asks["rows"]}
    assert asks["windows"] == 1
    assert rows[(120, 0.99)]["stats"]["n"] == 1 and rows[(10, 0.99)]["stats"]["n"] == 1
    assert rows[(10, 0.99)]["stats"]["mean"] == pytest.approx(0.009)
    assert rows[(120, 0.98)]["stats"] is None  # the 0.98 bid made Down 0.02: no favourite


def test_check_sides_against_the_stream(tmp_path):
    day = tmp_path / "2026-11-18"
    day.mkdir()
    rows = [{"t": t, "slug": "a", "price": price, "qty": qty, "time": str(t),
             "taker_side": "ORDER_SIDE_BUY"} for t, price, qty in ((1, 0.5, 1), (2, 0.51, 3),
                                                                   (3, 0.50, 1))]
    (day / "trades.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    sides = tape.check_sides(tmp_path)
    # the first has no earlier price; then right (an uptick), then wrong (a downtick)
    assert sides["orders"] == 2 and sides["orders_right"] == 0.5
    assert sides["contracts_right"] == pytest.approx(3 / 4)


def test_late_capacity_buys_what_was_offered_and_stops_out(tmp_path):
    """Two windows on the recorder's books: one where the favourite offered at 99c wins, and
    one where it's offered, its bid falls through the 80c stop, and it loses."""
    day = tmp_path / "2026-11-18"
    day.mkdir()
    start = 1_794_978_000
    end = start + 300
    win = "cpc-btc-updown-5m-2026-11-18-0500z"
    lose = "cpc-btc-updown-5m-2026-11-18-0505z"
    rows = []
    for slug, base in ((win, 0), (lose, 300)):
        rows.append({"t": base + start + 100, "slug": slug, "bids": [[0.6, 10]],
                     "asks": [[0.62, 5]]})
        rows.append({"t": base + end - 30, "slug": slug, "bids": [[0.98, 500]],
                     "asks": [[0.99, 1200.0], [1.0, 5]]})
    rows.append({"t": end - 5, "slug": win, "bids": [[0.98, 700]], "asks": [[0.99, 900.0]]})
    rows.append({"t": 300 + end - 20, "slug": lose, "bids": [[0.7, 50]], "asks": [[0.72, 9]]})
    rows.append({"t": 300 + end - 5, "slug": lose, "bids": [[0.02, 50]], "asks": [[0.03, 9]]})
    rows.sort(key=lambda r: r["t"])
    (day / "books.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    windows = [{"slug": win, "h": "5m", "start": start, "end": end, "to_beat": 1.0,
                "outcome": "up", "fee": 0.095},
               {"slug": lose, "h": "5m", "start": start + 300, "end": end + 300, "to_beat": 1.0,
                "outcome": "down", "fee": 0.095}]
    (day / "windows.jsonl").write_text("".join(json.dumps(w) + "\n" for w in windows))
    cap = tape.late_capacity(tmp_path)
    assert (cap["windows"], cap["bets"], cap["losses"], cap["stops"]) == (2, 2, 1, 1)
    assert cap["size"]["median"] == 1200.0
    lost, = cap["lost"]
    assert lost["slug"] == lose and lost["stop"] == 0.7
    fee = 0.095 * 0.99 * 0.01
    assert lost["held"] == pytest.approx(-0.99 - fee, abs=1e-4)
    assert lost["stopped"] == pytest.approx(0.7 - 0.095 * 0.7 * 0.3 - 0.99 - fee, abs=1e-4)
    assert cap["chance_this_many"] == pytest.approx(1 - 0.9966 ** 2)
    assert tape.analyze(tmp_path, say=lambda s: None)["capacity"]["bets"] == 2


def test_no_tape_yet(tmp_path):
    s = tape.analyze(tmp_path, say=lambda line: None)
    assert "polybtc-tape download" in tape.render(s)
