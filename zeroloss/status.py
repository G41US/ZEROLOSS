"""Status page for the phone: latest scanner results, refreshes every 15 s."""
import html, threading, time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from zeroloss.rules import LAGOS

STATE = {"started": time.time(), "last_msg": None, "tracked": 0}

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta http-equiv="refresh" content="15"><title>ZEROLOSS</title><style>
body{{margin:0;padding:max(16px,env(safe-area-inset-top)) max(16px,env(safe-area-inset-right))
 max(16px,env(safe-area-inset-bottom)) max(16px,env(safe-area-inset-left));
 font:15px -apple-system,system-ui,sans-serif;background:#f2f2f7;color:#1c1c1e}}
@media(prefers-color-scheme:dark){{body{{background:#000;color:#f2f2f7}}.c{{background:#1c1c1e!important}}}}
h1{{font-size:28px;margin:8px 0}}.s{{color:#8e8e93;font-size:13px;margin-bottom:12px}}
.c{{background:#fff;border-radius:12px;padding:12px;margin:8px 0;overflow-wrap:anywhere}}
.p{{color:#34c759;font-weight:600}}.f{{color:#ff3b30;font-weight:600}}
.r{{color:#8e8e93;font-size:13px;margin-top:4px}}a{{color:#0a84ff}}
</style></head><body><h1>ZEROLOSS</h1><div class="s">{status}</div>{rows}</body></html>"""


def render(db):
    rows = db.run("select ts, mint, symbol, curve_pct, top10_pct, passed, reasons from tokens order by ts desc limit 100")
    cards = []
    for ts, mint, sym, curve, top10, passed, reasons in rows:
        e = html.escape
        top = f" · top10 {top10:.1f}%" if top10 is not None else ""
        cards.append(
            f'<div class="c"><span class="{"p" if passed else "f"}">{"VALID" if passed else "SKIP"}</span> '
            f'<a href="https://pump.fun/coin/{e(mint)}">{e(sym or mint[:8])}</a> · curve {curve:.0f}%{top}'
            f' · {datetime.fromtimestamp(ts, LAGOS).strftime("%H:%M:%S")}<div class="r">{e(reasons)}</div></div>')
    last = STATE["last_msg"]
    feed = f"feed {time.time() - last:.0f}s ago" if last else "waiting for feed"
    status = f"{feed} · tracking {STATE['tracked']} · up {(time.time() - STATE['started']) / 3600:.1f}h"
    t = STATE.get("trader")
    if t:
        bal = f" · paper balance {t.balance():.4f} SOL" if t.mode == "paper" else ""
        status += f"<br>mode {t.mode}{' · KILLED' if t.killed() else ''} · open positions {len(t.open)}{bal}"
    return PAGE.format(status=status, rows="".join(cards) or '<div class="c">No tokens logged yet.</div>')


def serve(db, port):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = render(db).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever, daemon=True).start()
