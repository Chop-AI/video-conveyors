"""Module 6 — отправка оригиналов в Telegram.

Обычный бот принимает только 50 МБ и пережимает видео. Здесь поднимается
локальный сервер Bot API и в чат уходит сам final.mp4 как файл, без
перекодирования. На телефоне его скачивают и отдают в TikTok.

В secrets.json:
  TELEGRAM_BOT_TOKEN — токен от BotFather
  TELEGRAM_API_ID    — с https://my.telegram.org
  TELEGRAM_API_HASH  — оттуда же
  TELEGRAM_CHAT_ID   — можно пустым: напиши боту /start после запуска
"""
from __future__ import annotations

import json
import socket
import subprocess
import time
from pathlib import Path

import requests

import common

CFG = common.load_config()
common.ensure_dirs(CFG)
log = common.setup_logger("module6_telegram")

READY = Path(CFG["ready_dir"])
STATE_DIR = Path(CFG["sources_state_dir"])
SENT_PATH = STATE_DIR / "telegram_sent.json"
LOGOUT_PATH = STATE_DIR / "telegram_cloud_logout.json"
BIN = Path(CFG.get("bin_dir") or (common.ROOT / "bin"))
EXE = BIN / "telegram-bot-api.exe"
SERVER_DIR = Path(CFG["work_dir"]) / "telegram_api"
TG = CFG.get("telegram") or {}
PORT = int(TG.get("port") or 8081)
API = f"http://127.0.0.1:{PORT}"
TOKEN_KEY = "TELEGRAM_BOT_TOKEN"
CHAT_KEY = "TELEGRAM_CHAT_ID"
API_ID_KEY = "TELEGRAM_API_ID"
API_HASH_KEY = "TELEGRAM_API_HASH"
CREATE_NO_WINDOW = 0x08000000


def _load_sent() -> set[str]:
    if not SENT_PATH.is_file():
        return set()
    try:
        data = json.loads(SENT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return set()
    return set(data.get("sent") or [])


def _save_sent(sent: set[str]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SENT_PATH.write_text(
        json.dumps({"sent": sorted(sent)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _parts() -> list[tuple[str, Path, dict]]:
    skip = set(TG.get("skip_dirs") or [])
    rows = []
    if not READY.is_dir():
        return rows
    for story_dir in sorted(p for p in READY.iterdir() if p.is_dir()):
        if story_dir.name in skip:
            log.info("[tg] пропускаю: %s", story_dir.name)
            continue
        for part_dir in sorted(p for p in story_dir.iterdir() if p.is_dir()):
            video = part_dir / "final.mp4"
            if not video.is_file():
                continue
            meta = {}
            meta_path = part_dir / "metadata.json"
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            rows.append((f"{story_dir.name}/{part_dir.name}", video, meta))
    return rows


def _caption(video: Path, meta: dict) -> str:
    story = (meta.get("story_title") or video.parent.parent.name.replace("_", " ")).strip()
    label = (meta.get("part_label") or video.parent.name).strip()
    tags = " ".join(tag for tag in (meta.get("hashtags") or []) if tag)
    lines = [story, label]
    if tags:
        lines += ["", tags]
    text = "\n".join(lines).strip()
    return text[:1024]


def _port_open() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            return True
    except OSError:
        return False


def _ensure_server(api_id: str, api_hash: str) -> None:
    if _port_open():
        return
    if not EXE.is_file():
        raise RuntimeError(f"нет {EXE.name}")
    SERVER_DIR.mkdir(parents=True, exist_ok=True)
    (SERVER_DIR / "temp").mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            str(EXE),
            f"--api-id={api_id}",
            f"--api-hash={api_hash}",
            "--local",
            "--no-file-limit",
            "--http-ip-address=127.0.0.1",
            f"--http-port={PORT}",
            "--http-idle-timeout=3600",
            f"--dir={SERVER_DIR}",
            f"--temp-dir={SERVER_DIR / 'temp'}",
            f"--log={Path(CFG['logs_dir']) / 'telegram_bot_api.log'}",
        ],
        creationflags=CREATE_NO_WINDOW,
    )
    for _ in range(20):
        if _port_open():
            log.info("[tg] локальный сервер на порту %s", PORT)
            return
        time.sleep(0.5)
    raise RuntimeError("локальный сервер бота не поднялся")


def _call(token: str, method: str, base: str, **kwargs):
    timeout = kwargs.pop("timeout", 60)
    resp = requests.post(f"{base}/bot{token}/{method}", timeout=timeout, **kwargs)
    try:
        data = resp.json()
    except Exception:
        data = {}
    if resp.status_code != 200 or not data.get("ok"):
        desc = data.get("description") or f"HTTP {resp.status_code}"
        raise RuntimeError(desc)
    return data


def _logout_cloud(token: str) -> None:
    bot_id = token.split(":", 1)[0]
    if LOGOUT_PATH.is_file():
        try:
            saved = json.loads(LOGOUT_PATH.read_text(encoding="utf-8")).get("bot_id")
        except Exception:
            saved = ""
        if saved == bot_id:
            return
    # Облако держит бота у себя и не отдаёт большие файлы. Один раз отвязываем.
    try:
        _call(token, "logOut", "https://api.telegram.org", timeout=30)
        log.info("[tg] бот отвязан от облака, дальше шлёт локальный сервер")
    except Exception as exc:
        text = str(exc).lower()
        if "logged out" not in text and "unauthorized" not in text:
            log.warning("[tg] облако не отпустило бота: %s", exc)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOGOUT_PATH.write_text(json.dumps({"bot_id": bot_id}) + "\n", encoding="utf-8")
    time.sleep(1)


def _remember_chat(token: str) -> str:
    data = _call(token, "getUpdates", API, json={"timeout": 0}, timeout=30)
    chat_id = ""
    for upd in data.get("result") or []:
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and chat.get("id"):
            chat_id = str(chat["id"])
    if not chat_id:
        return ""
    common.save_secret(CHAT_KEY, chat_id)
    log.info("[tg] чат запомнил: %s", chat_id)
    return chat_id


def _send_original(token: str, chat_id: str, path: Path, caption: str) -> None:
    # Документ, не «видео»: Telegram не пережимает файл, на телефон приходит оригинал.
    name = f"{path.parent.name}.mp4"
    with path.open("rb") as handle:
        _call(
            token, "sendDocument", API,
            data={"chat_id": chat_id, "caption": caption},
            files={"document": (name, handle, "video/mp4")},
            timeout=3600,
        )


def main() -> int:
    token = common.secret(TOKEN_KEY)
    api_id = common.secret(API_ID_KEY)
    api_hash = common.secret(API_HASH_KEY)
    missing = [
        name for name, value in (
            (TOKEN_KEY, token), (API_ID_KEY, api_id), (API_HASH_KEY, api_hash),
        ) if not value
    ]
    if missing:
        log.info("[tg] впиши в secrets.json: %s", ", ".join(missing))
        log.info("[tg] API_ID и API_HASH берутся на https://my.telegram.org в разделе API development tools")
        return 0
    try:
        _ensure_server(api_id, api_hash)
        _logout_cloud(token)
        me = _call(token, "getMe", API, timeout=60)
    except Exception as exc:
        log.error("[tg] сервер бота не готов: %s", exc)
        return 1
    username = ((me.get("result") or {}).get("username") or "").strip()
    log.info("[tg] бот @%s, отправляю оригиналы", username or "?")

    chat_id = common.secret(CHAT_KEY)
    if not chat_id:
        try:
            chat_id = _remember_chat(token)
        except Exception as exc:
            log.error("[tg] не прочитал сообщения боту: %s", exc)
            return 1
    if not chat_id:
        log.info("[tg] напиши боту /start в личке и запусти модуль снова")
        return 0

    sent = _load_sent()
    queue = [row for row in _parts() if row[0] not in sent]
    log.info("[tg] к отправке: %d", len(queue))
    if not queue:
        log.info("=== итог: отправлено 0 ===")
        return 0

    done = 0
    for key, video, meta in queue:
        size_mb = video.stat().st_size / 1024 / 1024
        log.info("[tg] отправляю оригинал %s (%0.0f МБ)", key, size_mb)
        try:
            _send_original(token, chat_id, video, _caption(video, meta))
        except Exception as exc:
            log.error("[tg] не ушло %s: %s", key, exc)
            return 1
        sent.add(key)
        _save_sent(sent)
        done += 1
        log.info("[tg] ушло: %s", key)
    log.info("=== итог: отправлено %d ===", done)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
