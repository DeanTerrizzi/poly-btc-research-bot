import json
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from polybtc.app import data as reads
from polybtc.app.server import create_app
from polybtc.paper import Paper
from polybtc.strategy import Rules

NOW = 1_794_978_250.0  # 2026-11-18 05:04:10 UTC
SLUG = "cpc-btc-updown-5m-2026-11-18-0500z"


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def data(tmp_path):
    day = tmp_path / "2026-11-18"
    start = 1_794_978_000
    write(day / "spot.jsonl", [{"t": t + 0.05, "est": 64_000.0 + (t - start), "q": {}}
                               for t in range(start - 120, start + 250)])
    write(day / "index.jsonl", [{"t": t, "px": 63_990.0 + (t - start), "n": 60}
                                for t in range(start - 120, start + 248)])
    write(day / "fair.jsonl", [{"t": t + 0.05, "5m": {"slug": SLUG, "live": 0.6, "feed": 0.55,
                                                      "bid": 0.57, "ask": 0.59}}
                               for t in range(start, start + 250)])
    write(day / "windows.jsonl", [{"slug": "cpc-btc-updown-5m-2026-11-18-0455z", "h": "5m",
                                   "start": start - 300, "end": start, "to_beat": 63_900.0,
                                   "settle": 63_990.0, "outcome": "up", "fee": 0.095,
                                   "marks": {"60": {"live": 0.8, "feed": 0.7, "bid": 0.74,
                                                    "ask": 0.76}}}])
    write(day / "events.jsonl", [{"t": NOW - 5, "event": "error", "part": "5m", "error": "x"}])
    live = {"t": time.time(), "model": "recover-2h",
            "btc": {"live": 64_250.0, "live_t": start + 250, "feed": 64_240.0,
                    "feed_t": start + 248, "sigma": 4.0},
            "nowcast": {"bias": 1.5, "error": 1.2, "checks": 500, "ready": True},
            "exchanges": {}, "problems": {},
            "windows": {"5m": {"slug": SLUG, "start": start, "end": start + 300,
                               "to_beat": 64_000.0, "bid": 0.57, "ask": 0.59}}}
    (tmp_path / "live.json").write_text(json.dumps(live))
    paper = Paper(tmp_path / "paper" / "5m", Rules(threshold=0.05, contracts=10))
    from polybtc.api import WindowMarket

    paper.consider(start - 150, WindowMarket("cpc-btc-updown-5m-2026-11-18-0455z", "5m",
                                             start - 300, start, 63_900.0, None, "", 0.095,
                                             0.01, 0.01, best_bid=0.55, best_ask=0.57), 0.8)
    paper.settle("cpc-btc-updown-5m-2026-11-18-0455z", "up", start + 3)
    return tmp_path


def fake_launchctl(cmd, capture_output=True, text=False):
    if cmd[1] == "print":
        return subprocess.CompletedProcess(cmd, 0, "\tstate = running\n\tpid = 7\n", "")
    return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def client(data):
    # the "last two days" views see the test data, whatever today's date
    return TestClient(create_app(data, run=fake_launchctl, clock=lambda: NOW + 60))


def test_tail_rows_reads_only_the_end(tmp_path):
    path = tmp_path / "x.jsonl"
    write(path, [{"t": t} for t in range(100_000)])
    rows = reads.tail_rows(path, 99_990)
    assert [r["t"] for r in rows] == list(range(99_990, 100_000))
    assert reads.tail_rows(tmp_path / "missing.jsonl", 0) == []


def test_slug_window():
    assert reads.slug_window(SLUG) == ("5m", 1_794_978_000, 1_794_978_300)
    assert reads.slug_window("nonsense") is None


def test_live_snapshot_with_its_age(client):
    body = client.get("/api/live").json()
    assert body["model"] == "recover-2h" and body["stale"] is False
    assert body["age"] < 5


def test_live_without_a_recorder(tmp_path):
    body = TestClient(create_app(tmp_path)).get("/api/live").json()
    assert body["missing"] is True


def test_series_of_the_open_window(client):
    body = client.get("/api/series?h=5m").json()
    assert body["slug"] == SLUG and body["h"] == "5m"
    assert body["price"][0][0] >= body["start"] - 60  # a minute before the start
    assert body["price"][0][1] == pytest.approx(64_000.0 - 60 + 1.5)  # with the bias added
    assert body["prob"][0][1:] == [0.6, 0.55, 0.57, 0.59]
    assert client.get("/api/series?slug=bogus").status_code == 404


def test_windows_join_their_paper_trades(client):
    windows = client.get("/api/windows").json()["windows"]
    assert windows[0]["outcome"] == "up"
    assert windows[0]["paper"]["status"] == "won"
    assert windows[0]["marks"]["60"]["live"] == 0.8
    # one window length at a time, with that length's own account
    assert client.get("/api/windows?h=5m").json()["windows"][0]["paper"]["status"] == "won"
    assert client.get("/api/windows?h=15m").json()["windows"] == []
    assert client.get("/api/windows?h=1h").status_code == 400


def test_paper_view(client):
    body = client.get("/api/paper?h=5m").json()
    assert body["summary"]["trades"] == 1 and body["summary"]["wins"] == 1
    other = client.get("/api/paper?h=15m").json()  # the 15-minute account is its own
    assert other["summary"]["trades"] == 0 and other["summary"]["equity"] == 1000
    assert len(body["equity"]) == 2 and body["trades"][0]["status"] == "won"
    assert body["summary"]["missed"] == 0 and body["summary"]["delay"] == 1.0
    assert "before" not in body


def test_paper_view_keeps_the_record_from_before_second_late_orders(client, data):
    from polybtc.paper import archive_instant

    archive_instant(data / "paper")  # the fixture's fill was made at the price seen
    body = client.get("/api/paper?h=5m").json()
    assert body["summary"]["trades"] == 0  # starts again
    assert body["before"]["trades"] == 1 and body["before"]["wins"] == 1


def test_research_reports_and_making_one(client, data, monkeypatch):
    assert client.get("/api/research").json()["history"] is None
    made = []

    def fake_make(folder, recorded_days=False, days=None, say=print, horizon=None):
        made.append((recorded_days, horizon))
        name = "recorded" if recorded_days else "calibration"
        return f"{name}-{horizon}", "text", {"kind": "x", "made": "now", "horizon": horizon}

    monkeypatch.setattr("polybtc.calibrate.make", fake_make)
    assert client.post("/api/research/run", json={"kind": "recorded", "h": "5m"}).status_code \
        == 202
    for _ in range(100):
        if client.get("/api/research?h=5m").json()["recorded"]:
            break
        time.sleep(0.02)
    assert made == [(True, "5m")]
    assert client.get("/api/research?h=5m").json()["recorded"]["kind"] == "x"
    assert client.get("/api/research?h=15m").json()["recorded"] is None  # one length's only
    assert client.post("/api/research/run", json={"kind": "bogus"}).status_code == 400
    assert client.post("/api/research/run", json={"kind": "tape", "h": "1h"}).status_code == 400


def test_system_and_actions(client):
    body = client.get("/api/system").json()
    assert body["jobs"]["recorder"]["state"] == "running (process 7)"
    assert body["coverage"]["recorded"][0]["day"] == "2026-11-18"
    assert body["events"][0]["event"] == "error"
    assert client.post("/api/system/restart").json() == {"ok": True}
    assert client.post("/api/system/delete-everything").status_code == 404


def test_the_page_and_its_files(client):
    assert "Poly BTC" in client.get("/").text
    assert client.get("/static/js/app.js").status_code == 200
    assert client.get("/static/vendor/lightweight-charts.js").status_code == 200
    assert client.get("/api/live").headers["cache-control"] == "no-store"


def test_page_errors_are_logged(client, data):
    assert client.post("/api/client-error", json={"message": "boom", "where": "app.js:3"}).json()
    assert "page error: boom app.js:3" in (data / "logs" / "app.log").read_text()


def test_making_the_strategy_report(client, data, monkeypatch):
    monkeypatch.setattr("polybtc.research.analyze",
                        lambda folder, say=print, horizon=None: {"kind": "research",
                                                                 "made": "now",
                                                                 "horizon": horizon})
    monkeypatch.setattr("polybtc.research.render", lambda summary: "text")
    assert client.post("/api/research/run", json={"kind": "strategies"}).status_code == 202
    for _ in range(100):
        if client.get("/api/research").json()["strategies"]:
            break
        time.sleep(0.02)
    assert client.get("/api/research").json()["strategies"]["kind"] == "research"


def test_every_page_script_parses(tmp_path):
    """A syntax error in one script blanks the whole app, so check them all (with Node, where
    it's installed: the window itself has no console)."""
    import shutil
    from pathlib import Path

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    static = Path(__file__).parents[1] / "src" / "polybtc" / "app" / "static" / "js"
    scripts = sorted(static.rglob("*.js"))
    assert scripts
    for script in scripts:
        copy = tmp_path / (script.relative_to(static).as_posix().replace("/", "_") + ".mjs")
        copy.write_text(script.read_text())
        result = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
        assert result.returncode == 0, f"{script.name}: {result.stderr[:500]}"


def test_paper_accounts(client):
    assert client.get("/api/paper?account=kalshi").json()["summary"]["rules"]["threshold"] == 0.005
    assert client.get("/api/paper?account=model&h=5m").json()["summary"]["trades"] == 1
    assert client.get("/api/paper?account=kalshi&h=5m").status_code == 404  # 15m only
    assert client.get("/api/paper?account=snap&h=5m").status_code == 404
    assert client.get("/api/paper?account=model&h=1d").status_code == 400
    assert client.get("/api/paper?account=nope").status_code == 404


def test_the_market_maker_account(client, data):
    from polybtc.api import Book, Level
    from polybtc.making import MakerAccount

    maker = MakerAccount(data / "paper-maker" / "5m")
    b = Book(SLUG, (Level(0.55, 10.0),), (Level(0.61, 10.0),), "MARKET_STATE_OPEN", None)
    maker.quote(NOW - 30, SLUG, "5m", 1_794_978_300, 0.58, b)
    maker.on_trades([{"t": NOW - 20, "slug": SLUG, "price": 0.55, "qty": 3.0, "time": "a",
                      "taker_side": "ORDER_SIDE_SELL"}])
    live = json.loads((data / "live.json").read_text())
    live["windows"]["5m"]["maker"] = maker.working(SLUG)
    (data / "live.json").write_text(json.dumps(live))
    body = client.get("/api/paper?account=maker&h=5m").json()
    assert body["kind"] == "maker"
    assert body["summary"]["fills"] == 1 and body["summary"]["open"] == 1
    assert body["fills"][0]["price"] == 0.57 and body["fills"][0]["side"] == "buy"
    assert body["windows"][0]["status"] == "open"
    assert body["working"][SLUG]["bid"] == 0.57 and body["working"][SLUG]["h"] == "5m"


def test_the_market_making_report_can_be_made(client, data):
    response = client.post("/api/research/run", json={"kind": "making"})
    assert response.status_code == 202
    for _ in range(400):
        state = client.get("/api/research").json()
        if not state["job"]["running"]:
            break
        time.sleep(0.05)
    assert state["job"]["error"] is None
    assert state["making"]["kind"] == "making" and state["making"]["horizon"] == "15m"
    assert client.post("/api/research/run", json={"kind": "bogus"}).status_code == 400


def test_the_tape_report_can_be_made_before_any_tape(client):
    assert client.post("/api/research/run", json={"kind": "tape"}).status_code == 202
    for _ in range(400):  # up to 20 s: slower while the whole suite runs
        state = client.get("/api/research").json()
        if not state["job"]["running"]:
            break
        time.sleep(0.05)
    assert state["job"]["error"] is None
    assert state["tape"]["kind"] == "tape" and state["tape"]["days"]["count"] == 0


def test_windows_show_the_market_makers_result(client, data):
    write(data / "paper-maker" / "5m" / "trades.jsonl", [
        {"type": "fill", "t": 1_794_977_800.0, "slug": "cpc-btc-updown-5m-2026-11-18-0455z",
         "h": "5m", "end": 1_794_978_000, "side": "buy", "price": 0.6, "qty": 10, "fair": 0.62,
         "how": "trade"},
        {"type": "settle", "t": 1_794_978_003.0, "slug": "cpc-btc-updown-5m-2026-11-18-0455z",
         "h": "5m", "end": 1_794_978_000, "outcome": "up", "position": 10, "cash": -6.0,
         "pnl": 4.0, "fills": 1, "volume": 10}])
    windows = client.get("/api/windows").json()["windows"]
    assert windows[0]["maker"]["pnl"] == 4.0 and windows[0]["maker"]["fills"] == 1


def test_the_late_favourite_accounts(client):
    late = client.get("/api/paper?account=late").json()
    assert late["kind"] == "taker" and late["summary"]["rules"]["max_left"] == 45
    assert late["summary"]["rules"]["stop"] == 0.8 and late["summary"]["stopped"] == 0
    bid = client.get("/api/paper?account=makerlate").json()
    assert bid["kind"] == "maker" and bid["summary"]["rules"]["mode"] == "late"
    assert bid["summary"]["rules"]["late_price"] == 0.99


def test_the_snap_back_account(client):
    body = client.get("/api/paper?account=snap").json()
    assert body["kind"] == "taker" and body["summary"]["rules"]["min_move"] == 2.0


def test_the_daily_rewards_account(client, data):
    body = client.get("/api/paper?account=rewards").json()
    assert body["kind"] == "maker" and body["summary"]["rules"]["mode"] == "reward"
    assert body["summary"]["rewards"] == 0 and body["working"] == {}
    # with the recorder quoting the daily window and a minute of rewards saved
    slug = "cpc-btc-updown-1d-2026-11-17-2200z"
    live = json.loads((data / "live.json").read_text())
    live["rewards"] = {"slug": slug, "start": 1_794_952_800, "end": 1_795_039_200, "mid": 0.545,
                       "program": {"slug": slug, "pool": 400.0, "target": 10000.0,
                                   "max_spread": 0.03, "discount": 0.3, "period": "daily_event"},
                       "working": {"bid": 0.54, "bid_size": 1000.0, "bid_queue": 358.0,
                                   "ask": 0.55, "ask_size": 1000.0, "ask_queue": 283.0,
                                   "position": 0.0, "cash": 0.0, "fills": 0, "volume": 0.0},
                       "summary": {"now": {"qualifies": True, "bid": 0.16, "ask": 0.57}}}
    (data / "live.json").write_text(json.dumps(live))
    write(data / "paper-rewards" / "trades.jsonl", [
        {"type": "reward", "t": NOW, "slug": slug, "seconds": 60, "paid": 60, "dollars": 0.1,
         "bid": 0.16, "ask": 0.57}])
    body = client.get("/api/paper?account=rewards").json()
    s = body["summary"]
    assert s["rewards_accruing"] == 0.1 and s["seconds"] == 60 and s["now"]["qualifies"]
    assert body["working"][slug]["h"] == "1d" and body["program"]["pool"] == 400.0
    assert s["per_day"] == pytest.approx(0.1 / 60 * 86400)
    assert client.get("/api/research").json()["edges"] is None


def test_the_ai_account_and_report(client, data):
    body = client.get("/api/paper?account=ai").json()
    assert body["kind"] == "taker" and body["summary"]["rules"]["threshold"] == 0.02
    assert body["model"] is None  # the recorder hasn't loaded a model
    live = json.loads((data / "live.json").read_text())
    live["ai"] = {"5m": {"trained": True, "days": ["2026-10-19", "2026-11-17"],
                         "moments": 70000}}  # each window length's own model
    (data / "live.json").write_text(json.dumps(live))
    assert client.get("/api/paper?account=ai&h=5m").json()["model"]["moments"] == 70000
    assert client.get("/api/paper?account=ai&h=15m").json()["model"] is None
    assert client.get("/api/research?h=5m").json()["ai"] is None
    write(data / "reports" / "ai-5m-latest.json",
          [{"kind": "ai", "made": "2026-11-18T05:00:00+00:00"}])
    assert client.get("/api/research?h=5m").json()["ai"]["kind"] == "ai"
