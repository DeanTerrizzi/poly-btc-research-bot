import json
from datetime import date

import pytest

from polybtc import timing

START = 1_794_960_000  # 2026-11-18 00:00 UTC = 7 pm Tuesday in New York


def write_windows(data, day, rows):
    folder = data / "history" / "windows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_labels():
    assert timing.price_bucket(0.02) == "0-5c" and timing.price_bucket(0.99) == "95-100c"
    assert timing.price_bucket(0.5) == "50-60c"
    assert timing.group_of(0.85) == "favourite (80c+)" and timing.group_of(0.1).startswith("long")
    assert timing.block_of(19) == "4-8 pm" and timing.phase_of("15m", 2).startswith("late")
    assert timing.role_of(0.62) == "favourite" and timing.role_of(0.38) == "underdog"


def test_every_purchase_both_sides_after_the_fee(tmp_path):
    rows = []
    for d in range(3):
        start = START + d * 86400
        rows.append((date(2026, 11, 18 + d), {
            "slug": f"cpc-btc-updown-5m-2026-11-{18 + d}-0000z", "h": "5m", "start": start,
            "end": start + 300, "outcome": "up", "fee": 0.095, "to_beat": 1.0,
            # Up costs 0.60 and Down 0.42 at every minute
            "prices": [[start + 60 * k, 0.60, 0.42] for k in range(5)]}))
    for day, w in rows:
        write_windows(tmp_path, day, [w])
    bets, days = timing.build(tmp_path, say=lambda line: None)
    assert days["count"] == 3 and len(bets) == 3 * 4 * 2  # 3 windows, 4 minutes, 2 sides
    up = next(b for b in bets if b.price == 0.60)
    assert up.won and up.pnl == pytest.approx(1 - 0.60 - 0.023)  # $0.228 on 10 -> $0.23
    assert up.hour == 19 and up.weekday == 1 and up.left == 4  # Tuesday evening in New York
    down = next(b for b in bets if b.price == 0.42)
    assert not down.won and down.pnl == pytest.approx(-0.42 - 0.023)
    s = timing.analyze(tmp_path, say=lambda line: None)
    cells = {tuple(c["labels"]): c for c in s["tables"]["5m"]["left_role"]["cells"]}
    fav = cells[("4 min left", "favourite")]
    assert fav["all"]["n"] == 3 and fav["all"]["mean"] == pytest.approx(1 - 0.60 - 0.023)
    assert fav["explore"]["n"] == 2 and fav["check"]["n"] == 1
    assert s["search"]["slices"] == 0  # too few purchases to judge anything


def test_a_slice_is_sure_only_with_enough_behind_it():
    good = {"n": 500, "windows": 200, "mean": 0.01, "se2": 0.004}
    assert timing.sure(good)
    assert not timing.sure({**good, "se2": 0.02})
    assert not timing.sure({**good, "n": 100})
    assert not timing.sure(None)


def test_report_without_history(tmp_path):
    s = timing.analyze(tmp_path, say=lambda line: None)
    assert "polybtc-history" in timing.render(s)
