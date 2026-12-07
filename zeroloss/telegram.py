"""Engine 5: Telegram alerts + owner commands. Plain text only (token names are untrusted)."""
import json, os, sys, urllib.parse, urllib.request

HELP = """Commands:
/status - mode, balance, open positions
/kill - halt ALL trading now
/resume - lift the kill switch
/live CONFIRM - switch live trading on (needs BOT_WALLET_KEY)
/paper - switch live trading off
/copy <wallet> - paper-copy a wallet
/uncopy <wallet> - stop copying it
/copies - list copied wallets
/profile - a wallet's habits: /profile <wallet> [days]
/narratives - run the narrative scan now
/review - weekly review now"""


def _call(method, wait=10, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", data, timeout=wait) as r:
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
        _call("sendMessage", chat_id=chat_id(), text=text[:4000], disable_web_page_preview="true")
    except Exception as e:
        print(f"telegram error: {e}", file=sys.stderr)


def set_menu():
    """Show every command in Telegram's ☰ menu next to the message box."""
    cmds = [{"command": l.split()[0][1:], "description": l.split(" - ", 1)[1]}
            for l in HELP.splitlines()[1:]]
    _call("setMyCommands", commands=json.dumps(cmds))
    _call("setChatMenuButton", menu_button=json.dumps({"type": "commands"}))


def poll(offset):
    """Long-poll for owner commands. -> (new_offset, [command text])."""
    updates = _call("getUpdates", wait=40, offset=offset, timeout=30)
    owner = chat_id()
    cmds = [u["message"].get("text", "") for u in updates
            if "message" in u and str(u["message"]["chat"]["id"]) == owner]
    return (updates[-1]["update_id"] + 1 if updates else offset), cmds
