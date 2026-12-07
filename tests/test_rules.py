from datetime import datetime, timezone

import pytest

from zeroloss.rules import (RULES, SCANNER_RULES, evaluate, exit_action,
                            position_size, trading_allowed)
from zeroloss.scanner import Token, curve_pct

GOOD = {
    "top10_pct": 18.0, "dev_pct": 2.1, "dev_sold_10m": False, "age_h": 0.5,
    "new_ath": True, "block0_buyers": 2, "max_shared_funder": 3,
    "known_rugger": False, "deployer_dead_ratio": 0.2, "curve_pct": 40.0,
    "data_age_s": 5,
}


def test_clean_token_passes_every_rule():
    passed, check = evaluate(GOOD)
    assert passed and set(check) == set(RULES)


@pytest.mark.parametrize("field,value,rule", [
    ("top10_pct", 25.1, "top10"),
    ("dev_pct", 5.5, "dev"),
    ("dev_sold_10m", True, "dev"),
    ("block0_buyers", 4, "block0"),
    ("max_shared_funder", 8, "funder"),
    ("known_rugger", True, "rugger_list"),
    ("deployer_dead_ratio", 0.6, "deployer_history"),
    ("curve_pct", 14.9, "curve"),
    ("curve_pct", 80.1, "curve"),
])
def test_each_rule_fails_on_its_limit(field, value, rule):
    passed, check = evaluate({**GOOD, field: value})
    assert not passed and check[rule][0] is False


def test_limits_are_inclusive():
    t = {**GOOD, "top10_pct": 25, "dev_pct": 5, "block0_buyers": 3, "curve_pct": 15}
    assert evaluate(t)[0]


def test_old_token_needs_new_ath():
    assert not evaluate({**GOOD, "age_h": 7, "new_ath": False})[0]
    assert evaluate({**GOOD, "age_h": 7, "new_ath": True})[0]


def test_graduation_override_allows_high_curve():
    assert evaluate({**GOOD, "curve_pct": 95, "grad_ok": True})[0]


def test_missing_data_fails_never_passes():
    passed, check = evaluate({**GOOD, "top10_pct": None})
    assert not passed and check["top10"] == (False, "no data: top10_pct")


@pytest.mark.parametrize("age", [31, None])
def test_stale_or_unknown_data_age_is_skip(age):
    passed, check = evaluate({**GOOD, "data_age_s": age})
    assert not passed and "stale" in check


def test_scanner_subset_ignores_autopsy_fields():
    t = {**GOOD, "max_shared_funder": None, "deployer_dead_ratio": None}
    assert evaluate(t, SCANNER_RULES)[0]


@pytest.mark.parametrize("hour_utc,allowed", [(23, True), (0, False), (6, False), (7, True)])
def test_night_block_is_lagos_time(hour_utc, allowed):
    # Lagos = UTC+1: 00:00 UTC is 01:00 Lagos (blocked), 07:00 UTC is 08:00 (open)
    assert trading_allowed(datetime(2026, 12, 7, hour_utc, tzinfo=timezone.utc)) is allowed


def test_position_size_and_caps():
    assert position_size(100, 0) == 2
    assert position_size(100, 5) == 0
    assert position_size(10, 1, live=True) == pytest.approx(0.2)
    assert position_size(10, 2, live=True) == 0


@pytest.mark.parametrize("price,took_half,action", [
    (0.65, False, "SELL_ALL"), (0.66, False, "HOLD"),
    (2.0, False, "SELL_HALF"), (2.0, True, "HOLD"), (0.5, True, "SELL_ALL"),
])
def test_exits(price, took_half, action):
    assert exit_action(1.0, price, took_half) == action


def test_curve_pct():
    assert curve_pct(1_073_000_000) == 0
    assert curve_pct(279_900_000) == 100
    assert curve_pct(1_073_000_000 - 793_100_000 / 2) == pytest.approx(50)


def test_token_tracks_dev_sell_and_early_buyers():
    tok = Token({"mint": "M", "traderPublicKey": "DEV", "bondingCurveKey": "BC",
                 "vTokensInBondingCurve": 1_000_000_000, "initialBuy": 30_000_000,
                 "marketCapSol": 30}, ruggers={"DEV"})
    tok.on_trade({"traderPublicKey": "A", "txType": "buy", "vTokensInBondingCurve": 9.9e8, "marketCapSol": 31})
    tok.on_trade({"traderPublicKey": "DEV", "txType": "sell", "newTokenBalance": 0,
                  "vTokensInBondingCurve": 9.95e8, "marketCapSol": 29})
    s = tok.snapshot()
    assert s["block0_buyers"] == 1 and s["dev_sold_10m"] and s["dev_pct"] == 0
    assert s["known_rugger"] and not s["new_ath"]


def test_status_page_escapes_token_names(tmp_path):
    import sqlite3
    from zeroloss.status import render
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("create table tokens (ts real, mint text, symbol text, curve_pct real,"
                " top10_pct real, dev_pct real, passed int, reasons text)")
    con.execute("insert into tokens values (0,'M','<script>x</script>',40,NULL,1,0,'curve: <b>')")
    con.commit()
    page = render(db)
    assert "<script>x" not in page and "&lt;script&gt;" in page and "&lt;b&gt;" in page


def test_alert_never_raises(monkeypatch):
    from zeroloss import telegram
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    telegram.alert("x")  # no token: silent no-op
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bad")
    monkeypatch.setattr(telegram, "_call", lambda *a, **k: 1 / 0)
    telegram.alert("x")  # API failure: logged, not raised
