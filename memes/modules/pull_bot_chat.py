"""Short Telegram check. Downloads videos only when the bot chat actually has some.

An empty check uses the standard library and exits at once. The heavy downloader
starts only when Telegram reports waiting updates.
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOT_FILE = HERE / "module1_tg_bot.py"


def read_token() -> str:
    text = BOT_FILE.read_text(encoding="utf-8")
    match = re.search(r'^TOKEN = "([^"]+)"', text, re.M)
    if not match:
        raise RuntimeError("token missing")
    return match.group(1)


def pending_count(token: str) -> int:
    url = f"https://api.telegram.org/bot{token}/getWebhookInfo"
    with urllib.request.urlopen(url, timeout=20) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError("webhook info failed")
    return int((body.get("result") or {}).get("pending_update_count") or 0)


def attach_log_if_headless() -> None:
    """pythonw has no console. A print during a real drain must not crash it."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    handle = open(HERE.parent / "drain_tg.log", "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = handle
    if sys.stderr is None:
        sys.stderr = handle


def main() -> int:
    attach_log_if_headless()
    try:
        waiting = pending_count(read_token())
    except Exception:
        # Next pass in a couple of minutes will try again. Don't keep a process up.
        return 0
    if waiting <= 0:
        return 0
    import runpy

    sys.argv = [str(BOT_FILE), "--drain"]
    runpy.run_path(str(BOT_FILE), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
