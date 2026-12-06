"""Stock of finished meme videos still sitting in the sender bot chat.

Ready_Upload is not the queue. A video counts until Telegram says its message
is gone (the person uploaded it and deleted the chat message).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

QUEUE_PATH = Path(__file__).resolve().parents[1] / "tg_ready_queue.json"
SENDER_FILE = Path(__file__).with_name("module3_tg_sender.py")
PROBE_SEC = 120
MSK = timezone(timedelta(hours=3))


def now() -> datetime:
    return datetime.now(MSK)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def _credentials() -> tuple[str, str]:
    text = SENDER_FILE.read_text(encoding="utf-8")
    token = re.search(r'^TOKEN = "([^"]+)"', text, re.M)
    chat = re.search(r'^CHAT_ID = "([^"]+)"', text, re.M)
    if not token or not chat:
        raise RuntimeError("sender bot credentials missing")
    return token.group(1), chat.group(1)


def _load() -> dict:
    try:
        data = json.loads(QUEUE_PATH.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data.setdefault("items", [])
    return data


def _save(data: dict) -> None:
    QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
    QUEUE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def remember(channel: str, kind: str, message_id: int, caption: str) -> None:
    token, chat_id = _credentials()
    del token
    data = _load()
    data["items"].append(
        {
            "channel": channel,
            "kind": "long" if kind == "long" else "short",
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "caption": caption,
        }
    )
    data["checked_at"] = now_iso()
    _save(data)


def _message_state(token: str, item: dict) -> str:
    """alive, gone, or unknown. Same caption is sent so Telegram does not change it."""
    payload = urllib.parse.urlencode(
        {
            "chat_id": item["chat_id"],
            "message_id": item["message_id"],
            "caption": item.get("caption") or "",
        }
    ).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/editMessageCaption",
        data=payload,
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
        return "alive" if body.get("ok") else "unknown"
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace").lower()
        if "not modified" in detail:
            return "alive"
        if "not found" in detail or "message_id_invalid" in detail:
            return "gone"
        if "can't be edited" in detail or "can not be edited" in detail:
            return "alive"
        return "unknown"
    except (urllib.error.URLError, TimeoutError, OSError):
        return "unknown"


def _counts(items: list[dict]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for item in items:
        bucket = out.setdefault(item["channel"], {"short": 0, "long": 0})
        kind = "long" if item.get("kind") == "long" else "short"
        bucket[kind] += 1
    return out


def refresh(force: bool = False) -> dict[str, dict[str, int]]:
    data = _load()
    items = list(data.get("items") or [])
    checked = data.get("checked_at") or ""
    fresh = False
    if checked and not force:
        try:
            seen = datetime.fromisoformat(checked)
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=MSK)
            fresh = (now() - seen).total_seconds() < PROBE_SEC
        except ValueError:
            fresh = False
    if fresh or not items:
        data["checked_at"] = data.get("checked_at") or now_iso()
        return _counts(items)

    try:
        token, _chat = _credentials()
    except Exception:
        return _counts(items)

    kept = []
    for item in items:
        state = _message_state(token, item)
        if state == "gone":
            continue
        kept.append(item)
    data["items"] = kept
    data["checked_at"] = now_iso()
    _save(data)
    return _counts(kept)


def stock_for(channel: str) -> dict[str, int]:
    counts = refresh()
    return dict(counts.get(channel) or {"short": 0, "long": 0})
