"""Watch output_ready / output_long → send to Telegram → archive by channel for longs."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile

# === НАСТРОЙКИ ===
TOKEN = "YOUR_SENDER_BOT_TOKEN"  # Токен от BotFather
CHAT_ID = "YOUR_CHAT_ID"  # Твой личный ID (цифры)

BASE_DIR = Path(__file__).resolve().parents[1]

OUTPUT_DIRS = [
    # (путь, тип: short|long)
    (BASE_DIR / "output_ready" / "MemeMotion", "short"),
    (BASE_DIR / "output_ready" / "VoidMemes", "short"),
    (BASE_DIR / "output_long" / "MemeMotion", "long"),
    (BASE_DIR / "output_long" / "VoidMemes", "long"),
]

# Шортсы после TG — сюда же смотрит module4 (сборка лонгов)
SENT_SHORTS = BASE_DIR / "sent_to_tg"
# Лонги после TG — только архив (ручная выгрузка уже в чате)
SENT_LONGS = BASE_DIR / "sent_longs"
# Одиночные исходники, которые нельзя ни слать, ни класть в лонги.
REJECTED_SHORTS = BASE_DIR / "rejected_shorts"

POLL_SEC = 5
# Ждём, пока рендер реально закончится (раньше хватало 1с → уходили недописанные куски)
STABLE_CHECKS = 5
STABLE_INTERVAL_SEC = 2.0
MIN_STABLE_BYTES = 2_000_000  # лонг: меньше почти наверняка обрубок
MIN_DURATION_SEC = 15.0
# Один сырой мем часто короче 10 секунд. В бот уходит только смонтированная пачка.
SHORT_MIN_BYTES = 150_000
SHORT_MIN_DURATION_SEC = 15.0
DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")

_FFMPEG: str | None = None


def _ffmpeg_exe() -> str | None:
    global _FFMPEG
    if _FFMPEG is not None:
        return _FFMPEG or None
    try:
        import imageio_ffmpeg

        _FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        _FFMPEG = ""
    return _FFMPEG or None


def unique_dest(dest_dir: Path, filename: str) -> Path:
    base, ext = os.path.splitext(filename)
    candidate = dest_dir / filename
    n = 1
    while candidate.exists():
        candidate = dest_dir / f"{base}_{n}{ext}"
        n += 1
    return candidate


def is_junk_name(file_name: str) -> bool:
    upper = file_name.upper()
    if "TEMP_MPY" in upper:
        return True
    lower = file_name.lower()
    if lower.endswith(".partial.mp4") or lower.endswith(".tmp.mp4"):
        return True
    if lower.endswith(".partial") or lower.endswith(".tmp"):
        return True
    return False


def file_seems_locked(path: Path) -> bool:
    """True, если файл ещё кто-то держит на запись (рендер)."""
    try:
        with open(path, "rb+") as f:
            f.seek(0, os.SEEK_END)
        return False
    except OSError:
        return True


def probe_duration_sec(path: Path) -> float | None:
    ff = _ffmpeg_exe()
    if not ff:
        return None
    try:
        proc = subprocess.run(
            [ff, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = DURATION_RE.search(proc.stderr or "")
    if not m:
        return None
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def wait_file_ready(path: Path, min_bytes: int, min_duration: float) -> bool:
    """Файл готов: размер стабилен несколько секунд, не мелкий, есть нормальная длительность."""
    last = -1
    for _ in range(STABLE_CHECKS):
        try:
            if file_seems_locked(path):
                return False
            size = path.stat().st_size
        except OSError:
            return False
        if size < min_bytes:
            return False
        if last >= 0 and size != last:
            return False
        last = size
        time.sleep(STABLE_INTERVAL_SEC)

    try:
        if path.stat().st_size != last:
            return False
    except OSError:
        return False

    dur = probe_duration_sec(path)
    if dur is None:
        print(f"[!] Пропуск (не читается duration): {path.name}")
        return False
    if dur < min_duration:
        print(f"[!] Пропуск (слишком короткий {dur:.1f}с): {path.name}")
        return False
    return True


def youtube_meta(channel: str, is_long: bool) -> dict:
    uploader = Path(__file__).resolve().parents[2] / "Uploader"
    try:
        if str(uploader) not in sys.path:
            sys.path.insert(0, str(uploader))
        from counters_lib import build_meta

        return build_meta(channel, kind="long" if is_long else "short")
    except Exception as exc:
        print(f"[!] Метаданные YouTube недоступны ({exc}). Беру короткую подпись.")
        return {"title": channel, "description": "", "tags": []}


# Подпись ролика: куда его выкладывать. Текст ниже — отдельно, чтобы копировать как есть.
CHANNEL_HANDLE = {
    "MemeMotion": "@MemeMotion",
    "VoidMemes": "@VoidMemes",
}
# Крупные метки TikTok идут первыми, затем метки самого канала.
TIKTOK_BOOST = (
    "fyp",
    "foryou",
    "foryoupage",
    "viral",
    "trending",
    "memes",
    "funny",
    "comedy",
    "xyzbca",
)


def _hashtag(tag: str) -> str:
    word = re.sub(r"[^a-z0-9]", "", str(tag).lower())
    if not word:
        return ""
    return "#" + word


def tiktok_caption(title: str, tags: list) -> str:
    """Название ролика и пачка хештегов одним текстом под подпись TikTok."""
    chosen: list[str] = []
    seen: set[str] = set()
    for raw in list(TIKTOK_BOOST) + list(tags or []):
        tag = _hashtag(raw)
        if not tag or tag in seen:
            continue
        seen.add(tag)
        chosen.append(tag)
        if len(chosen) >= 20:
            break
    body = f"{title}\n\n{' '.join(chosen)}".strip()
    return body[:2200]


def post_texts(channel: str, md: dict) -> tuple[str, list[str]]:
    """Подпись видео и три отдельных сообщения: YouTube title, description, TikTok."""
    handle = CHANNEL_HANDLE.get(channel, f"@{channel}")
    caption = f"Ролик {handle}"
    title = str(md.get("title") or "").strip()
    description = str(md.get("description") or "").strip()
    tiktok = tiktok_caption(title, md.get("tags") or [])
    notes = [part[:4096] for part in (title, description, tiktok) if part]
    return caption, notes


def archive_after_send(src: Path, channel: str, is_long: bool) -> Path:
    if is_long:
        dest_dir = SENT_LONGS / channel
    else:
        dest_dir = SENT_SHORTS / channel
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_dest(dest_dir, src.name)
    shutil.move(str(src), str(dest))
    return dest


async def process_once(bot: Bot) -> int:
    sent = 0

    for folder, kind in OUTPUT_DIRS:
        if not folder.is_dir():
            continue

        channel = folder.name

        for file_name in sorted(os.listdir(folder)):
            if not file_name.lower().endswith(".mp4"):
                continue
            if is_junk_name(file_name):
                print(f"[!] Пропуск мусора/partial: {file_name}")
                continue

            src = folder / file_name
            if not src.is_file():
                continue
            is_long = kind == "long" or file_name.startswith("Long_")
            if not is_long:
                dur = probe_duration_sec(src)
                try:
                    size = src.stat().st_size
                except OSError:
                    continue
                if dur is not None and size >= SHORT_MIN_BYTES and dur < SHORT_MIN_DURATION_SEC:
                    rejected = REJECTED_SHORTS / channel
                    rejected.mkdir(parents=True, exist_ok=True)
                    dest = unique_dest(rejected, src.name)
                    shutil.move(str(src), str(dest))
                    print(f"[!] Убрал короткий исходник ({dur:.1f}с), в бот не отправляю: {dest.name}")
                    continue
            if is_long:
                ready = wait_file_ready(src, MIN_STABLE_BYTES, MIN_DURATION_SEC)
            else:
                ready = wait_file_ready(src, SHORT_MIN_BYTES, SHORT_MIN_DURATION_SEC)
            if not ready:
                continue

            label = "Long" if is_long else "Short"
            print(f"[~] Отправляю {label}: {file_name} (#{channel})...")

            try:
                md = youtube_meta(channel, is_long)
                caption, notes = post_texts(channel, md)
                video_file = FSInputFile(str(src))
                sent_message = await bot.send_video(
                    chat_id=CHAT_ID,
                    video=video_file,
                    caption=caption,
                )
                for note in notes:
                    await bot.send_message(chat_id=CHAT_ID, text=note)
                try:
                    from tg_ready_stock import remember

                    remember(
                        channel,
                        "long" if is_long else "short",
                        sent_message.message_id,
                        caption,
                    )
                except Exception as remember_error:
                    print(f"[!] Видео ушло, но очередь бота не записалась: {remember_error}")

                dest = archive_after_send(src, channel, is_long)
                print(f"[+] Отправлено → {dest}")
                sent += 1
                await asyncio.sleep(2.5)

            except Exception as e:
                print(f"[!] Ошибка при отправке {file_name}: {e}")

    return sent


async def main() -> None:
    for channel in ("MemeMotion", "VoidMemes"):
        (SENT_SHORTS / channel).mkdir(parents=True, exist_ok=True)
        (SENT_LONGS / channel).mkdir(parents=True, exist_ok=True)

    bot = Bot(token=TOKEN)

    print("=" * 50)
    print("Модуль 3: Telegram watcher (ручная выгрузка)")
    print(f"  шортсы → {SENT_SHORTS}/{{канал}}/  (сырьё для лонгов)")
    print(f"  лонги  → {SENT_LONGS}/{{канал}}/")
    print(
        f"  готовность: size≥{MIN_STABLE_BYTES // 1_000_000}MB, "
        f"stable {STABLE_CHECKS}×{STABLE_INTERVAL_SEC}s, "
        f"duration≥{MIN_DURATION_SEC}s"
    )
    print("  Остановка: Ctrl+C")
    print("=" * 50)

    try:
        while True:
            try:
                n = await process_once(bot)
                if n == 0:
                    await asyncio.sleep(POLL_SEC)
            except Exception as e:
                print(f"[!] {e}")
                await asyncio.sleep(POLL_SEC)
    except KeyboardInterrupt:
        print("\n[stop]")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
