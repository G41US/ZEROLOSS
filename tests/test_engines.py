import time

import pytest

from zeroloss import narrative, review
from zeroloss.autopsy import autopsy, graduation_drop, phase, report_text
from zeroloss.db import DB
from zeroloss.trader import Trader, fill, proceeds, tilt_until

CLEAN = {
    "top10_pct": 12.0, "dev_pct": 1.5, "dev_sold_10m": False, "age_h": 0.3, "new_ath": True,
    "block0_buyers": 1, "max_shared_funder": 1, "known_rugger": False, "deployer_dead_ratio": 0.0,
    "curve_pct": 40.0, "data_age_s": 2, "top4_volume_share": 0.3, "buy_sell_ratio": 2.0,
    "socials": ["twitter"], "deployer_seen": True,
}


# ---- autopsy / curve phase ----
def test_clean_token_is_valid_setup():
    a = autopsy(CLEAN)
    assert a["verdict"] == "VALID_SETUP" and a["score_0_10"] >= 7 and not a["red_flags"]


def test_rule_fail_is_always_skip():
    a = autopsy({**CLEAN, "top10_pct": 38})
    assert a["verdict"] == "SKIP" and a["red_flags"][0].endswith("FAIL")


def test_soft_flags_downgrade_to_watch():
    a = autopsy({**CLEAN, "top4_volume_share": 0.8, "socials": [], "deployer_seen": False})
    assert a["verdict"] == "WATCH" and "fake volume" in a["red_flags"][0]


def test_phases():
    assert [phase(p) for p in (5, 20, 69.9, 70, 100)] == ["0-20", "20-70", "20-70", "70-100", "GRAD"]
    assert autopsy({**CLEAN, "graduated": True})["verdict"] == "SKIP"


def test_graduation_math():
    assert graduation_drop(0) == 0
    assert graduation_drop(206_900_000) == pytest.approx(0.75)  # top 5 dump = pool size -> price /4


def test_graduation_zone_needs_module_approval():
    hi = {**CLEAN, "curve_pct": 90, "big_holders": [], "top5_tokens": 20_000_000}
    assert autopsy(hi)["verdict"] == "VALID_SETUP" and "drop" in autopsy(hi)["math"]
    assert autopsy({**hi, "top5_tokens": 150_000_000})["verdict"] == "SKIP"
    assert autopsy({**hi, "big_holders": [("RUG", 3.0, False, True)]})["verdict"] == "SKIP"


def test_report_never_says_buy():
    text = report_text("TEST", "MINT", autopsy(CLEAN)).lower()
    verdict = [l for l in text.splitlines() if l.startswith("verdict")][0]
    assert verdict == "verdict: valid setup" and len(text.split()) < 150


# ---- narrative ----
def test_narrative_buckets_and_tag():
    assert [narrative.bucket(h) for h in (None, 0.2, 1, 5, 13)] == ["none", "0-30m", "30m-3h", "3-12h", "12h+"]
    items = [{"meme": "penguin walks", "tickers": ["$PENGU"], "started_hours_ago": 1}]
    now = time.time()
    assert narrative.tag(now, items, "pengu", "", now) == "30m-3h"
    assert narrative.tag(now, items, "X", "the penguin coin", now) == "30m-3h"
    assert narrative.tag(now - 12 * 3600, items, "PENGU", "", now) == "12h+"
    assert narrative.tag(now, items, "DOG", "dog", now) == "none"
    assert narrative.SIZE["12h+"] == 0


# ---- paper trader / journal / tilt ----
@pytest.fixture
def trader(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_START_SOL", "1.0")
    alerts = []
    t = Trader(DB(path=str(tmp_path / "t.db")), alerts.append)
    t.alerts = alerts
    return t


NOON = 1796641200  # 2026-12-07 12:00 Lagos (daytime)


def test_paper_fees_cost_money():
    from zeroloss.trader import PRIO
    assert proceeds(fill(1.0, 1e-7), 1e-7) == pytest.approx((1 - PRIO) * (1 - 0.015) ** 2 * (1 - 0.03) / 1.03 - PRIO)
    # PumpSwap is far cheaper than the curve: a flat round trip loses ~2.5% less on 1 SOL
    assert proceeds(fill(1.0, 1e-7, True), 1e-7, True) > proceeds(fill(1.0, 1e-7), 1e-7) + 0.05


def test_paper_trade_lifecycle(trader):
    t = trader.enter("M", "TEST", 1e-7, "why", "20-70", "none", 1.0, NOON)
    assert t and t["size_sol"] == pytest.approx(0.02)  # 2% of 1 SOL
    assert trader.enter("M", "TEST", 1e-7, "why", "20-70", "none", 1.0, NOON) is None  # no double entry
    trader.on_price("M", 2e-7, NOON + 60)   # 2x -> half off
    assert t["took_half"] == 1 and "M" in trader.mints()
    trader.on_price("M", 0.6e-7, NOON + 120)  # -40% -> stop
    assert "M" not in trader.mints()
    row = trader.db.run("select pnl_sol, closed, reason_out from trades")[0]
    assert row[1] == NOON + 120 and row[2] == "stop -35%"
    assert row[0] == pytest.approx(proceeds(t["tokens"] if False else fill(0.02, 1e-7) / 2, 2e-7)
                                   + proceeds(fill(0.02, 1e-7) / 2, 0.6e-7) - 0.02)


def test_tilt_guard_after_loss(trader):
    trader.enter("A", "A", 1e-7, "", "20-70", "none", 1.0, NOON)
    trader.on_price("A", 0.5e-7, NOON + 10)  # loss
    assert "TILT GUARD" in trader.alerts[-1]
    assert trader.enter("B", "B", 1e-7, "", "20-70", "none", 1.0, NOON + 600) is None
    assert trader.enter("B", "B", 1e-7, "", "20-70", "none", 1.0, NOON + 3700) is not None
    assert tilt_until([(100, 1.0), (200, -1.0)]) == 3800


def test_kill_switch_and_night_block(trader):
    trader.db.set("kill", "1")
    assert trader.enter("A", "A", 1e-7, "", "20-70", "none", 1.0, NOON) is None
    trader.db.set("kill", "0")
    assert trader.enter("A", "A", 1e-7, "", "20-70", "none", 1.0, NOON - 6 * 3600) is None  # 06:00 Lagos
    assert trader.enter("A", "A", 1e-7, "", "20-70", "none", 0.0, NOON) is None  # 12h+ narrative = size 0


def test_position_cap(trader):
    for i in range(5):
        assert trader.enter(f"M{i}", "X", 1e-7, "", "20-70", "none", 1.0, NOON)
    assert trader.enter("M9", "X", 1e-7, "", "20-70", "none", 1.0, NOON) is None


def test_open_positions_survive_restart(trader):
    trader.enter("M", "TEST", 1e-7, "", "20-70", "none", 1.0, NOON)
    again = Trader(trader.db, print)
    assert again.mints() == {"M"} and again.live is False


# ---- weekly review ----
def test_review_stats():
    trades = [
        {"opened": NOON, "size_sol": 0.02, "pnl_sol": 0.007, "curve_phase": "20-70", "narrative_age": "none", "rule_broken": 0, "symbol": "A"},
        {"opened": NOON, "size_sol": 0.02, "pnl_sol": -0.007, "curve_phase": "70-100", "narrative_age": "none", "rule_broken": 0, "symbol": "B"},
    ]
    s = review.stats(trades)
    assert s["by_hour"]["12:00"] == {"n": 2, "win_rate": 0.5, "avg_R": 0.0}
    assert s["by_curve_phase"]["20-70"]["avg_R"] == 1.0
    assert s["worst_3"][0]["symbol"] == "B"
    assert review.report([], "paper").endswith("no closed trades this week.")


def test_live_order_signs_locally_and_never_leaks_key(trader, monkeypatch, capsys):
    import io
    from solders.hash import Hash
    from solders.keypair import Keypair
    from solders.message import MessageV0
    from solders.system_program import TransferParams, transfer
    from solders.transaction import VersionedTransaction
    from zeroloss import trader as tr

    kp = Keypair()
    monkeypatch.setenv("BOT_WALLET_KEY", str(kp))
    ix = transfer(TransferParams(from_pubkey=kp.pubkey(), to_pubkey=Keypair().pubkey(), lamports=1))
    unsigned = VersionedTransaction.from_bytes(bytes(VersionedTransaction(
        MessageV0.try_compile(kp.pubkey(), [ix], [], Hash.default()), [kp])))
    sent = {}
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(bytes(unsigned)))
    monkeypatch.setattr(tr, "rpc", lambda m, p: sent.setdefault(m, p) and "SIG")
    assert trader._order("buy", "MINT", 0.01, True) == "SIG"
    import base64
    tx = VersionedTransaction.from_bytes(base64.b64decode(sent["sendTransaction"][0]))
    assert tx.verify_with_results() == [True]
    trader.db.set("kill", "1")
    with pytest.raises(RuntimeError):
        trader._order("sell", "MINT", "100%", False)
    assert str(kp) not in capsys.readouterr().out + "".join(trader.alerts)


def test_odd_feed_messages_never_crash(tmp_path, monkeypatch):
    import asyncio
    import zeroloss.scanner as s
    monkeypatch.setattr(s, "ROOT", tmp_path)
    app = s.App()

    class WS:
        async def send(self, _):
            pass

    good = {"txType": "create", "mint": "M", "traderPublicKey": "D", "bondingCurveKey": "B",
            "vTokensInBondingCurve": 1.07e9, "marketCapSol": 30}
    for m in [{"txType": "create", "mint": "X", "pool": "bonk"}, good,
              {"txType": "buy", "mint": "M"}, {"txType": "sell", "mint": "M", "traderPublicKey": "D"},
              {"message": "Successfully subscribed"}]:
        asyncio.run(app.on_message(WS(), m))
    assert set(app.tracked) == {"M"} and app.tracked["M"].sells == 1


def test_trade_event_decode_and_slots():
    import base64, struct
    from solders.keypair import Keypair
    from zeroloss import pumplogs
    from zeroloss.scanner import Token
    mint, user = Keypair().pubkey(), Keypair().pubkey()
    body = struct.pack("<32sQQ?32sqQQQQ", bytes(mint), 500_000_000, 22_103_412_112_832, True, bytes(user),
                       0, 37_000_000_000, 752_226_408_547_147, 7_000_000_000, 472_000_000_000_000)
    line = "Program data: " + base64.b64encode(pumplogs.TRADE_EVENT + body + b"\0" * 64).decode()
    note = {"params": {"result": {"context": {"slot": 7}, "value": {"err": None, "logs": ["Program log: x", line]}}}}
    [t] = pumplogs.trades(note)
    assert t["mint"] == str(mint) and t["txType"] == "buy" and t["slot"] == 7
    assert t["vTokensInBondingCurve"] == pytest.approx(752_226_408.547147)
    assert t["marketCapSol"] == pytest.approx(37 / 752_226_408.547147 * 1e9)
    assert pumplogs.trades({"params": {"result": {"value": {"err": {"x": 1}, "logs": [line]}}}}) == []

    tok = Token({"mint": "M", "traderPublicKey": "DEV", "bondingCurveKey": "BC",
                 "vTokensInBondingCurve": 1.04e9, "initialBuy": 30_000_000, "marketCapSol": 30}, set())
    tok.on_trade({"traderPublicKey": "DEV", "txType": "buy", "tokenAmount": 30_000_000, "slot": 100})  # create tx
    tok.on_trade({"traderPublicKey": "SNIPER", "txType": "buy", "tokenAmount": 5e6, "slot": 100})
    tok.on_trade({"traderPublicKey": "LATE", "txType": "buy", "tokenAmount": 5e6, "slot": 101})
    tok.on_trade({"traderPublicKey": "DEV", "txType": "sell", "tokenAmount": 10_000_000, "slot": 102})
    s = tok.snapshot()
    assert s["block0_buyers"] == 1 and s["dev_pct"] == pytest.approx(2.0) and s["dev_sold_10m"]


def test_copy_mode_mirrors_wallet(tmp_path, monkeypatch):
    import asyncio
    import zeroloss.scanner as s
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(s.time, "time", lambda: NOON)
    app = s.App()
    W = "G2nZaVMQmRQrRqq1Hpvdf45xUJDMgKejV47DBLmE7q4a"
    out = []
    monkeypatch.setattr(s, "alert", out.append)
    asyncio.run(app.cmd(f"/copy {W}"))
    asyncio.run(app.cmd("/copy notawallet"))
    assert app.copy_wallets == {W} and app.db.get("copy_wallets") == W and "Send:" in out[-1]
    buy = {"mint": "M", "side": "buy", "price": 40 / 1e9, "venue": "pumpswap", "tokens": 1, "sol": 1}
    asyncio.run(app.copy(buy, W))
    asyncio.run(app.copy(buy, W))  # adding to their bag: no second entry
    [t] = [p for p in app.trader.open.values() if p["mode"] == "copy"]
    assert t["size_sol"] == pytest.approx(0.02) and t["curve_phase"] == "GRAD"
    assert t["entry"] == pytest.approx(40 / 1e9 * 1.05)  # we fill after them, worse
    asyncio.run(app.copy({**buy, "side": "sell", "price": 60 / 1e9}, W))
    assert not app.trader.open
    row = app.trader.db.run("select mode, reason_out, pnl_sol from trades")[0]
    assert row[0] == "copy" and row[1].endswith("sold") and row[2] > 0


def test_no_duplicate_position_across_instances(trader):
    other = Trader(trader.db, print)  # second instance during a deploy overlap
    assert trader.enter("M", "X", 1e-7, "", "20-70", "none", 1.0, NOON)
    assert other.enter("M", "X", 1e-7, "", "20-70", "none", 1.0, NOON) is None
    other.reload()
    assert other.mints() == {"M"}


def test_variants_wait_entry_and_smart_exits(tmp_path, monkeypatch):
    import asyncio
    import zeroloss.scanner as s
    from zeroloss.autopsy import autopsy
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(s, "alert", lambda *_: None)
    app = s.App()
    app.trader.alert = lambda *_: None

    def tok(mint):
        t = s.Token({"mint": mint, "symbol": mint, "traderPublicKey": "D", "bondingCurveKey": "B",
                     "vTokensInBondingCurve": 8e8, "marketCapSol": 40}, set())
        return t

    a8 = {**autopsy(CLEAN), "score_0_10": 8}
    held, spiked = tok("HELD"), tok("SPIKE")
    asyncio.run(app.on_valid(held, a8, NOON))
    asyncio.run(app.on_valid(spiked, a8, NOON))
    modes = lambda m: sorted(p["mode"] for p in app.trader.open.values() if p["mint"] == m)
    assert modes("HELD") == ["paper"]                      # A enters at once
    spiked.mcap = 30                                         # dumped 25% within 90 s
    asyncio.run(app.run_pending(NOON + 60))
    assert modes("HELD") == ["paper"]                      # B/C wait the full 90 s
    asyncio.run(app.run_pending(NOON + 95))
    assert modes("HELD") == ["B", "paper"]                 # C is off; D needs score 9
    assert modes("SPIKE") == ["paper"]                     # spike: no wait-entry account bought

    t = app.trader
    p0 = 40 / 1e9
    t.on_price("HELD", p0 * 2, NOON + 200)                 # 2x: everyone takes half
    t.on_price("HELD", p0 * 3, NOON + 300)                 # new peak
    t.on_price("HELD", p0 * 2.05, NOON + 400)              # 32% off peak: only C trails out
    assert modes("HELD") == ["B", "paper"]
    t.time_stops(NOON + 400 + 1801)                        # C/D time stop only; A and B keep rules
    assert modes("HELD") == ["B", "paper"]


def test_time_stop_closes_frozen_smart_positions(trader):
    t = trader.enter("F", "F", 1e-7, "", "20-70", "none", 1.0, NOON, "C")
    trader.enter("F", "F", 1e-7, "", "20-70", "none", 1.0, NOON, "paper")
    trader.time_stops(NOON + 1000)
    assert {p["mode"] for p in trader.open.values()} == {"C", "paper"}
    trader.time_stops(NOON + 1801)
    assert {p["mode"] for p in trader.open.values()} == {"paper"}
    assert trader.db.run("select reason_out from trades where mode = 'C'")[0][0] == "time stop 30m"


def test_compare_accounts():
    from zeroloss.review import compare
    out = compare([("paper", 1, -0.008, 0.02), ("C", 1, 0.01, 0.02), ("C", None, None, 0.02), ("copy", None, None, 0.02)])
    lines = out.splitlines()
    assert lines[1].startswith("C wait+smart exits: +0.0100 SOL | 1 closed, 100% wins") and "1 open" in lines[1]
    assert "Copy wallets: no closed trades" in out


def test_profile_habits():
    from zeroloss.profile import profile, text
    T = lambda ts, mint, side, sol, tok, venue="pumpswap": {"ts": NOON + ts, "mint": mint, "side": side, "sol": sol,
                                                            "tokens": tok, "price": sol / tok, "venue": venue}
    trades = [T(0, "A", "buy", 1, 1e6), T(600, "A", "sell", 1.5, 1e6),             # 1.5x win, 10 min
              T(0, "B", "buy", 1, 1e6), T(60, "B", "sell", 0.7, 1e6),              # 0.7x loss, 1 min
              T(0, "C", "buy", 2, 1e6), T(30, "C", "buy", 2, 1e6),                 # scaled in, still holding
              T(0, "OLD", "sell", 5, 1e6, "other")]                                # bought before the window: ignored
    p = profile(trades, 1)
    assert p["tokens"] == 3 and p["closed"] == 2 and p["win_rate"] == 0.5 and p["pnl_sol"] == pytest.approx(0.2)
    assert p["hold_min"] == {"win_median": 10.0, "loss_median": 1.0}
    assert p["exit_multiple"]["win_median"] == 1.5 and p["exit_multiple"]["worst"] == 0.7
    assert p["venues"] == {"pumpswap": 3} and "Win rate 50%" in text("WALLET", p)


def test_copy_cannot_beat_a_sniper(tmp_path, monkeypatch):
    """A sniper's own fill is far below the price after its buy: copy mode must pay the post-trade price."""
    import asyncio
    import zeroloss.scanner as s
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(s.time, "time", lambda: NOON)
    app = s.App()
    app.trader.alert = lambda *_: None
    tok = s.Token({"mint": "SN", "symbol": "SN", "traderPublicKey": "D", "bondingCurveKey": "B",
                   "vTokensInBondingCurve": 8e8, "marketCapSol": 60}, set())
    app.tracked["SN"] = tok
    asyncio.run(app.copy({"mint": "SN", "side": "buy", "price": 30 / 1e9, "venue": "pump curve", "tokens": 1, "sol": 1}, "W"))
    [p] = app.trader.open.values()
    assert p["entry"] == pytest.approx(60 / 1e9 * 1.05)
