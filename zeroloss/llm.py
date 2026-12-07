"""Claude API (analysis text only: the LLM never signs or sends anything)."""
import json, os, urllib.request

MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")


def ask(prompt, web=False, max_tokens=2000):
    """-> reply text. Raises if ANTHROPIC_API_KEY is missing or the call fails."""
    body = {"model": MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if web:
        body["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 8}]
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(), {
        "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
        "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        out = json.load(r)
    return "".join(b.get("text", "") for b in out["content"] if b["type"] == "text")


def json_from(text):
    """First JSON array/object in a reply."""
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no JSON in reply")
    return json.JSONDecoder().raw_decode(text[start:])[0]
