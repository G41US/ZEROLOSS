"""Engines 2-3: token autopsy (score, flags, verdict) and curve-phase logic."""
from zeroloss.rules import evaluate

POOL_TOKENS = 206_900_000  # tokens pump.fun moves into the PumpSwap pool at graduation


def phase(curve_pct, graduated=False):
    if graduated or curve_pct >= 100:
        return "GRAD"
    return "0-20" if curve_pct < 20 else "20-70" if curve_pct < 70 else "70-100"


def graduation_drop(top5_tokens, pool_tokens=POOL_TOKENS):
    """Price drop if the top 5 dump into the new x*y=k pool: 1 - (Y / (Y + X))^2."""
    return 1 - (pool_tokens / (pool_tokens + top5_tokens)) ** 2


def autopsy(snap):
    """snap: rule fields + top4_volume_share, buy_sell_ratio, socials, deployer_seen,
    big_holders [(wallet, pct, sold, is_rugger)], top5_tokens, graduated.
    -> {score_0_10, red_flags, green_flags, rule_check, verdict, phase, math}"""
    ph = phase(snap["curve_pct"], snap.get("graduated"))
    red, green, math = [], [], ""

    if ph == "70-100" and snap.get("top5_tokens") is not None:
        drop = graduation_drop(snap["top5_tokens"])
        math = (f"top 5 hold {snap['top5_tokens'] / 1e6:.0f}M; pool {POOL_TOKENS / 1e6:.0f}M; "
                f"1-({POOL_TOKENS / 1e6:.0f}/({POOL_TOKENS / 1e6:.0f}+{snap['top5_tokens'] / 1e6:.0f}))^2 = {drop:.0%} drop")
        ruggers = [w for w, _, _, r in snap.get("big_holders", []) if r]
        snap = {**snap, "grad_ok": drop <= 0.40 and not ruggers}
        if drop > 0.40:
            red.append((2, f"graduation dump risk {drop:.0%} if top 5 sell"))
        for w in ruggers:
            red.append((3, f"known rugger holds >2%: {w[:6]}"))

    passed, check = evaluate(snap)
    for name, (ok, why) in check.items():
        if not ok:
            red.append((3, why + " FAIL"))

    if ph == "GRAD":
        red.append((3, "graduated: wait for the 30-60% migration dip"))
    share = snap.get("top4_volume_share")
    if share is not None and share > 0.7:
        red.append((2, f"fake volume: {share:.0%} from 4 wallets"))
    bsr = snap.get("buy_sell_ratio")
    if bsr is not None and bsr < 1:
        red.append((1, f"more sells than buys ({bsr:.2f})"))
    if not snap.get("socials"):
        red.append((1, "no socials"))
    if not snap.get("deployer_seen"):
        red.append((1, "deployer history unknown"))

    def num(k):
        return 99 if snap.get(k) is None else snap[k]

    if num("dev_pct") <= 2 and not snap.get("dev_sold_10m"):
        green.append(f"dev holds {snap['dev_pct']:.1f}%, no sells")
    if num("top10_pct") < 15:
        green.append(f"top 10 only {snap['top10_pct']:.1f}%")
    if bsr is not None and bsr >= 1.5:
        green.append(f"steady buys ({bsr:.1f} buys per sell)")
    if snap.get("socials"):
        green.append("socials: " + ", ".join(snap["socials"]))
    if num("max_shared_funder") <= 2:
        green.append("early buyers have separate funders")

    red.sort(key=lambda r: -r[0])
    score = max(0, min(10, round(10 - sum(w for w, _ in red) + min(2, len(green) * 0.5))))
    serious = any(w >= 2 for w, _ in red)  # fake volume / dump risk: never a valid setup, whatever the bonus
    verdict = "SKIP" if not passed or ph == "GRAD" else "WATCH" if serious or score < 8 else "VALID_SETUP"
    return {"score_0_10": score, "red_flags": [r for _, r in red], "green_flags": green,
            "rule_check": {k: "pass" if ok else "fail" for k, (ok, _) in check.items()},
            "verdict": verdict, "phase": ph, "math": math}


def report_text(symbol, mint, a):
    """Analyst format. Never says buy."""
    lines = [f"{symbol} ({a['phase']} curve)", f"SCORE: {a['score_0_10']}/10", "RED FLAGS:"]
    lines += [f"- {r}" for r in a["red_flags"][:5]] or ["- none"]
    lines += ["GREEN FLAGS:"] + ([f"- {g}" for g in a["green_flags"][:4]] or ["- none"])
    fails = [k for k, v in a["rule_check"].items() if v == "fail"]
    lines.append("RULE CHECK: " + ("all pass" if not fails else "FAIL " + ", ".join(fails)))
    if a["math"]:
        lines.append("MATH: " + a["math"])
    lines += [f"VERDICT: {a['verdict'].replace('_', ' ')}", f"CA: {mint}", f"https://pump.fun/coin/{mint}"]
    return "\n".join(lines)

