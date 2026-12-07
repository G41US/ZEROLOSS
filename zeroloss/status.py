"""Phone dashboard: accounts, open positions, closed trades, signals. Refreshes every 15 s."""
import html, os, threading, time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from zeroloss.rules import LAGOS

STATE = {"started": time.time(), "last_msg": None, "tracked": 0}

ACCOUNTS = [  # mode, short label, name, iOS system colour
    ("paper", "A", "Original rules", "#0a84ff"), ("B", "B", "Wait 90s", "#bf5af2"),
    ("C", "C", "Smart exits", "#ff9f0a"), ("D", "D", "C + score 9", "#64d2ff"),
    ("copy", "⧉", "Copy wallets", "#ff375f"), ("live", "$", "LIVE", "#30d158")]
INFO = {m: (s, n, c) for m, s, n, c in ACCOUNTS}

CSS = """
:root{--bg:#f2f2f7;--card:#fff;--txt:#1c1c1e;--sub:#8e8e93;--sep:#e5e5ea;--g:#34c759;--r:#ff3b30;--a:#0a84ff}
@media(prefers-color-scheme:dark){:root{--bg:#000;--card:#1c1c1e;--txt:#f2f2f7;--sub:#8e8e93;--sep:#38383a;
--g:#30d158;--r:#ff453a;--a:#0a84ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.35 -apple-system,BlinkMacSystemFont,system-ui,sans-serif;
padding:max(12px,env(safe-area-inset-top)) max(16px,env(safe-area-inset-right)) max(24px,env(safe-area-inset-bottom))
max(16px,env(safe-area-inset-left))}
.top{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:8px 0 2px}
h1{font-size:32px;font-weight:700;margin:0;letter-spacing:-.5px}
.pill{font-size:13px;font-weight:600;padding:4px 10px;border-radius:999px;background:var(--card);white-space:nowrap}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px}
.sub{color:var(--sub);font-size:13px;margin-bottom:6px}
h2{font-size:13px;font-weight:400;color:var(--sub);text-transform:uppercase;margin:22px 4px 6px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px}
.acc{background:var(--card);border-radius:14px;padding:12px;min-width:0}
.ah{display:flex;align-items:center;gap:8px;margin-bottom:8px;min-width:0}
.ico{flex:none;width:30px;height:30px;border-radius:8px;color:#fff;font-weight:700;font-size:15px;
display:flex;align-items:center;justify-content:center}
.an{font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.big{font-size:20px;font-weight:700;font-variant-numeric:tabular-nums}
.k{color:var(--sub);font-size:12px;font-variant-numeric:tabular-nums}
.pos{color:var(--g)}.neg{color:var(--r)}
.list{background:var(--card);border-radius:14px;overflow:hidden}
.row{display:flex;align-items:center;gap:10px;padding:10px 12px;border-top:.5px solid var(--sep);min-width:0}
.row:first-child{border-top:0}
.mid{flex:1;min-width:0}.mid b{font-weight:600}
.t1{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.t2{color:var(--sub);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rt{text-align:right;font-variant-numeric:tabular-nums;font-weight:600;flex:none}
.badge{font-size:11px;font-weight:600;padding:1px 6px;border-radius:6px;background:var(--sep);color:var(--txt);margin-left:4px}
a{color:var(--a);text-decoration:none}
.empty{padding:14px 12px;color:var(--sub)}
svg{display:block;margin-top:6px;width:100%;height:28px}
"""


def _e(x):
    return html.escape(str(x))


def _ago(s):
    s = max(0, s)
    return f"{s:.0f}s" if s < 90 else f"{s / 60:.0f}m" if s < 5400 else f"{s / 3600:.1f}h"


def _clock(ts):
    return datetime.fromtimestamp(ts, LAGOS).strftime("%H:%M")


def _icon(mode):
    short, _, colour = INFO.get(mode, ("?", mode, "#8e8e93"))
    return f'<div class="ico" style="background:{colour}">{_e(short)}</div>'


def _spark(points, colour):
    if len(points) < 2:
        return ""
    lo, hi = min(points), max(points)
    span = (hi - lo) or 1
    xy = " ".join(f"{i * 100 / (len(points) - 1):.1f},{26 - (p - lo) / span * 24:.1f}" for i, p in enumerate(points))
    return (f'<svg viewBox="0 0 100 28" preserveAspectRatio="none"><polyline points="{xy}" fill="none" '
            f'stroke="{colour}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>')


def _sol(x, sign=True):
    return f"{x:+.4f}" if sign else f"{x:.4f}"


def render(db):
    from zeroloss.trader import proceeds  # local import: trader imports chain/solders lazily anyway
    now = time.time()
    t = STATE.get("trader")
    last_px = t.last_px if t else {}
    start = float(os.environ.get("PAPER_START_SOL", "1.0"))
    trades = db.run("select mode, symbol, mint, opened, closed, entry, exit, size_sol, tokens, proceeds_sol, pnl_sol,"
                    " took_half, reason_out, curve_phase from trades order by opened")

    # ---- accounts ----
    acc = {}
    for mode, *_ in ACCOUNTS:
        acc[mode] = {"real": 0.0, "unreal": 0.0, "n": 0, "wins": 0, "open": 0, "curve": [0.0]}
    open_rows, closed_rows = [], []
    for mode, sym, mint, opened, closed, entry, ex, size, tokens, got, pnl, half, why, ph in trades:
        a = acc.setdefault(mode, {"real": 0.0, "unreal": 0.0, "n": 0, "wins": 0, "open": 0, "curve": [0.0]})
        if closed is None:
            price = last_px.get(mint, (0, ex or entry))[1]
            value = (got or 0) + proceeds(tokens or 0, price, ph == "GRAD") - size
            a["open"] += 1
            a["unreal"] += value
            open_rows.append((mode, sym, mint, opened, price / entry if entry else 0, value, half))
        else:
            a["n"] += 1
            a["wins"] += (pnl or 0) > 0
            a["real"] += pnl or 0
            a["curve"].append(a["real"])
            closed_rows.append((closed, mode, sym, mint, pnl or 0, why))

    cards = []
    for mode, short, name, colour in ACCOUNTS:
        a = acc[mode]
        if mode == "live" and not a["n"] and not a["open"]:
            continue
        eq = start + a["real"] + a["unreal"] if mode != "live" else a["real"] + a["unreal"]
        wr = f"{a['wins'] / a['n']:.0%}" if a["n"] else "–"
        cls = "pos" if a["real"] >= 0 else "neg"
        cards.append(
            f'<div class="acc"><div class="ah">{_icon(mode)}<div class="an">{_e(name)}</div></div>'
            f'<div class="big">{_sol(eq, False)} <span class="k">SOL</span></div>'
            f'<div class="k"><span class="{cls}">{_sol(a["real"])}</span> closed ({a["n"]})</div><div class="k">win rate {wr}</div>'
            f'<div class="k"><span class="{"pos" if a["unreal"] >= 0 else "neg"}">{_sol(a["unreal"])}</span>'
            f' open ({a["open"]})</div>'
            f'{_spark(a["curve"], colour)}</div>')

    # ---- open positions ----
    rows = []
    for mode, sym, mint, opened, mult, value, half in sorted(open_rows, key=lambda r: -r[3]):
        rows.append(
            f'<div class="row">{_icon(mode)}<div class="mid"><div class="t1"><b>'
            f'<a href="https://pump.fun/coin/{_e(mint)}">{_e(sym or mint[:6])}</a></b>'
            f'{"<span class=badge>½ taken</span>" if half else ""}</div>'
            f'<div class="t2">{_e(INFO.get(mode, ("", mode, ""))[1])} · open {_ago(now - opened)}</div></div>'
            f'<div class="rt"><div class="{"pos" if mult >= 1 else "neg"}">{mult:.2f}x</div>'
            f'<div class="k">{_sol(value)}</div></div></div>')
    open_html = "".join(rows) or '<div class="empty">No open positions.</div>'

    # ---- closed trades ----
    rows = []
    for closed, mode, sym, mint, pnl, why in sorted(closed_rows, reverse=True)[:25]:
        rows.append(
            f'<div class="row">{_icon(mode)}<div class="mid"><div class="t1"><b>'
            f'<a href="https://pump.fun/coin/{_e(mint)}">{_e(sym or mint[:6])}</a></b></div>'
            f'<div class="t2">{_e(why or "")} · {_clock(closed)}</div></div>'
            f'<div class="rt {"pos" if pnl > 0 else "neg"}">{_sol(pnl)}</div></div>')
    closed_html = "".join(rows) or '<div class="empty">No closed trades yet.</div>'

    # ---- signals + latest scans ----
    def token_rows(where, limit):
        out = []
        for ts, mint, sym, curve, top10, passed, reasons in db.run(
                f"select ts, mint, symbol, curve_pct, top10_pct, passed, reasons from tokens {where}"
                f" order by ts desc limit {int(limit)}"):
            verdict = (reasons or "").split(" ", 1)[0] if (reasons or "").split(" ", 1)[0] in ("VALID_SETUP", "WATCH", "SKIP") else "SKIP"
            colour = {"VALID_SETUP": "#30d158", "WATCH": "#ff9f0a"}.get(verdict, "#8e8e93")
            top = f" · top10 {top10:.0f}%" if top10 is not None else ""
            out.append(
                f'<div class="row"><div class="ico" style="background:{colour}">{_e(verdict[0])}</div>'
                f'<div class="mid"><div class="t1"><b><a href="https://pump.fun/coin/{_e(mint)}">{_e(sym or mint[:6])}</a>'
                f'</b> · curve {curve:.0f}%{top}</div><div class="t2">{_e(reasons)}</div></div>'
                f'<div class="rt k">{_clock(ts)}</div></div>')
        return "".join(out)

    signals = token_rows("where reasons like 'VALID%' or reasons like 'WATCH%'", 15) \
        or '<div class="empty">No VALID or WATCH setups yet.</div>'
    scans = token_rows("", 15) or '<div class="empty">No tokens logged yet.</div>'

    # ---- header ----
    last = STATE["last_msg"]
    live = last is not None and now - last < 60
    pill = (f'<span class="pill"><span class="dot" style="background:{"var(--g)" if live else "var(--r)"}"></span>'
            f'{"Live" if live else "Feed down"}</span>')
    mode = (t.mode.upper() + (" · KILL SWITCH ON" if t.killed() else "")) if t else "starting"
    sub = (f'{_e(mode)} · tracking {STATE["tracked"]} launches · feed {_ago(now - last) if last else "–"} ago'
           f' · up {_ago(now - STATE["started"])}')

    return (f'<!doctype html><html><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            f'<meta name="apple-mobile-web-app-capable" content="yes">'
            f'<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'
            f'<meta http-equiv="refresh" content="15"><title>ZEROLOSS</title><style>{CSS}</style></head><body>'
            f'<div class="top"><h1>ZEROLOSS</h1>{pill}</div><div class="sub">{sub}</div>'
            f'<h2>Accounts</h2><div class="grid">{"".join(cards)}</div>'
            f'<h2>Open positions ({len(open_rows)})</h2><div class="list">{open_html}</div>'
            f'<h2>Closed trades</h2><div class="list">{closed_html}</div>'
            f'<h2>Signals</h2><div class="list">{signals}</div>'
            f'<h2>Latest scans</h2><div class="list">{scans}</div>'
            f'</body></html>')


def serve(db, port):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                body, code = render(db).encode(), 200
            except Exception as e:  # never take the bot down because of the page
                body, code = f"dashboard error: {html.escape(str(e))}".encode(), 500
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever, daemon=True).start()
