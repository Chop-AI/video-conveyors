import asyncio
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message

# === НАСТРОЙКИ ===
TOKEN = "YOUR_INTAKE_BOT_TOKEN"  # Вставь свой токен сюда

# Корень проекта (…\Konveir 4); единая папка сырых мемов
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAVE_DIR = os.path.join(BASE_DIR, "input_memes")
LOCK_PATH = os.path.join(BASE_DIR, "drain_tg.lock")
LOG_PATH = os.path.join(BASE_DIR, "drain_tg.log")

bot = Bot(token=TOKEN)
dp = Dispatcher()

VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm")
API = f"https://api.telegram.org/bot{TOKEN}"


def log(line: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    text = f"[{stamp}] {line}\n"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        pass
    try:
        sys.stdout.buffer.write(text.encode("utf-8", "replace"))
        sys.stdout.buffer.flush()
    except Exception:
        pass


def api(method: str, **params):
    payload = {key: value for key, value in params.items() if value is not None}
    data = urllib.parse.urlencode(payload).encode()
    request = urllib.request.Request(API + "/" + method, data=data)
    delay = 2.0
    last_error = "telegram api failed"
    for _ in range(6):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = json_loads(response.read().decode("utf-8"))
            if body.get("ok"):
                return body["result"]
            last_error = str(body.get("description") or body)
            if "retry after" in last_error.lower():
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            raise RuntimeError(last_error)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            last_error = f"HTTP {error.code}: {detail[:300]}"
            if error.code == 429 or error.code >= 500:
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            raise RuntimeError(last_error) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = str(error)
            time.sleep(delay)
            delay = min(delay * 2, 30)
    raise RuntimeError(last_error)


def json_loads(text: str):
    import json

    return json.loads(text)


def media_of(message: dict):
    if message.get("video"):
        return message["video"], ".mp4"
    if message.get("animation"):
        return message["animation"], ".mp4"
    if message.get("video_note"):
        return message["video_note"], ".mp4"
    document = message.get("document") or {}
    if not document:
        return None, None
    mime = (document.get("mime_type") or "").lower()
    name = (document.get("file_name") or "").lower()
    if mime.startswith("video/") or name.endswith(VIDEO_EXT):
        ext = os.path.splitext(name)[1].lower() or ".mp4"
        if ext not in VIDEO_EXT:
            ext = ".mp4"
        return document, ext
    return None, None


def download_file(file_path: str, dest: Path) -> None:
    url = f"https://api.telegram.org/file/bot{TOKEN}/{urllib.parse.quote(file_path)}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    delay = 2.0
    last_error = "download failed"
    for _ in range(5):
        try:
            request = urllib.request.Request(url)
            with urllib.request.urlopen(request, timeout=180) as response, partial.open("wb") as handle:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
            if partial.stat().st_size < 1000:
                raise RuntimeError(f"file too small: {partial.stat().st_size}")
            partial.replace(dest)
            return
        except Exception as error:
            last_error = str(error)
            partial.unlink(missing_ok=True)
            time.sleep(delay)
            delay = min(delay * 2, 20)
    raise RuntimeError(last_error)


def delete_message(message: dict) -> None:
    api(
        "deleteMessage",
        chat_id=message["chat"]["id"],
        message_id=message["message_id"],
    )


def save_message(message: dict) -> str:
    """Download a video and delete the chat message. Returns saved|deleted|skipped."""
    media, ext = media_of(message)
    if not media:
        delete_message(message)
        return "deleted"
    size = int(media.get("file_size") or 0)
    if size > 20 * 1024 * 1024:
        raise RuntimeError(f"file is too big for bot download: {size}")
    dest = Path(SAVE_DIR) / f"meme_{message['message_id']}{ext}"
    if not dest.is_file() or dest.stat().st_size < 1000:
        info = api("getFile", file_id=media["file_id"])
        download_file(info["file_path"], dest)
    try:
        delete_message(message)
    except RuntimeError as error:
        detail = str(error).lower()
        # Already gone, or Telegram will not delete it. The file is on disk.
        if "message to delete not found" not in detail and "message can't be deleted" not in detail:
            raise
        log(f"Файл сохранён, сообщение {message.get('message_id')} уже нельзя удалить: {error}")
    return "saved"


def acquire_lock():
    import msvcrt

    os.makedirs(BASE_DIR, exist_ok=True)
    handle = open(LOCK_PATH, "a+")
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def drain() -> int:
    lock = acquire_lock()
    if lock is None:
        log("Другой загрузчик уже забирает ролики. Выхожу.")
        return 0
    saved = deleted = failed = 0
    dates: list[int] = []
    offset = None
    stalls: dict[int, int] = {}
    try:
        pending = api("getWebhookInfo").get("pending_update_count")
        if pending == 0:
            return 0
        log(f"Забираю очередь бота. Сейчас в ней: {pending}")
        idle_tails = 0
        while True:
            updates = api("getUpdates", offset=offset, limit=100, timeout=0)
            if not updates:
                # Пачка могла ещё досылаться. Ждём два коротких хвоста, потом выходим.
                if saved + deleted == 0 or idle_tails >= 2:
                    break
                idle_tails += 1
                time.sleep(12)
                continue
            idle_tails = 0
            moved = False
            for update in updates:
                update_id = int(update["update_id"])
                message = update.get("message") or update.get("channel_post") or {}
                if not message:
                    offset = update_id + 1
                    moved = True
                    continue
                if message.get("date"):
                    dates.append(int(message["date"]))
                try:
                    kind = save_message(message)
                except Exception as error:
                    stalls[update_id] = stalls.get(update_id, 0) + 1
                    log(f"Не скачалось message_id={message.get('message_id')}: {error}")
                    if stalls[update_id] < 3:
                        time.sleep(2)
                        break
                    failed += 1
                    offset = update_id + 1
                    moved = True
                    log(f"Пропускаю message_id={message.get('message_id')} после 3 ошибок, в чате оставляю.")
                    continue
                if kind == "saved":
                    saved += 1
                else:
                    deleted += 1
                offset = update_id + 1
                moved = True
                done = saved + deleted
                if done and done % 25 == 0:
                    log(f"Готово {done}: скачано {saved}, без видео удалено {deleted}")
            if not moved:
                break
        if dates:
            first = datetime.fromtimestamp(min(dates)).strftime("%Y-%m-%d %H:%M")
            last = datetime.fromtimestamp(max(dates)).strftime("%Y-%m-%d %H:%M")
            span = f"{first} — {last}"
        else:
            span = "очереди не было"
        left = api("getWebhookInfo").get("pending_update_count")
        log(
            f"Очередь разобрана. Скачано {saved}, прочих сообщений удалено {deleted}, "
            f"ошибок {failed}. Даты: {span}. Осталось в очереди: {left}."
        )
        return 0 if failed == 0 else 1
    finally:
        lock.close()


async def save_video_file(message: Message, file_id: str, source: str):
    os.makedirs(SAVE_DIR, exist_ok=True)

    file_name = f"meme_{message.message_id}.mp4"
    file_path = os.path.join(SAVE_DIR, file_name)

    print(f"[~] Найдено видео ({source}). Скачиваю: {file_name} ...")

    try:
        file = await bot.get_file(file_id)
        await bot.download_file(file.file_path, file_path)
        print(f"[+] Успешно сохранено: {file_name}")

        try:
            await message.delete()
        except Exception as error:
            print(f"[!] Скачал, но не смог удалить сообщение: {error}")

    except Exception as error:
        print(f"[!] Ошибка при скачивании видео {file_name}: {error}")


@dp.message(F.video)
async def handle_video(message: Message):
    await save_video_file(message, message.video.file_id, "video")


@dp.message(F.document)
async def handle_document(message: Message):
    """Видео, отправленное как файл (не сжатое TG-видео)."""
    doc = message.document
    if not doc:
        return

    mime = (doc.mime_type or "").lower()
    name = (doc.file_name or "").lower()
    if not (mime.startswith("video/") or name.endswith(VIDEO_EXT)):
        print(f"[~] Документ пропущен (не видео): {doc.file_name or mime}")
        return

    await save_video_file(message, doc.file_id, "document")


@dp.message(F.animation)
async def handle_animation(message: Message):
    """GIF/animation — тоже часто кидают как мемы."""
    await save_video_file(message, message.animation.file_id, "animation")


@dp.message(F.video_note)
async def handle_video_note(message: Message):
    await save_video_file(message, message.video_note.file_id, "video_note")


async def listen() -> None:
    print("==================================================")
    print("Модуль 1 (Загрузчик) слушает новые видео.")
    print(f"Папка сохранения: {SAVE_DIR}")
    print("Остановка: Ctrl+C")
    print("==================================================")
    await dp.start_polling(bot)


if __name__ == "__main__":
    if "--listen" in sys.argv:
        asyncio.run(listen())
    else:
        raise SystemExit(drain())
