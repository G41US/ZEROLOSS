"""ZEROLOSS rule engine. Every rule is a pure function of a token snapshot dict.

A missing field (None) fails the rule with "no data" — unknown is never a pass.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

LAGOS = ZoneInfo("Africa/Lagos")
MAX_RISK = 0.02          # rule 1: 2% of account per trade
MAX_OPEN, LIVE_MAX_OPEN = 5, 2
STALE_S = 30


def _rule(keys, test, msg):
    def check(t):
        missing = [k for k in keys if t.get(k) is None]
        if missing:
            return False, "no data: " + ", ".join(missing)
        return bool(test(t)), msg(t)
    return check


RULES = {
    # rule 2
    "top10": _rule(["top10_pct"], lambda t: t["top10_pct"] <= 25,
                   lambda t: f"top 10 hold {t['top10_pct']:.1f}% (max 25)"),
    # rule 3
    "dev": _rule(["dev_pct", "dev_sold_10m"], lambda t: t["dev_pct"] <= 5 and not t["dev_sold_10m"],
                 lambda t: f"dev {t['dev_pct']:.1f}% (max 5), sold in 10m: {t['dev_sold_10m']}"),
    # rule 4
    "age": _rule(["age_h", "new_ath"], lambda t: t["age_h"] <= 6 or t["new_ath"],
                 lambda t: f"age {t['age_h']:.1f}h, new ATH: {t['new_ath']}"),
    # rule 5
    "block0": _rule(["block0_buyers"], lambda t: t["block0_buyers"] <= 3,
                    lambda t: f"{t['block0_buyers']} block-0 buyers (max 3)"),
    "funder": _rule(["max_shared_funder"], lambda t: t["max_shared_funder"] < 8,
                    lambda t: f"{t['max_shared_funder']} early buyers share a funder (max 7)"),
    # rule 6
    "rugger_list": _rule(["known_rugger"], lambda t: not t["known_rugger"],
                         lambda t: "deployer/funder in known_ruggers.csv" if t["known_rugger"] else "not a known rugger"),
    "deployer_history": _rule(["deployer_dead_ratio"], lambda t: t["deployer_dead_ratio"] <= 0.5,
                              lambda t: f"{t['deployer_dead_ratio']:.0%} of deployer's launches died <2h"),
    # rule 7
    "curve": _rule(["curve_pct"], lambda t: 15 <= t["curve_pct"] <= 80 or bool(t.get("grad_ok")),
                   lambda t: f"curve {t['curve_pct']:.1f}% (need 15-80)"),
}

# What the read-only scanner can see from the live feed + Helius.
# funder / deployer_history need wallet tracing: that's the Autopsy engine.
SCANNER_RULES = ["top10", "dev", "age", "block0", "rugger_list", "curve"]


def evaluate(t, rules=None):
    """-> (passed, {rule: (ok, reason)}). Stale data (>30 s) fails everything."""
    if t.get("data_age_s") is None or t["data_age_s"] > STALE_S:
        return False, {"stale": (False, f"data age {t.get('data_age_s')}s (max {STALE_S})")}
    check = {name: RULES[name](t) for name in (rules or RULES)}
    return all(ok for ok, _ in check.values()), check


def trading_allowed(now: datetime) -> bool:
    """Hard rule: no trades 01:00-08:00 Africa/Lagos. `now` must be tz-aware."""
    return not 1 <= now.astimezone(LAGOS).hour < 8


def position_size(account, open_positions, live=False):
    """Rule 1. Returns 0 when the position cap is hit."""
    cap = LIVE_MAX_OPEN if live else MAX_OPEN
    return 0.0 if open_positions >= cap else account * MAX_RISK


def exit_action(entry, price, took_half):
    """Rule 8: stop at -35%, take 50% off at 2x. -> SELL_ALL | SELL_HALF | HOLD"""
    if price <= entry * 0.65:
        return "SELL_ALL"
    if price >= entry * 2 and not took_half:
        return "SELL_HALF"
    return "HOLD"
