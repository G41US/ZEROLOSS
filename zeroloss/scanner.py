"""ZEROLOSS main loop: scanner -> autopsy -> alerts -> paper/live trader.

New mints + trades: PumpPortal websocket. Holders/funders: Helius RPC.
Every 15 s each tracked launch runs the rule engine; survivors get a full autopsy.

Run:     python -m zeroloss.scanner
Export:  python -m zeroloss.scanner --export tokens.csv
"""
import asyncio, csv, json, os, sys, time, traceback, urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import websockets

from zeroloss import chain, narrative, profile, pumplogs, review
from zeroloss.autopsy import autopsy, phase, report_text
from zeroloss.chain import SUPPLY
from zeroloss.db import connect
from zeroloss.rules import LAGOS, SCANNER_RULES, evaluate
from zeroloss.status import STATE, serve
from zeroloss.telegram import HELP, alert, poll, set_menu
from zeroloss.trader import VARIANTS, Trader

FEED = "wss://pumpportal.fun/api/data"
TICK_S = 15
TRACK_S = 60 * 60        # watch each launch for its first hour
V0, REAL0 = 1_073_000_000, 793_100_000
COPY_LAG = 0.05  # copy mode: price moves ~5% against us between the wallet's trade and ours  # initial virtual / real curve tokens
ROOT = Path(__file__).resolve().parent.parent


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


def socials(uri):
    """twitter / telegram / website links from the token's metadata JSON."""
    try:
        with urllib.request.urlopen(uri, timeout=5) as r:
            meta = json.load(r)
        return [k for k in ("twitter", "telegram", "website") if meta.get(k)]
    except Exception:
        return []


class Token:
    def __init__(self, m, ruggers):
        self.mint, self.symbol, self.name = m["mint"], m.get("symbol", ""), m.get("name", "")
        self.creator, self.curve, self.uri = m["traderPublicKey"], m["bondingCurveKey"], m.get("uri")
        self.born = self.last_trade = time.time()
        self.v_tokens = m["vTokensInBondingCurve"]
        self.dev_balance = m.get("initialBuy") or 0
        self.dev_sold_10m = False
        self.early_buyers = set()
        self.first_slot = None
        self.initial_buy = self.dev_balance
        self.buyers = []                      # first buyers in order (for the shared-funder check)
        self.wallets = {}                     # wallet -> {"first": ts, "tokens": n, "sol": n, "sold": bool}
        self.volume = defaultdict(float)      # wallet -> SOL traded
        self.buys = self.sells = 0
        self.mcap = self.ath = m.get("marketCapSol") or 0
        self.rugger = self.creator in ruggers
        self.socials = None
        self.last_log = None
        self.alerted = False

    @property
    def price(self):
        return self.mcap / SUPPLY  # SOL per token

    def on_trade(self, t):
        now = self.last_trade = time.time()
        self.v_tokens = t.get("vTokensInBondingCurve", self.v_tokens)
        self.mcap = t.get("marketCapSol") or self.mcap
        self.ath = max(self.ath, self.mcap)
        who, buy = t.get("traderPublicKey"), t["txType"] == "buy"
        sol, tokens = t.get("solAmount") or 0, t.get("tokenAmount") or 0
        self.volume[who] += sol
        self.buys += buy
        self.sells += not buy
        w = self.wallets.setdefault(who, {"first": now, "tokens": 0.0, "sol": 0.0, "sold": False})
        if buy:
            w["tokens"] += tokens
            w["sol"] += sol
        else:
            w["sold"] = True
        slot = t.get("slot")
        if self.first_slot is None and slot is not None:
            self.first_slot = slot  # the create tx (dev buy) or the first trade after it
        if who == self.creator:
            if "newTokenBalance" in t:
                self.dev_balance = t["newTokenBalance"]
            elif buy and self.initial_buy and abs(tokens - self.initial_buy) < 1:
                self.initial_buy = 0  # the create tx's dev buy, already counted from the create message
            else:
                self.dev_balance = max(0.0, self.dev_balance + (tokens if buy else -tokens))
            if not buy and now - self.born < 600:
                self.dev_sold_10m = True
            return
        if buy and who not in self.buyers and len(self.buyers) < 12:
            self.buyers.append(who)
        if buy and (slot == self.first_slot if slot is not None else now - self.born < 1.5):
            self.early_buyers.add(who)

    def snapshot(self):
        total = sum(self.volume.values())
        top4 = sum(sorted(self.volume.values(), reverse=True)[:4])
        return {
            "top10_pct": None,
            "dev_pct": self.dev_balance / SUPPLY * 100,
            "dev_sold_10m": self.dev_sold_10m,
            "age_h": (time.time() - self.born) / 3600,
            "new_ath": self.mcap >= self.ath,
            "block0_buyers": len(self.early_buyers),
            "known_rugger": self.rugger,
            "curve_pct": curve_pct(self.v_tokens),
            "top4_volume_share": top4 / total if total else None,
            "buy_sell_ratio": self.buys / self.sells if self.sells else float(self.buys),
        }


class App:
    def __init__(self):
        self.db = connect(str(ROOT / "zeroloss.db"))
        self.ruggers = load_ruggers()
        self.trader = Trader(self.db, alert)
        self.tracked = {}
        self.pending = []  # (token, autopsy, signal price, signal time, narrative age) for wait-entry accounts
        self.owner_pinned = bool(os.environ.get("TELEGRAM_CHAT_ID"))
        seed = self.db.get("copy_wallets", os.environ.get("COPY_WALLETS", ""))
        self.copy_wallets = {w.strip() for w in seed.split(",") if w.strip()}
        STATE["trader"] = self.trader

    # ---- per-token pipeline ----
    async def check(self, tok):
        now = time.time()
        snap = tok.snapshot()
        snap["data_age_s"] = now - (STATE.get("last_trade_msg") or 0)  # stale = the trade feed went quiet
        passed, result = evaluate(snap, [r for r in SCANNER_RULES if r != "top10"])
        a = None
        if passed:  # only spend Helius calls on tokens that survive the free checks
            try:
                a = await asyncio.to_thread(self.deep_check, tok, snap)
                passed = a["verdict"] != "SKIP"
            except Exception as e:
                print(f"helius error {tok.mint}: {e}", file=sys.stderr)
                snap["top10_pct"] = None
                passed, result = evaluate(snap, SCANNER_RULES)  # no data -> top10 fails -> SKIP
        if a:
            reasons = "; ".join(a["red_flags"]) or "no red flags"
            key = (a["verdict"], tuple(sorted(k for k, v in a["rule_check"].items() if v == "fail")))
        else:
            reasons = "; ".join(f"{k}: {why}" for k, (ok, why) in result.items() if not ok)
            key = (False, tuple(k for k, (ok, _) in result.items() if not ok))
        if key != tok.last_log:
            tok.last_log = key
            await asyncio.to_thread(self.db.run, "insert into tokens values (?,?,?,?,?,?,?,?)",
                        (now, tok.mint, tok.symbol, snap["curve_pct"], snap.get("top10_pct"), snap["dev_pct"],
                         int(bool(a) and a["verdict"] == "VALID_SETUP"),
                         (f"{a['verdict']} {a['score_0_10']}/10: " if a else "") + reasons))
        if a and a["verdict"] == "VALID_SETUP":
            await self.on_valid(tok, a, now)

    def deep_check(self, tok, snap):
        hs = chain.holders(tok.mint, tok.curve)
        snap["top10_pct"] = chain.top10_pct(hs)
        if not evaluate(snap, SCANNER_RULES)[0]:
            return autopsy(snap)
        early = list(tok.early_buyers) + [b for b in tok.buyers if b not in tok.early_buyers][:10]
        snap["max_shared_funder"], _ = chain.max_shared_funder(early)
        dev_funder = chain.funder(tok.creator)
        snap["known_rugger"] = tok.rugger or dev_funder in self.ruggers
        past = [r[0] for r in self.db.run("select died from launches where creator = ? and mint != ?",
                                          (tok.creator, tok.mint))]
        snap["deployer_seen"] = bool(past)
        snap["deployer_dead_ratio"] = sum(past) / len(past) if past else 0.0  # no history: flagged, not failed
        if tok.socials is None:
            tok.socials = socials(tok.uri) if tok.uri else []
        snap["socials"] = tok.socials
        big = [(w, n / SUPPLY * 100) for w, n in hs if n / SUPPLY > 0.02]
        snap["big_holders"] = [(w, pct, tok.wallets.get(w, {}).get("sold", False), w in self.ruggers) for w, pct in big]
        snap["top5_tokens"] = sum(n for _, n in hs[:5])
        return autopsy(snap)

    async def on_valid(self, tok, a, now):
        if tok.alerted:  # one alert and one entry attempt per launch
            return
        tok.alerted = True
        await asyncio.to_thread(alert, report_text(tok.symbol, tok.mint, a))
        scan_ts, items = narrative.latest(self.db)
        age = narrative.tag(scan_ts, items, tok.symbol, tok.name, now)
        reason = f"{a['score_0_10']}/10; " + "; ".join(a["green_flags"][:3])
        modes = [m for m, v in VARIANTS.items() if not v["wait"] and not v.get("off") and a["score_0_10"] >= v["min_score"]]
        if self.trader.live:
            modes.append("live")
        for m in modes:
            await asyncio.to_thread(self.trader.enter, tok.mint, tok.symbol, tok.price, reason, a["phase"],
                                    age, narrative.SIZE[age], now, m)
        self.pending.append((tok, a, tok.price, now, age))

    async def profile_queue(self, reqs):
        """Profile several wallets one after another (queued through the database)."""
        STATE["profiling"] = True
        try:
            for r in reqs:
                await self.cmd(f"/profile {r}")
        finally:
            STATE["profiling"] = False

    async def feed_watchdog(self, now):
        quiet = now - (STATE.get("last_trade_msg") or STATE["started"])
        down = quiet > 120
        if down != STATE.get("feed_down", False):
            STATE["feed_down"] = down
            err = self.db.get("feed_error", "") if down else ""
            msg = (f"TRADE FEED DOWN for {quiet / 60:.0f} min ({STATE.get('feed_source')}): no trades, no entries or exits.\n"
                   f"Last error: {err or 'none recorded'}\nCheck your Helius dashboard (credits / key).") if down \
                else f"Trade feed is back ({STATE.get('feed_source')})."
            await asyncio.to_thread(alert, msg)

    async def run_pending(self, now):
        """Wait-entry accounts: 90 s after the signal, enter only if the price held."""
        for item in [p for p in self.pending if now - p[3] >= 90]:
            self.pending.remove(item)
            tok, a, p0, _, age = item
            if tok.price < p0 * 0.97:
                continue  # it was a spike: skip
            reason = f"{a['score_0_10']}/10, held {tok.price / p0:.2f}x after 90s"
            for m, v in VARIANTS.items():
                if v["wait"] and not v.get("off") and a["score_0_10"] >= v["min_score"]:
                    await asyncio.to_thread(self.trader.enter, tok.mint, tok.symbol, tok.price, reason,
                                            phase(curve_pct(tok.v_tokens)), age, narrative.SIZE[age], now, m)

    # ---- loops ----
    async def ticker(self, ws):
        while True:
            await asyncio.sleep(TICK_S)
            now = time.time()
            STATE["tracked"] = len(self.tracked)
            await self.feed_watchdog(now)
            await asyncio.to_thread(self.trader.reload)
            await asyncio.to_thread(self.trader.time_stops, now)
            await self.run_pending(now)
            for mint, tok in list(self.tracked.items()):
                if now - tok.born > TRACK_S or tok.v_tokens <= V0 - REAL0:
                    del self.tracked[mint]
                    # shortcut: "died" = under 10% curve or no trades for 30 min at the 1 h mark (not a 2 h watch)
                    died = int(curve_pct(tok.v_tokens) < 10 or now - tok.last_trade > 1800)
                    await asyncio.to_thread(self.db.run, "insert into launches values (?,?,?,?) on conflict (mint) do nothing",
                                (mint, tok.creator, tok.born, died))
                else:
                    try:
                        await self.check(tok)
                    except Exception:
                        traceback.print_exc()
            try:
                await self.schedule(now)
            except Exception:
                traceback.print_exc()

    async def schedule(self, now):
        local = datetime.fromtimestamp(now, LAGOS)
        today = local.strftime("%Y-%m-%d")
        stored = {w for w in (self.db.get("copy_wallets") or "").split(",") if w.strip()}
        if stored != self.copy_wallets:  # list changed in the database: follow it
            self.copy_wallets = stored
            if getattr(self, "helius_ws", None):
                await self.helius_ws.close()  # resubscribe with the new list
        req = self.db.get("profile_request")
        if req and not STATE.get("profiling"):
            self.db.set("profile_request", "")
            asyncio.create_task(self.profile_queue([r.strip() for r in req.split(",") if r.strip()]))
        if self.db.get("prune_day") != today:  # keep the free 500 MB database small
            self.db.set("prune_day", today)
            self.db.run("delete from tokens where ts < ?", (now - 3 * 86400,))
        if local.hour >= 8 and self.db.get("narrative_day") != today and os.environ.get("ANTHROPIC_API_KEY"):
            self.db.set("narrative_day", today)
            await self.cmd("/narratives")
        if local.weekday() == 6 and local.hour >= 20 and self.db.get("review_day") != today:
            self.db.set("review_day", today)
            await self.cmd("/review")

    async def commands(self):
        if not os.environ.get("TELEGRAM_BOT_TOKEN"):
            return
        try:
            await asyncio.to_thread(set_menu)
        except Exception as e:
            print(f"telegram menu error: {e}", file=sys.stderr)
        offset = None
        while True:
            try:
                offset, cmds = await asyncio.to_thread(poll, offset)
                for c in cmds:
                    await self.cmd(c.strip())
            except Exception as e:
                print(f"telegram poll error: {e}", file=sys.stderr)
                await asyncio.sleep(10)

    async def cmd(self, text):
        t, word = self.trader, text.split()[0].lower() if text else ""
        if word == "/kill":
            self.db.set("kill", "1")
            reply = "KILL SWITCH ON. All trading halted. /resume to lift it."
        elif word == "/resume":
            self.db.set("kill", "0")
            reply = "Kill switch off."
        elif word == "/live":
            if text.split()[1:2] != ["CONFIRM"]:
                reply = "Send exactly: /live CONFIRM"
            elif not self.owner_pinned or not os.environ.get("BOT_WALLET_KEY"):
                reply = "Live needs TELEGRAM_CHAT_ID and BOT_WALLET_KEY set in Render first."
            elif (first := self.db.run("select min(opened) from trades where mode = 'paper'")[0][0]) is None \
                    or time.time() - first < float(os.environ.get("LIVE_MIN_PAPER_DAYS", "2")) * 86400:
                reply = "Live stays off until paper trading has run 2 days. Send /review to compare the accounts."
            else:
                t.live = True
                bal = await asyncio.to_thread(t.balance)
                reply = f"LIVE ON. Wallet {t._keypair_pub()}, usable {bal:.4f} SOL. /paper to stop."
        elif word in ("/copy", "/uncopy"):
            from solders.pubkey import Pubkey
            addr = text.split()[1] if len(text.split()) > 1 else ""
            try:
                Pubkey.from_string(addr)
            except Exception:
                addr = ""
            if not addr:
                reply = f"Send: {word} <wallet address>"
            else:
                (self.copy_wallets.add if word == "/copy" else self.copy_wallets.discard)(addr)
                self.db.set("copy_wallets", ",".join(sorted(self.copy_wallets)))
                if getattr(self, "helius_ws", None):
                    await self.helius_ws.close()  # reconnects and resubscribes with the new list
                reply = f"{'Copying' if word == '/copy' else 'Stopped copying'} {addr}. Now copying {len(self.copy_wallets)} wallet(s)."
        elif word == "/profile":
            from solders.pubkey import Pubkey
            parts = text.split()
            try:
                wallet = str(Pubkey.from_string(parts[1]))
                days = min(30, max(1, int(parts[2]))) if len(parts) > 2 else 7
            except Exception:
                wallet = None
            if not wallet:
                reply = "Send: /profile <wallet address> [days, default 7]"
            else:
                await asyncio.to_thread(alert, f"Profiling {wallet[:6]}... over {days} days. Takes a few minutes.")
                note = lambda n, ts: self.db.set("profile_status", f"{wallet[:6]}: {n} swaps so far, back to {ts}")
                try:
                    trades = await asyncio.to_thread(chain.wallet_trades, wallet, time.time() - days * 86400, 3000, note)
                    p = profile.profile(trades, days)
                    self.db.set(f"profile:{wallet}", json.dumps(p))
                    self.db.set("profile_status", f"{wallet[:6]}: done")
                    reply = profile.text(wallet, p)
                except Exception as e:
                    self.db.set("profile_status", f"{wallet[:6]}: failed: {e}")
                    reply = f"Profile failed: {e}"
        elif word == "/copies":
            reply = "Copying (paper):\n" + ("\n".join(sorted(self.copy_wallets)) or "none")
        elif word == "/paper":
            t.live = False
            reply = "Live off. Paper mode."
        elif word == "/status":
            pos = "\n".join(f"- {review.NAMES.get(p['mode'], p['mode'])} {p['symbol']} {p['size_sol']:.4f} SOL" for p in t.open.values()) or "- none"
            accts = "\n".join([f"{review.NAMES[m]}: {await asyncio.to_thread(t.balance, m):.4f} SOL"
                                for m in (*VARIANTS, "copy")])
            reply = (f"Mode: {t.mode}{' (KILLED)' if t.killed() else ''}\n{accts}\n"
                     f"Copying {len(self.copy_wallets)} wallets\n"
                     f"Tracking {len(self.tracked)} launches\nOpen positions:\n{pos}")
        elif word == "/narratives":
            try:
                reply = "NARRATIVES\n" + narrative.text(await asyncio.to_thread(narrative.refresh, self.db))
            except Exception as e:
                reply = f"Narrative scan failed: {e}"
        elif word == "/review":
            reply = review.compare(self.db.run("select mode, closed, pnl_sol, size_sol from trades"))
            best = self.db.run("select mode from trades where closed is not null group by mode order by sum(pnl_sol) desc limit 1")
            if best:
                week = [dict(zip(("opened", "size_sol", "pnl_sol", "curve_phase", "narrative_age", "rule_broken", "symbol"), r))
                        for r in self.db.run("select opened, size_sol, pnl_sol, curve_phase, narrative_age, rule_broken, symbol"
                                             " from trades where closed > ? and mode = ?", (time.time() - 7 * 86400, best[0][0]))]
                reply += "\n\nBEST: " + await asyncio.to_thread(review.report, week, review.NAMES.get(best[0][0], best[0][0]))
        else:
            reply = HELP
        await asyncio.to_thread(alert, reply)

    async def on_message(self, ws, m):
        mint, kind = m.get("mint"), m.get("txType")
        if kind == "create":
            if not all(m.get(k) for k in ("mint", "traderPublicKey", "bondingCurveKey", "vTokensInBondingCurve")):
                return  # not a pump.fun bonding-curve launch
            self.tracked[mint] = Token(m, self.ruggers)
        elif kind in ("buy", "sell"):
            if mint in self.tracked:
                self.tracked[mint].on_trade(m)
            if mint in self.trader.mints() and m.get("marketCapSol"):
                await asyncio.to_thread(self.trader.on_price, mint, m["marketCapSol"] / SUPPLY, time.time())

    async def copy(self, t, who):
        """Copy mode (paper only), any DEX: follow the wallet's buys and sells.
        We can't fill where the wallet did: we only see its trade once it's confirmed. So we buy at the
        worse of its fill and the live price after it, plus a lag penalty, and sell the same way round."""
        now, mint = time.time(), t["mint"]
        tok = self.tracked.get(mint)
        live = tok.price if tok and tok.mcap else None
        lag = 1 + COPY_LAG
        t = {**t, "price": max(t["price"], live or 0) * lag if t["side"] == "buy"
             else min(t["price"], live or t["price"]) / lag}
        sym = tok.symbol if tok else mint[:6]
        ph = phase(curve_pct(tok.v_tokens)) if tok else ("GRAD" if t["venue"] == "pumpswap" else t["venue"])
        if t["side"] == "buy":
            await asyncio.to_thread(self.trader.enter, mint, sym, t["price"], f"copying {who[:4]}... ({t['venue']})",
                                    ph, "none", 1.0, now, "copy")
        else:
            await asyncio.to_thread(self.trader.close, mint, "copy", t["price"], now, f"{who[:4]}... sold")

    async def wallet_tx(self, sig, who):
        """A copied wallet sent a transaction: read it once confirmed and mirror any swap."""
        for _ in range(5):
            tx = await asyncio.to_thread(chain.rpc, "getTransaction",
                                         [sig, {"encoding": "json", "maxSupportedTransactionVersion": 1,
                                                "commitment": "confirmed"}])
            if tx:
                t = chain.tx_trade(tx, who)
                if t:
                    await self.copy(t, who)
                return
            await asyncio.sleep(1.5)

    async def trade_feed(self):
        """Keeps the Helius feed alive forever: any failure is recorded, then it reconnects."""
        # The firehose (every pump.fun trade) burns Helius free credits fast: use the public feed for it
        # unless FEED=helius. Helius credits are then kept for the lookups (holders, funders, copy wallets).
        delay, use_public_until = 5, (float("inf") if os.environ.get("FEED", "public") == "public" else 0)
        while True:
            public = time.time() < use_public_until
            STATE["feed_source"] = "public Solana RPC" if public else "Helius"
            try:
                await self._trade_feed(public)
            except Exception as e:  # e.g. HTTP 401/429 on connect, which the websockets retry loop gives up on
                err = f"{type(e).__name__}: {e}"[:300]
                print(f"trade feed error: {err}", file=sys.stderr)
                await asyncio.to_thread(self.db.set, "feed_error", f"{time.time():.0f} {STATE['feed_source']}: {err}")
                if "429" in err and not public:
                    use_public_until, delay = time.time() + 3600, 1  # Helius limit hit: public RPC for an hour
                    continue
            await asyncio.sleep(delay)
            delay = min(300, delay * 2)

    async def _trade_feed(self, public=False):
        """Helius websocket: every pump.fun curve trade (free) + every transaction of each copied wallet."""
        url = "wss://api.mainnet-beta.solana.com" if public else \
            f"wss://mainnet.helius-rpc.com/?api-key={os.environ['HELIUS_API_KEY']}"
        async for ws in websockets.connect(url, max_size=None, ping_interval=30, open_timeout=20):
            self.helius_ws = ws
            try:
                await ws.send(json.dumps(pumplogs.subscribe_msg()))
                wallets, subs = sorted(self.copy_wallets), {}
                for i, w in enumerate(wallets):
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": 100 + i, "method": "logsSubscribe",
                                              "params": [{"mentions": [w]}, {"commitment": "confirmed"}]}))
                async for raw in ws:
                    STATE["last_trade_msg"] = time.time()
                    try:
                        m = json.loads(raw)
                        if m.get("id", 0) >= 100 and "result" in m:  # subscription confirmed: remember whose it is
                            subs[m["result"]] = wallets[m["id"] - 100]
                            continue
                        who = subs.get(m.get("params", {}).get("subscription"))
                        if who:
                            v = m["params"]["result"]["value"]
                            if not v.get("err"):
                                asyncio.create_task(self.wallet_tx(v["signature"], who))
                            continue
                        for t in pumplogs.trades(m):
                            await self.on_message(ws, t)
                    except Exception:
                        traceback.print_exc()
            except websockets.ConnectionClosed:
                continue

    async def run(self):
        serve(self.db, int(os.environ.get("PORT", 7860)))
        asyncio.create_task(self.commands())
        asyncio.create_task(self.trade_feed())
        async for ws in websockets.connect(FEED):  # reconnects automatically
            tick = None
            try:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                tick = asyncio.create_task(self.ticker(ws))
                async for raw in ws:
                    STATE["last_msg"] = time.time()
                    try:
                        await self.on_message(ws, json.loads(raw))
                    except Exception:
                        traceback.print_exc()
            except websockets.ConnectionClosed:
                continue
            finally:
                if tick:
                    tick.cancel()


def export(path):
    rows = connect(str(ROOT / "zeroloss.db")).run("select * from tokens order by ts")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "mint", "symbol", "curve_pct", "top10_pct", "dev_pct", "passed", "reasons"])
        w.writerows(rows)
    print(f"wrote {len(rows)} rows to {path}")


if __name__ == "__main__":
    load_env()
    if sys.argv[1:2] == ["--export"]:
        export(sys.argv[2] if len(sys.argv) > 2 else "tokens.csv")
    else:
        asyncio.run(App().run())
