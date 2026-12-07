"""Engine 8: weekly review (Sundays). Stats in code; Claude only writes the blunt verdict."""
import json, os
from collections import defaultdict
from datetime import datetime

from zeroloss import llm
from zeroloss.rules import LAGOS

RISK = 0.35  # 1R = the -35% stop on the position size


def stats(trades):
    """trades: dicts with opened, size_sol, pnl_sol, curve_phase, narrative_age, rule_broken, symbol."""
    def group(key):
        g = defaultdict(list)
        for t in trades:
            g[key(t)].append(t)
        return {k: {"n": len(v), "win_rate": round(sum(t["pnl_sol"] > 0 for t in v) / len(v), 2),
                    "avg_R": round(sum(t["pnl_sol"] / (t["size_sol"] * RISK) for t in v) / len(v), 2)}
                for k, v in sorted(g.items())}

    broken = [t for t in trades if t["rule_broken"]]
    return {
        "trades": len(trades),
        "pnl_sol": round(sum(t["pnl_sol"] for t in trades), 4),
        "by_hour": group(lambda t: f"{datetime.fromtimestamp(t['opened'], LAGOS).hour:02d}:00"),
        "by_curve_phase": group(lambda t: t["curve_phase"]),
        "by_narrative_age": group(lambda t: t["narrative_age"]),
        "rule_broken": {"count": len(broken), "cost_sol": round(sum(t["pnl_sol"] for t in broken), 4)},
        "worst_3": [{k: t[k] for k in ("symbol", "pnl_sol", "curve_phase", "narrative_age")} |
                    {"hour": datetime.fromtimestamp(t["opened"], LAGOS).hour}
                    for t in sorted(trades, key=lambda t: t["pnl_sol"])[:3]],
    }


PROMPT = """Here are my trades from this week as stats (JSON below).
1. Win rate and average R by: time of day, curve phase, narrative age.
2. Which rule did I break most, and what did it cost me in SOL?
3. My 3 worst trades: what did they have in common?
4. One rule to add. One rule to delete. Explain with numbers.
Be blunt. No encouragement. Under 200 words. Plain text, no markdown.

"""


def report(trades, mode):
    if not trades:
        return f"WEEKLY REVIEW ({mode}): no closed trades this week."
    s = stats(trades)
    head = f"WEEKLY REVIEW ({mode}): {s['trades']} trades, {s['pnl_sol']:+.4f} SOL"
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return head + "\n" + json.dumps(s, indent=1)
    try:
        return head + "\n\n" + llm.ask(PROMPT + json.dumps(s), max_tokens=800)
    except Exception as e:
        return head + f"\n(Claude call failed: {e})\n" + json.dumps(s, indent=1)


NAMES = {"paper": "A original", "B": "B wait 90s", "C": "C wait+smart exits", "D": "D C+score 9", "copy": "Copy wallets",
         "live": "LIVE"}


def compare(rows):
    """rows: (mode, closed, pnl_sol, size_sol) for every trade -> one line per account, best first."""
    acc = {}
    for mode, closed, pnl, size in rows:
        a = acc.setdefault(mode, {"n": 0, "open": 0, "wins": 0, "pnl": 0.0, "R": 0.0})
        if closed is None:
            a["open"] += 1
            continue
        a["n"] += 1
        a["wins"] += pnl > 0
        a["pnl"] += pnl
        a["R"] += pnl / (size * RISK)
    lines = [f"{NAMES.get(m, m)}: {a['pnl']:+.4f} SOL | {a['n']} closed, "
             f"{a['wins'] / a['n']:.0%} wins, avg {a['R'] / a['n']:+.2f}R | {a['open']} open"
             if a["n"] else f"{NAMES.get(m, m)}: no closed trades | {a['open']} open"
             for m, a in sorted(acc.items(), key=lambda kv: -kv[1]["pnl"])]
    return "ACCOUNTS (realized, fees incl.)\n" + ("\n".join(lines) or "no trades yet")
