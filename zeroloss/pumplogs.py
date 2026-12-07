"""Free pump.fun trade feed: Helius logsSubscribe on the pump.fun program, decoding TradeEvent logs.

(PumpPortal's per-token trade stream is paid: 0.01 SOL per 10,000 messages.)
"""
import base64, hashlib, struct

from solders.pubkey import Pubkey

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TRADE_EVENT = hashlib.sha256(b"event:TradeEvent").digest()[:8]
_HEAD = struct.Struct("<32sQQ?32sqQQQQ")  # mint, sol, tokens, is_buy, user, ts, vsol, vtok, rsol, rtok


def decode(b64):
    """'Program data:' payload -> trade dict in the feed format the scanner uses, or None."""
    try:
        raw = base64.b64decode(b64)
    except ValueError:
        return None
    if raw[:8] != TRADE_EVENT or len(raw) < 8 + _HEAD.size:
        return None
    mint, sol, tok, is_buy, user, _, vsol, vtok, _, _ = _HEAD.unpack_from(raw, 8)
    if not vtok:
        return None
    price = (vsol / 1e9) / (vtok / 1e6)  # SOL per token
    return {"mint": str(Pubkey.from_bytes(mint)), "traderPublicKey": str(Pubkey.from_bytes(user)),
            "txType": "buy" if is_buy else "sell", "solAmount": sol / 1e9, "tokenAmount": tok / 1e6,
            "vTokensInBondingCurve": vtok / 1e6, "marketCapSol": price * 1e9}


def trades(notification):
    """logsNotification -> [trade dicts] with the slot attached."""
    res = notification.get("params", {}).get("result", {})
    v = res.get("value") or {}
    if v.get("err"):
        return []
    slot = res.get("context", {}).get("slot")
    out = []
    for line in v.get("logs") or []:
        if line.startswith("Program data: "):
            t = decode(line[14:])
            if t:
                t["slot"] = slot
                out.append(t)
    return out


def subscribe_msg():
    return {"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
            "params": [{"mentions": [PUMP_PROGRAM]}, {"commitment": "processed"}]}
