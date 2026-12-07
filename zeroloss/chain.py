"""Solana reads via Helius RPC (free plan methods only)."""
import json, os, urllib.request
from collections import Counter

SUPPLY = 1_000_000_000  # pump.fun fixed supply


def rpc(method, params):
    key = os.environ.get("HELIUS_API_KEY")
    if not key:
        raise RuntimeError("HELIUS_API_KEY missing")
    req = urllib.request.Request(
        f"https://mainnet.helius-rpc.com/?api-key={key}",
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
                                        {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])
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
