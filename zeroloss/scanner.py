"""ZEROLOSS engine 1: read-only pump.fun scanner.

New mints + trades: PumpPortal websocket (public, free). Holders: Helius RPC.
Every 15 s each tracked token runs the rule engine; every change in result is
logged to SQLite with the reason. No wallet, no signing, no trades.

Run:     python -m zeroloss.scanner
Export:  python -m zeroloss.scanner --export tokens.csv
"""
import asyncio, csv, json, os, sqlite3, sys, time, urllib.request
from pathlib import Path

import websockets

from zeroloss.rules import SCANNER_RULES, evaluate
from zeroloss.status import STATE, serve
from zeroloss.telegram import alert

FEED = "wss://pumpportal.fun/api/data"
TICK_S = 15
TRACK_S = 60 * 60        # watch each launch for its first hour
SUPPLY = 1_000_000_000   # pump.fun fixed supply
V0, REAL0 = 1_073_000_000, 793_100_000  # initial virtual / real curve tokens
ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "zeroloss.db"


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip())


def load_ruggers():
    f = ROOT / "known_ruggers.csv"
    if not f.exists():
        return set()
    return {r[0].strip() for r in csv.reader(f.open()) if r and r[0].strip() and r[0] != "wallet"}


def curve_pct(v_tokens):
    return max(0.0, min(100.0, (V0 - v_tokens) / REAL0 * 100))


def rpc(method, params):
    key = os.environ.get("HELIUS_API_KEY")
    if not key:
        raise RuntimeError("HELIUS_API_KEY missing from .env")
    req = urllib.request.Request(
        f"https://mainnet.helius-rpc.com/?api-key={key}",
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        body = json.load(r)
    if "error" in body:
        raise RuntimeError(body["error"])
    return body["result"]["value"]


def top10_pct(mint, bonding_curve):
    """% of supply held by the 10 largest holders, excluding the bonding curve."""
    largest = rpc("getTokenLargestAccounts", [mint])
    owners = rpc("getMultipleAccounts", [[a["address"] for a in largest], {"encoding": "jsonParsed"}])
    held = [a["uiAmount"] or 0 for a, o in zip(largest, owners)
            if o and o["data"]["parsed"]["info"]["owner"] != bonding_curve]
    return sum(sorted(held, reverse=True)[:10]) / SUPPLY * 100


class Token:
    def __init__(self, m, ruggers):
        self.mint, self.symbol = m["mint"], m.get("symbol", "")
        self.creator, self.curve = m["traderPublicKey"], m["bondingCurveKey"]
        self.born = time.time()
        self.v_tokens = m["vTokensInBondingCurve"]
        self.dev_balance = m.get("initialBuy") or 0
        self.dev_sold_10m = False
        self.early_buyers = set()
        self.mcap = self.ath = m.get("marketCapSol") or 0
        self.rugger = self.creator in ruggers
        self.last_log = None

    def on_trade(self, t):
        now = time.time()
        self.v_tokens = t["vTokensInBondingCurve"]
        self.mcap = t.get("marketCapSol") or self.mcap
        self.ath = max(self.ath, self.mcap)
        who = t["traderPublicKey"]
        if who == self.creator:
            self.dev_balance = t.get("newTokenBalance", self.dev_balance)
            if t["txType"] == "sell" and now - self.born < 600:
                self.dev_sold_10m = True
        # shortcut: "block 0" = buys seen within 1.5 s of the create message (feed has no slot);
        # upgrade to slot-exact via Helius getSignaturesForAddress in the Autopsy engine.
        elif t["txType"] == "buy" and now - self.born < 1.5:
            self.early_buyers.add(who)

    def snapshot(self, top10=None):
        now = time.time()
        return {
            "top10_pct": top10,
            "dev_pct": self.dev_balance / SUPPLY * 100,
            "dev_sold_10m": self.dev_sold_10m,
            "age_h": (now - self.born) / 3600,
            "new_ath": self.mcap >= self.ath,
            "block0_buyers": len(self.early_buyers),
            "known_rugger": self.rugger,
            "curve_pct": curve_pct(self.v_tokens),
        }


def db():
    con = sqlite3.connect(DB)
    con.execute("create table if not exists tokens (ts real, mint text, symbol text,"
                " curve_pct real, top10_pct real, dev_pct real, passed int, reasons text)")
    return con


async def check(tok, con):
    snap = tok.snapshot()
    # stale = the feed itself went quiet (source failure), not a token with no trades
    snap["data_age_s"] = time.time() - (STATE["last_msg"] or 0)
    cheap = [r for r in SCANNER_RULES if r != "top10"]
    passed, result = evaluate(snap, cheap)
    if passed:  # only spend Helius calls on tokens that survive the free checks
        try:
            snap["top10_pct"] = await asyncio.to_thread(top10_pct, tok.mint, tok.curve)
        except Exception as e:
            print(f"helius error {tok.mint}: {e}", file=sys.stderr)
        passed, result = evaluate(snap, SCANNER_RULES)
    fails = [f"{k}: {why}" for k, (ok, why) in result.items() if not ok]
    key = (passed, tuple(k for k, (ok, _) in result.items() if not ok))
    if key == tok.last_log:
        return
    tok.last_log = key
    con.execute("insert into tokens values (?,?,?,?,?,?,?,?)",
                (time.time(), tok.mint, tok.symbol, snap["curve_pct"], snap["top10_pct"],
                 snap["dev_pct"], int(passed), "; ".join(fails) or "all scanner rules pass"))
    con.commit()
    if passed:
        msg = (f"VALID SETUP (scanner) {tok.symbol}\nCA: {tok.mint}\nmcap {tok.mcap:.1f} SOL · "
               f"curve {snap['curve_pct']:.0f}% · top10 {snap['top10_pct']:.1f}% · dev {snap['dev_pct']:.1f}%\n"
               f"https://pump.fun/coin/{tok.mint}")
        print(msg)
        await asyncio.to_thread(alert, msg)


async def ticker(tracked, ws, con):
    while True:
        await asyncio.sleep(TICK_S)
        for mint, tok in list(tracked.items()):
            STATE["tracked"] = len(tracked)
            if time.time() - tok.born > TRACK_S or tok.v_tokens <= V0 - REAL0:
                del tracked[mint]
                await ws.send(json.dumps({"method": "unsubscribeTokenTrade", "keys": [mint]}))
            else:
                await check(tok, con)


async def run():
    load_env()
    ruggers, con, tracked = load_ruggers(), db(), {}
    serve(DB, int(os.environ.get("PORT", 7860)))
    async for ws in websockets.connect(FEED):  # reconnects automatically
        tick = None
        try:
            await ws.send(json.dumps({"method": "subscribeNewToken"}))
            if tracked:
                await ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": list(tracked)}))
            tick = asyncio.create_task(ticker(tracked, ws, con))
            async for raw in ws:
                m = json.loads(raw)
                STATE["last_msg"] = time.time()
                if m.get("txType") == "create":
                    tracked[m["mint"]] = Token(m, ruggers)
                    await ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": [m["mint"]]}))
                elif m.get("mint") in tracked and m.get("txType") in ("buy", "sell"):
                    tracked[m["mint"]].on_trade(m)
        except websockets.ConnectionClosed:
            continue
        finally:
            if tick:
                tick.cancel()


def export(path):
    rows = db().execute("select * from tokens order by ts").fetchall()
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "mint", "symbol", "curve_pct", "top10_pct", "dev_pct", "passed", "reasons"])
        w.writerows(rows)
    print(f"wrote {len(rows)} rows to {path}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--export"]:
        export(sys.argv[2] if len(sys.argv) > 2 else "tokens.csv")
    else:
        asyncio.run(run())
