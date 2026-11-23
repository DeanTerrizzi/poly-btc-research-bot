from datetime import UTC, date, datetime

import pytest

from polybtc.research import (
    Bet,
    Instrument,
    kalshi_market,
    polymarket,
    rule_follow,
    rule_late,
    same_end_pairs,
    stats,
    streak_rates,
)

END = 1_794_978_900  # 2026-11-18 05:15 UTC
DAY = date(2026, 11, 18)


def day_of(t):
    return datetime.fromtimestamp(t, UTC).date()


def inst(venue, h, strike, outcome, prices, key=None, length=900):
    return Instrument(venue, h, key or f"{venue}-{h}-{strike}", END - length, END, strike,
                      outcome, prices)


def test_polymarket_and_kalshi_rows_become_instruments():
    pm = polymarket({"slug": "s", "h": "15m", "start": END - 900, "end": END, "to_beat": 100.0,
                     "outcome": "up", "prices": [[END - 120, 0.6, 0.41], [END - 60, 1, 0]]})
    assert pm.prices == {END - 60: (0.6, 0.41)}  # the point labeled with the last minute is gone
    k = kalshi_market({"ticker": "K", "start": END - 900, "end": END, "strike": 100.0,
                       "outcome": "down", "candles": [[END - 60, 0.58, 0.6, 5.0]]})
    assert k.prices[END - 60] == (0.6, pytest.approx(0.42))


def test_identical_bets_cheaper_than_a_dollar_are_a_sure_profit():
    m = END - 300
    pm = inst("polymarket", "15m", 100.0, "up", {m: (0.40, 0.62)})
    k = inst("kalshi", "15m", 100.0, "up", {m: (0.45, 0.52)})
    r = same_end_pairs([pm, k], day_of)["Kalshi 15m vs PM 15m"]
    # PM Up 0.40 + fee 0.0228, plus Kalshi Down 0.52 + fee 0.0175: 0.9603
    assert r["sure"] == 1 and r["best"][0] == pytest.approx(1 - 0.9603, abs=1e-4)
    bet = r["bets"][0]
    assert bet.payout == 1.0 and bet.pnl == pytest.approx(0.0397, abs=1e-4)


def test_lower_strike_up_plus_higher_strike_down_pays_two_in_between():
    m = END - 120
    low = inst("polymarket", "15m", 100.0, "up", {m: (0.45, 0.56)})
    high = inst("polymarket", "5m", 110.0, "down", {m: (0.30, 0.48)}, length=300)
    r = same_end_pairs([low, high], day_of)["PM 15m vs PM 5m"]
    assert r["sure"] == 1
    assert r["bets"][0].payout == 2.0  # ended between the two starting prices: both legs win


def test_no_sure_profit_when_the_pair_costs_a_dollar_or_more():
    m = END - 120
    pm = inst("polymarket", "15m", 100.0, "up", {m: (0.55, 0.47)})
    k = inst("kalshi", "15m", 100.0, "up", {m: (0.56, 0.46)})
    r = same_end_pairs([pm, k], day_of)["Kalshi 15m vs PM 15m"]
    assert r["moments"] == 1 and r["sure"] == 0 and r["bets"] == []


def test_stats_cluster_by_window():
    bets = [Bet(DAY, "a", 0.5, 1.0), Bet(DAY, "a", 0.5, 1.0), Bet(DAY, "b", 0.5, 0.0)]
    s = stats(bets)
    assert s["n"] == 3 and s["windows"] == 2
    assert s["mean"] == pytest.approx(1 / 6)
    assert stats([]) is None


def test_late_favourite_buys_once_per_window():
    w = inst("polymarket", "5m", 100.0, "up", {END - 60: (0.92, 0.09)}, length=300)
    bets = rule_late([w], 0.90, 0.99, 60, day_of)
    assert len(bets) == 1 and bets[0].payout == 1.0
    assert bets[0].cost == pytest.approx(0.92 + 0.095 * 0.92 * 0.08)


def test_follow_the_other_venue():
    m = END - 300
    pm = inst("polymarket", "15m", 100.0, "up", {m: (0.40, 0.62)})
    k = inst("kalshi", "15m", 100.0, "up", {m: (0.55, 0.47)})  # Kalshi says Up is worth ~54c
    bets = rule_follow([pm], {END: k}, 0.05, day_of)
    assert len(bets) == 1 and bets[0].cost == pytest.approx(0.40 + 0.095 * 0.4 * 0.6)
    assert rule_follow([pm], {END: k}, 0.20, day_of) == []


def test_streak_rates():
    a = Instrument("polymarket", "5m", "a", END - 600, END - 300, 1.0, "up", {})
    b = Instrument("polymarket", "5m", "b", END - 300, END, 1.0, "up", {})
    assert streak_rates([a, b]) == {"5m": {"n": 1, "same": 1.0}}


def test_maker_returns_settle_each_trade(tmp_path):
    import json as _json

    from polybtc.research import maker_returns

    folder = tmp_path / "history" / "kalshi-trades"
    folder.mkdir(parents=True)
    # One window that ended Up: takers bought 100 Yes at 0.40 (they won) and 50 No at 0.95
    # late (they lost)
    row = {"ticker": "K", "end": 1, "outcome": "up",
           "trades": {"yes": {"early": {"0.400": 100.0}, "late": {}},
                      "no": {"early": {}, "late": {"0.950": 50.0}}}}
    (folder / "2026-11-17.jsonl").write_text(_json.dumps(row) + "\n")
    m = maker_returns(tmp_path)
    everything = next(r for r in m["rows"] if r["phase"] == "all" and r["bucket"] == "all")
    # makers: sold Yes at 0.40 that paid 1 (-60), sold No at 0.95 that paid 0 (+47.5)
    assert everything["contracts"] == 150
    assert everything["maker"] == pytest.approx((-60 + 47.5) / 150)
    late = next(r for r in m["rows"] if r["phase"] == "late" and r["bucket"] == "all")
    assert late["maker"] == pytest.approx(0.95)
    fee = (0.07 * 0.4 * 0.6 * 100 + 0.07 * 0.95 * 0.05 * 50) / 150
    assert everything["taker"] == pytest.approx(-everything["maker"] - fee)


def test_follow_kalshis_bid_is_more_cautious_than_its_midpoint():
    m = END - 120
    pm = inst("polymarket", "15m", 100.0, "up", {m: (0.50, 0.52)})
    k = inst("kalshi", "15m", 100.0, "up", {m: (0.58, 0.46)})  # Up bid 0.54, ask 0.58
    # midpoint 0.56 beats 0.50 + fee 0.024 by 3.6c; the bid, 0.54, by 1.6c
    assert len(rule_follow([pm], {END: k}, 0.03, day_of)) == 1
    assert rule_follow([pm], {END: k}, 0.03, day_of, fair_value="bid") == []
    assert len(rule_follow([pm], {END: k}, 0.01, day_of, fair_value="bid")) == 1
    assert rule_follow([pm], {END: k}, 0.01, day_of, fair_value="bid", max_left=60) == []


def test_a_5_minute_report_has_no_kalshi_and_still_reads():
    """Kalshi lists only 15-minute windows: a 5-minute report leaves it out, and says so."""
    from polybtc.research import render

    summary = {"horizon": "5m", "days": {"count": 3, "first": "2026-11-18", "last": "2026-11-20",
                                         "explore": ["2026-11-18", "2026-11-19"],
                                         "check": ["2026-11-20", "2026-11-20"]},
               "markets": {"polymarket": {"5m": 864}, "kalshi": None}, "strikes_match": None,
               "theta": 0.095, "pairs": [], "rules": [], "price_levels": [],
               "streaks": {"5m": {"same": 0.5, "n": 860}}, "brier_15m": None, "makers": None}
    text = render(summary)
    assert "Polymarket 864 5m" in text and "only 15-minute windows" in text
    assert "starting prices identical" not in text
