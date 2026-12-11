"""Solana reads via Helius RPC (free plan methods only)."""
import json, os, threading, time, urllib.request
from collections import Counter

SUPPLY = 1_000_000_000  # pump.fun fixed supply


PUBLIC_RPC = "https://api.mainnet-beta.solana.com"


_helius_off_until = 0.0  # after a 429, skip Helius for a while instead of retrying it on every call


def rpc(method, params, tries=4):
    """Helius JSON-RPC with retries. When Helius rate-limits (free plan used up), use BACKUP_RPC_URL,
    then the public Solana RPC, and leave Helius alone for 10 minutes."""
    global _helius_off_until
    urls = [None] if time.time() >= _helius_off_until else []
    urls += [u for u in (os.environ.get("BACKUP_RPC_URL"), PUBLIC_RPC) if u]
    last = None
    for url in urls:
        for i in range(tries if url is None else 2):
            try:
                return _rpc(method, params, url)
            except Exception as e:
                last = e
                limited = "429" in str(e) or "Too Many" in str(e)
                if isinstance(e, RuntimeError) and not limited:
                    raise  # a real RPC error: another endpoint won't help
                if limited and url is None:
                    _helius_off_until = time.time() + 600
                    break
                time.sleep(1.5 * (i + 1))
    raise last


MAX_RPS = float(os.environ.get("RPC_MAX_RPS", "12"))  # free plans: Alchemy 25/s, Helius 10/s
_pace_lock, _next_slot = threading.Lock(), [0.0]


def _pace():
    """Space calls out so bursts (holder + funder checks) never trip the provider's per-second limit."""
    with _pace_lock:
        now = time.monotonic()
        wait = _next_slot[0] - now
        _next_slot[0] = max(now, _next_slot[0]) + 1 / MAX_RPS
    if wait > 0:
        time.sleep(wait)


def _rpc(method, params, url=None):
    _pace()
    key = os.environ.get("HELIUS_API_KEY")
    if not key and not url:
        raise RuntimeError("HELIUS_API_KEY missing")
    req = urllib.request.Request(
        url or f"https://mainnet.helius-rpc.com/?api-key={key}",
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        body = json.load(r)
    if "error" in body:
        raise RuntimeError(body["error"])
    return body["result"]


def holders(mint, bonding_curve):
    """[(owner, tokens)] for the 20 largest holders, biggest first, bonding curve excluded."""
    largest = rpc("getTokenLargestAccounts", [mint])["value"]
    owners = rpc("getMultipleAccounts", [[a["address"] for a in largest], {"encoding": "jsonParsed"}])["value"]
    out = [(o["data"]["parsed"]["info"]["owner"], a["uiAmount"] or 0)
           for a, o in zip(largest, owners) if o]
    return sorted([h for h in out if h[0] != bonding_curve], key=lambda h: -h[1])


def top10_pct(hs):
    return sum(t for _, t in hs[:10]) / SUPPLY * 100


_funders = {}


def funder(wallet):
    """Sender of a wallet's first incoming SOL, or None (old wallet / not found). Cached."""
    if wallet not in _funders:
        sigs = rpc("getSignaturesForAddress", [wallet, {"limit": 1000}])
        found = None
        if sigs and len(sigs) < 1000:  # 1000+ txs = established wallet, not a fresh bundle wallet
            tx = rpc("getTransaction", [sigs[-1]["signature"],
                                        {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
            inner = [i for g in (tx["meta"].get("innerInstructions") or []) for i in g["instructions"]]
            for ix in tx["transaction"]["message"]["instructions"] + inner:
                p = ix.get("parsed")
                if isinstance(p, dict) and p.get("info", {}).get("destination", p.get("info", {}).get("newAccount")) == wallet:
                    found = p["info"].get("source")
                    break
        _funders[wallet] = found
    return _funders[wallet]


def max_shared_funder(wallets):
    """Largest number of these wallets funded by one address, and that address."""
    # shortcut: an exchange hot wallet funding many unrelated buyers also counts; add a CEX allowlist if it false-flags
    c = Counter(f for f in map(funder, wallets) if f)
    return c.most_common(1)[0][::-1] if c else (0, None)


WSOL = "So11111111111111111111111111111111111111112"
VENUES = {"6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "pump curve", "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "pumpswap"}


def tx_trade(tx, wallet):
    """A swap by `wallet` in this transaction, from its balance changes (works on any DEX), or None.
    -> {ts, sig, mint, side, tokens, sol, price, venue}; price is SOL per token."""
    if not tx or tx["meta"].get("err"):
        return None
    meta, keys = tx["meta"], tx["transaction"]["message"]["accountKeys"]
    keys = [k if isinstance(k, str) else k["pubkey"] for k in keys]
    if wallet not in keys:
        return None
    i = keys.index(wallet)
    sol = (meta["postBalances"][i] - meta["preBalances"][i] + (meta["fee"] if i == 0 else 0)) / 1e9

    def bal(rows):
        out = {}
        for b in rows or []:
            if b.get("owner") == wallet:
                a = b["uiTokenAmount"]
                out[b["mint"]] = out.get(b["mint"], 0) + (float(a["amount"]) / 10 ** a["decimals"])
        return out

    pre, post = bal(meta.get("preTokenBalances")), bal(meta.get("postTokenBalances"))
    deltas = {m: post.get(m, 0) - pre.get(m, 0) for m in set(pre) | set(post)}
    sol += deltas.pop(WSOL, 0)  # wrapped SOL counts as SOL
    deltas = {m: d for m, d in deltas.items() if abs(d) > 1e-9}
    if len(deltas) != 1:
        return None  # not a simple one-token swap (transfer, multi-hop, airdrop)
    (mint, tokens), = deltas.items()
    if tokens * sol >= 0 or abs(sol) < 1e-6:
        return None  # token and SOL must move in opposite directions
    logs = " ".join(meta.get("logMessages") or [])
    venue = next((v for p, v in VENUES.items() if p in logs), "other")
    return {"ts": tx.get("blockTime"), "sig": tx["transaction"]["signatures"][0], "mint": mint,
            "side": "buy" if tokens > 0 else "sell", "tokens": abs(tokens), "sol": abs(sol),
            "price": abs(sol) / abs(tokens), "venue": venue}


def wallet_trades(wallet, since_ts, max_tx=3000, progress=None, max_scan=6000):
    """All swaps by a wallet since `since_ts`, oldest first. One getTransaction per signature."""
    # shortcut: stops after max_scan signatures (spam-flooded wallets), so very busy wallets get a partial window
    out, before, scanned = [], None, 0
    while len(out) < max_tx and scanned < max_scan:
        opts = {"limit": 1000, **({"before": before} if before else {})}
        sigs = rpc("getSignaturesForAddress", [wallet, opts])
        if not sigs:
            break
        for s in sigs:
            if (s.get("blockTime") or 0) < since_ts:
                return sorted(out, key=lambda t: t["ts"] or 0)
            scanned += 1
            if scanned >= max_scan:
                break
            if progress and scanned % 500 == 0:
                progress(len(out), s.get("blockTime"))
            if s["err"]:
                continue
            t = tx_trade(rpc("getTransaction", [s["signature"], {"encoding": "json",
                                                                 "maxSupportedTransactionVersion": 1}]), wallet)
            if t:
                out.append(t)
                if progress and len(out) % 50 == 0:
                    progress(len(out), s.get("blockTime"))
        before = sigs[-1]["signature"]
    return sorted(out, key=lambda t: t["ts"] or 0)
