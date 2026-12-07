"""Engine 4: narrative clock. Morning scan for meme narratives, then tag tokens by narrative age."""
import json, time

from zeroloss import llm

PROMPT = """Scan X and news for the last 12 hours. Find 5 narratives that could spawn
memecoins today: viral animals, AI launches, celebrity moments, political events, meme formats.
For each one give: the core meme, likely ticker names (3-5), how early it is (1-10),
what would kill it, and roughly how many hours ago it started.
Rank by "early + strong". Reply with ONLY a JSON array:
[{"meme": "...", "tickers": ["..."], "early": 7, "kill": "...", "started_hours_ago": 2}]"""

# narrative age -> position size multiplier (12h+ is exit liquidity: skip)
SIZE = {"0-30m": 0.5, "30m-3h": 1.0, "3-12h": 0.5, "12h+": 0.0, "none": 1.0}


def refresh(db):
    items = llm.json_from(llm.ask(PROMPT, web=True))
    db.run("insert into narratives values (?, ?)", (time.time(), json.dumps(items)))
    return items


def latest(db):
    rows = db.run("select ts, data from narratives order by ts desc limit 1")
    return (rows[0][0], json.loads(rows[0][1])) if rows else (None, [])


def bucket(age_h):
    if age_h is None:
        return "none"
    return "0-30m" if age_h < 0.5 else "30m-3h" if age_h < 3 else "3-12h" if age_h < 12 else "12h+"


def tag(scan_ts, items, symbol, name, now):
    """Narrative age bucket for a token, from the morning scan. 'none' if it matches no narrative."""
    if scan_ts is None:
        return "none"
    s, n = (symbol or "").upper().lstrip("$"), (name or "").lower()
    for it in items:
        tickers = {t.upper().lstrip("$") for t in it.get("tickers", [])}
        words = [w for w in it.get("meme", "").lower().split() if len(w) > 3]
        if s in tickers or any(w in n for w in words):
            return bucket((now - scan_ts) / 3600 + float(it.get("started_hours_ago") or 0))
    return "none"


def text(items):
    return "\n".join(f"{i + 1}. {it.get('meme')} | {', '.join(it.get('tickers', []))} | early {it.get('early')}/10"
                     f" | kill: {it.get('kill')}" for i, it in enumerate(items)) or "no narratives"
