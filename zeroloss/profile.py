"""Wallet profiler: turn a wallet's swap history into its habits (the rules it seems to follow)."""
import statistics as st
from collections import Counter, defaultdict
from datetime import datetime

from zeroloss.chain import SUPPLY
from zeroloss.rules import LAGOS


def _q(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def rounds(trades):
    """Group swaps per token into round trips: everything bought, and how much of it was sold."""
    per = defaultdict(lambda: {"buy_sol": 0.0, "buy_tok": 0.0, "sell_sol": 0.0, "sell_tok": 0.0,
                               "first": None, "last": None, "buys": 0, "sells": 0, "entry_price": None, "venue": None})
    for t in trades:
        r = per[t["mint"]]
        if t["side"] == "buy":
            r["buys"] += 1
            r["buy_sol"] += t["sol"]
            r["buy_tok"] += t["tokens"]
            if r["first"] is None:
                r["first"], r["entry_price"], r["venue"] = t["ts"], t["price"], t["venue"]
        elif r["buys"]:  # ignore sells of tokens bought before the window
            r["sells"] += 1
            r["sell_sol"] += t["sol"]
            r["sell_tok"] += t["tokens"]
            r["last"] = t["ts"]
    out = []
    for mint, r in per.items():
        if not r["buys"]:
            continue
        sold = min(1.0, r["sell_tok"] / r["buy_tok"]) if r["buy_tok"] else 0
        out.append({**r, "mint": mint, "sold_frac": sold, "closed": sold >= 0.9,
                    "multiple": (r["sell_sol"] / r["sell_tok"]) / (r["buy_sol"] / r["buy_tok"]) if r["sell_tok"] else None,
                    "pnl": r["sell_sol"] - r["buy_sol"] * sold,
                    "hold_min": (r["last"] - r["first"]) / 60 if r["last"] else None})
    return out


def profile(trades, days):
    rs = rounds(trades)
    closed = [r for r in rs if r["closed"]]
    wins = [r for r in closed if r["pnl"] > 0]
    losses = [r for r in closed if r["pnl"] <= 0]
    hours = Counter(datetime.fromtimestamp(t["ts"], LAGOS).hour for t in trades if t["side"] == "buy" and t["ts"])
    mcaps = [r["entry_price"] * SUPPLY for r in rs]  # shortcut: assumes 1B supply (pump.fun standard)
    med = lambda xs: round(st.median(xs), 2) if xs else None
    return {
        "days": days, "swaps": len(trades), "tokens": len(rs), "closed": len(closed),
        "trades_per_day": round(len(trades) / max(days, 1), 1),
        "win_rate": round(len(wins) / len(closed), 2) if closed else None,
        "pnl_sol": round(sum(r["pnl"] for r in closed), 3),
        "venues": dict(Counter(r["venue"] for r in rs)),
        "size_sol": {"median": med([r["buy_sol"] for r in rs]), "p25": _q([r["buy_sol"] for r in rs], .25),
                     "p75": _q([r["buy_sol"] for r in rs], .75)},
        "entry_mcap_sol": {"p25": _q(mcaps, .25), "median": med(mcaps), "p75": _q(mcaps, .75)},
        "buys_per_token": med([r["buys"] for r in rs]),
        "partial_sells": round(sum(r["sells"] > 1 for r in closed) / len(closed), 2) if closed else None,
        "hold_min": {"win_median": med([r["hold_min"] for r in wins]), "loss_median": med([r["hold_min"] for r in losses])},
        "exit_multiple": {"win_median": med([r["multiple"] for r in wins]), "loss_median": med([r["multiple"] for r in losses]),
                          "worst": round(min((r["multiple"] for r in losses), default=0), 2) or None},
        "active_hours_lagos": [h for h, _ in hours.most_common(5)],
    }


def text(wallet, p):
    if not p["tokens"]:
        return f"PROFILE {wallet[:6]}…: no swaps found in {p['days']} days."
    s, m, h, x = p["size_sol"], p["entry_mcap_sol"], p["hold_min"], p["exit_multiple"]
    fmt = lambda v, d=0: "–" if v is None else f"{v:,.{d}f}"
    return (f"PROFILE {wallet[:6]}… ({p['days']}d)\n"
            f"{p['swaps']} swaps on {p['tokens']} tokens ({p['trades_per_day']}/day), {p['closed']} closed\n"
            f"Win rate {fmt(p['win_rate'] and p['win_rate'] * 100)}%, P&L {p['pnl_sol']:+.2f} SOL\n"
            f"Where: {', '.join(f'{k} {v}' for k, v in p['venues'].items())}\n"
            f"Size: {fmt(s['median'], 2)} SOL (25-75%: {fmt(s['p25'], 2)}-{fmt(s['p75'], 2)})\n"
            f"Entry mcap: {fmt(m['median'])} SOL (25-75%: {fmt(m['p25'])}-{fmt(m['p75'])})\n"
            f"Hold: wins {fmt(h['win_median'], 1)} min, losses {fmt(h['loss_median'], 1)} min\n"
            f"Exit: wins {fmt(x['win_median'], 2)}x, losses {fmt(x['loss_median'], 2)}x (worst {fmt(x['worst'], 2)}x)\n"
            f"Buys per token {fmt(p['buys_per_token'], 1)}, partial sells {fmt(p['partial_sells'] and p['partial_sells'] * 100)}%\n"
            f"Most active (Lagos): {', '.join(f'{h:02d}:00' for h in p['active_hours_lagos'])}")
