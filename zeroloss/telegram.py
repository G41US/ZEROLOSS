"""Engine 5: Telegram alerts. Plain text only (token names are untrusted)."""
import json, os, sys, urllib.parse, urllib.request


def _call(method, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", data, timeout=10) as r:
        return json.load(r)["result"]


def chat_id():
    """TELEGRAM_CHAT_ID, or the last chat that messaged the bot (send it /start once)."""
    if not os.environ.get("TELEGRAM_CHAT_ID"):
        updates = _call("getUpdates")
        chats = [u["message"]["chat"]["id"] for u in updates if "message" in u]
        if not chats:
            raise RuntimeError("send /start to your bot first")
        os.environ["TELEGRAM_CHAT_ID"] = str(chats[-1])
    return os.environ["TELEGRAM_CHAT_ID"]


def alert(text):
    """Never raises: a failed alert must not stop the scanner."""
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return
    try:
        _call("sendMessage", chat_id=chat_id(), text=text, disable_web_page_preview="true")
    except Exception as e:
        print(f"telegram error: {e}", file=sys.stderr)
