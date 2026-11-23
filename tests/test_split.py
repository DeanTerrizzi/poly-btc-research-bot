import json

from polybtc.api import WindowMarket
from polybtc.paper import Paper
from polybtc.split import ByHorizon, horizon_of, open_split, split_folder
from polybtc.windows import window_at

START = 1_794_978_000  # 2026-11-18 05:00:00 UTC: a 5m and a 15m window both start
FIVE, FIFTEEN = window_at("5m", START).slug, window_at("15m", START).slug


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def fill(slug, h, t):
    return {"type": "fill", "slug": slug, "h": h, "side": "up", "price": 0.4, "contracts": 10,
            "fee": 0.24, "chance": 0.5, "edge": 0.07, "t": t, "end": START + 900}


def test_horizon_of_a_slug():
    assert horizon_of(FIVE) == "5m" and horizon_of(FIFTEEN) == "15m"
    assert horizon_of("nonsense") is None


def test_a_combined_account_is_split_once_by_window_length(tmp_path):
    folder = tmp_path / "paper"
    write(folder / "trades.jsonl", [
        fill(FIVE, "5m", START + 10), fill(FIFTEEN, "15m", START + 20),
        {"type": "settle", "t": START + 310, "slug": FIVE, "outcome": "up", "payout": 10,
         "pnl": 5.76}])  # settle rows carry no "h": its slug says which
    (folder / "trades.jsonl").write_text((folder / "trades.jsonl").read_text() + '{"cut off')
    assert split_folder(folder)
    five = [json.loads(line) for line in (folder / "5m" / "trades.jsonl").read_text().splitlines()]
    assert [r["type"] for r in five] == ["fill", "settle"]
    fifteen = (folder / "15m" / "trades.jsonl").read_text().splitlines()
    assert len(fifteen) == 1 and json.loads(fifteen[0])["slug"] == FIFTEEN
    assert (folder / "trades-before-split.jsonl").exists()
    assert not (folder / "trades.jsonl").exists()
    assert not split_folder(folder)  # once only
    assert Paper(folder / "5m").closed[0].pnl == 5.76
    assert FIFTEEN in Paper(folder / "15m").open


def test_a_15_minute_only_account_keeps_only_its_windows(tmp_path):
    folder = tmp_path / "paper-snap"
    write(folder / "trades.jsonl", [fill(FIFTEEN, "15m", START + 20)])
    account = open_split(folder, Paper, ("15m",))
    assert set(account.accounts) == {"15m"} and FIFTEEN in account.open
    assert not (folder / "5m").exists()


def test_calls_go_to_the_window_lengths_own_account(tmp_path):
    accounts = ByHorizon({h: Paper(tmp_path / h) for h in ("5m", "15m")})

    def market(slug, h, length):
        return WindowMarket(slug, h, START, START + length, 60_000.0, None,
                            "MARKET_STATUS_OPEN", 0.095, 0.01, 0.01, 0.38, 0.40)

    assert accounts.consider(START + 30, market(FIVE, "5m", 300), 0.6)
    assert accounts.consider(START + 30, market(FIFTEEN, "15m", 900), 0.6)
    assert set(accounts.get("5m").open) == {FIVE} and set(accounts.get("15m").open) == {FIFTEEN}
    assert set(accounts.open) == {FIVE, FIFTEEN} and accounts.traded == {FIVE, FIFTEEN}
    assert accounts.settle(FIVE, "up", START + 310).won
    summary = accounts.summary()
    assert summary["5m"]["trades"] == 1 and summary["15m"]["trades"] == 0
    assert summary["5m"]["equity"] != summary["15m"]["equity"]  # each its own balance
    assert ByHorizon({"15m": Paper(tmp_path / "x")}).consider(
        START + 30, market(FIVE, "5m", 300), 0.6) is None  # no 5-minute account: no trade
