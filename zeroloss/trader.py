"""Engines 6, 7, 9, 10: paper trading, journal, tilt guard, live execution.

Live trading is OFF on every start and only turns on by /live CONFIRM from the owner chat.
The private key comes from BOT_WALLET_KEY (env only) and is never logged or printed.
"""
import base64, json, os, threading, urllib.request, uuid
from datetime import datetime

from zeroloss.chain import SUPPLY, rpc
from zeroloss.rules import LAGOS, exit_action, position_size, trading_allowed

FEE = 0.015          # pump.fun ~1% + PumpPortal local API 0.5%, per side
SLIPPAGE = 0.03      # assumed per side (paper); live orders allow up to LIVE_SLIPPAGE_PCT
TILT_S = 3600
COLS = ("id mode mint symbol opened closed entry exit size_sol tokens proceeds_sol pnl_sol fees_sol took_half"
        " reason_in reason_out rule_broken curve_phase narrative_age").split()


def tilt_until(closed):
    """Rule 9: after a loss, no new entries for 60 min. closed: [(closed_ts, pnl)]."""
    losses = [ts for ts, pnl in closed if pnl < 0]
    return max(losses) + TILT_S if losses else 0


def fill(size_sol, price):
    """Paper buy: tokens received for size_sol at market price, after fee and slippage."""
    return size_sol * (1 - FEE) / (price * (1 + SLIPPAGE))


def proceeds(tokens, price):
    """Paper sell: SOL received, after fee and slippage."""
    return tokens * price * (1 - SLIPPAGE) * (1 - FEE)


class Trader:
    def __init__(self, db, alert):
        self.db, self.alert = db, alert
        self.live = False  # never persisted: a restart always comes back in paper mode
        self.lock = threading.Lock()  # one order decision at a time: no double sells
        self.open = {r["id"]: r for r in self._rows("closed is null")}

    def _rows(self, where, args=()):
        return [dict(zip(COLS, r)) for r in self.db.run(f"select {', '.join(COLS)} from trades where {where}", args)]

    def _save(self, t):
        self.db.run(f"insert into trades ({', '.join(COLS)}) values ({', '.join('?' * len(COLS))})"
                    f" on conflict (id) do update set {', '.join(f'{c} = excluded.{c}' for c in COLS[1:])}",
                    tuple(t[c] for c in COLS))

    @property
    def mode(self):
        return "live" if self.live else "paper"

    def killed(self):
        return self.db.get("kill") == "1"

    def mints(self):
        return {t["mint"] for t in self.open.values()}

    def balance(self):
        if self.live:
            sol = rpc("getBalance", [self._keypair_pub()])["value"] / 1e9
            return min(sol, float(os.environ.get("LIVE_MAX_SOL", "0.07")))
        closed = sum(r[0] or 0 for r in self.db.run("select pnl_sol from trades where mode = 'paper' and closed is not null"))
        tied = sum(t["size_sol"] for t in self.open.values() if t["mode"] == "paper")
        return float(os.environ.get("PAPER_START_SOL", "1.0")) + closed - tied

    def can_enter(self, now):
        if self.killed():
            return False, "kill switch on"
        if not trading_allowed(datetime.fromtimestamp(now, LAGOS)):
            return False, "night block 01:00-08:00"
        closed = self.db.run("select closed, pnl_sol from trades where mode = ? and closed is not null"
                             " order by closed desc limit 5", (self.mode,))
        until = tilt_until(closed)
        if now < until:
            return False, f"tilt guard until {datetime.fromtimestamp(until, LAGOS):%H:%M}"
        return True, ""

    def enter(self, *a):
        with self.lock:
            return self._enter(*a)

    def on_price(self, *a):
        with self.lock:
            return self._on_price(*a)

    def _enter(self, mint, symbol, price, reason, phase, narrative_age, size_mult, now):
        ok, why = self.can_enter(now)
        if not ok or mint in self.mints() or size_mult <= 0:
            return None
        n_open = sum(t["mode"] == self.mode for t in self.open.values())
        size = position_size(self.balance(), n_open, self.live) * size_mult
        if size <= 0:
            return None
        if self.live:
            try:
                self._order("buy", mint, round(size, 6), True)
            except Exception as e:
                self.alert(f"LIVE BUY FAILED {symbol}: {e}")
                return None
        t = dict(zip(COLS, [None] * len(COLS)))
        t.update(id=uuid.uuid4().hex, mode=self.mode, mint=mint, symbol=symbol, opened=now, entry=price,
                 size_sol=size, tokens=fill(size, price), proceeds_sol=0.0, took_half=0, reason_in=reason,
                 rule_broken=0, curve_phase=phase, narrative_age=narrative_age,
                 fees_sol=size * FEE)
        self.open[t["id"]] = t
        self._save(t)
        self.alert(f"{self.mode.upper()} ENTRY {symbol}: {size:.4f} SOL at {price * SUPPLY:.1f} SOL mcap\n"
                   f"exits: 50% off at 2x, stop at -35%\nCA: {mint}")
        return t

    def _on_price(self, mint, price, now):
        for t in [t for t in self.open.values() if t["mint"] == mint]:
            action = exit_action(t["entry"], price, bool(t["took_half"]))
            if action == "HOLD":
                continue
            if self.killed() and t["mode"] == "live":
                continue  # kill switch halts all live orders, exits included
            half = action == "SELL_HALF"
            sold = t["tokens"] / 2 if half else t["tokens"]
            if t["mode"] == "live":
                try:
                    self._order("sell", mint, "50%" if half else "100%", False)
                except Exception as e:
                    if now - t.get("_failed", 0) > 60:  # one alert per minute while retrying
                        self.alert(f"LIVE SELL FAILED {t['symbol']}: {e} (retrying on next price)")
                        t["_failed"] = now
                    continue
            got = proceeds(sold, price)
            t.update(tokens=t["tokens"] - sold, proceeds_sol=t["proceeds_sol"] + got, exit=price,
                     fees_sol=t["fees_sol"] + sold * price * FEE, took_half=1 if half else t["took_half"])
            if not half:
                t.update(closed=now, pnl_sol=t["proceeds_sol"] - t["size_sol"],
                         reason_out="stop -35%" if price <= t["entry"] * 0.65 else "exit after 2x")
                del self.open[t["id"]]
            self._save(t)
            msg = (f"{t['mode'].upper()} {'TOOK 50% AT 2x' if half else 'CLOSED'} {t['symbol']}: "
                   f"{price / t['entry']:.2f}x" + ("" if half else f", P&L {t['pnl_sol']:+.4f} SOL (fees+slippage incl.)"))
            if not half and t["pnl_sol"] < 0:
                msg += "\nTILT GUARD: no new entries for 60 min.\n" + self.hour_stats(now)
            self.alert(msg)

    def hour_stats(self, now):
        h = datetime.fromtimestamp(now, LAGOS).hour
        rows = [r for r in self.db.run("select opened, pnl_sol from trades where closed is not null and mode = ?", (self.mode,))
                if datetime.fromtimestamp(r[0], LAGOS).hour == h]
        if not rows:
            return f"No past trades in the {h:02d}:00 hour."
        wins = sum(p > 0 for _, p in rows)
        return f"{h:02d}:00 hour so far: {len(rows)} trades, {wins / len(rows):.0%} win rate, {sum(p for _, p in rows):+.4f} SOL"

    # ---- live execution (PumpPortal local API: we sign, PumpPortal never sees the key) ----
    def _keypair(self):
        from solders.keypair import Keypair
        return Keypair.from_base58_string(os.environ["BOT_WALLET_KEY"])

    def _keypair_pub(self):
        return str(self._keypair().pubkey())

    def _order(self, action, mint, amount, in_sol):
        if self.killed():
            raise RuntimeError("kill switch on")
        from solders.transaction import VersionedTransaction
        kp = self._keypair()
        body = json.dumps({"publicKey": str(kp.pubkey()), "action": action, "mint": mint, "amount": amount,
                           "denominatedInSol": "true" if in_sol else "false",
                           "slippage": int(os.environ.get("LIVE_SLIPPAGE_PCT", "15")),
                           "priorityFee": float(os.environ.get("PRIORITY_FEE_SOL", "0.0005")), "pool": "auto"}).encode()
        req = urllib.request.Request("https://pumpportal.fun/api/trade-local", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            tx = VersionedTransaction.from_bytes(r.read())
        signed = VersionedTransaction(tx.message, [kp])
        # shortcut: live P&L uses the same fee/slippage estimate as paper; parse the confirmed tx for exact fills
        return rpc("sendTransaction", [base64.b64encode(bytes(signed)).decode(),
                                       {"encoding": "base64", "skipPreflight": True, "maxRetries": 3}])
