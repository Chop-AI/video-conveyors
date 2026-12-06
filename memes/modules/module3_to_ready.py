"""Watch output_ready/output_long → Ready_Upload (+ meta). Also feed shorts_pool for longs."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
UPLOADER = Path(__file__).resolve().parents[2] / "Uploader"
sys.path.insert(0, str(UPLOADER))

from counters_lib import next_number, write_channel_metadata  # noqa: E402

READY_UPLOAD = BASE_DIR / "Ready_Upload"
SHORTS_POOL = BASE_DIR / "shorts_pool"

OUTPUT_DIRS = [
    (BASE_DIR / "output_ready" / "MemeMotion", "MemeMotion", "short"),
    (BASE_DIR / "output_ready" / "VoidMemes", "VoidMemes", "short"),
    (BASE_DIR / "output_long" / "MemeMotion", "MemeMotion", "long"),
    (BASE_DIR / "output_long" / "VoidMemes", "VoidMemes", "long"),
]

POLL_SEC = 5
STABLE_CHECKS = 5
STABLE_INTERVAL_SEC = 2.0
MIN_STABLE_BYTES = 2_000_000
MIN_DURATION_SEC = 15.0
# A single meme is often a few seconds and well under 2 MB.
SHORT_MIN_BYTES = 150_000
SHORT_MIN_DURATION_SEC = 3.0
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


def unique_dir(parent: Path, name: str) -> Path:
    candidate = parent / name
    n = 1
    while candidate.exists():
        candidate = parent / f"{name}_{n}"
        n += 1
    return candidate


def is_junk_name(file_name: str) -> bool:
    upper = file_name.upper()
    if "TEMP_MPY" in upper:
        return True
    lower = file_name.lower()
    return lower.endswith(".partial.mp4") or lower.endswith(".tmp.mp4")


def file_seems_locked(path: Path) -> bool:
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
    if dur is None or dur < min_duration:
        return False
    return True


def process_once() -> int:
    moved = 0
    READY_UPLOAD.mkdir(parents=True, exist_ok=True)

    for folder, channel, kind in OUTPUT_DIRS:
        if not folder.is_dir():
            continue
        for file_name in sorted(os.listdir(folder)):
            if not file_name.lower().endswith(".mp4"):
                continue
            if is_junk_name(file_name):
                print(f"[!] skip junk/partial: {file_name}")
                continue
            src = folder / file_name
            if not src.is_file():
                continue
            is_long = kind == "long" or file_name.startswith("Long_")
            if is_long:
                ready = wait_file_ready(src, MIN_STABLE_BYTES, MIN_DURATION_SEC)
            else:
                ready = wait_file_ready(src, SHORT_MIN_BYTES, SHORT_MIN_DURATION_SEC)
            if not ready:
                continue

            n = next_number(channel)
            slug = f"Part_{n:04d}" if not is_long else f"Long_{n:04d}"
            dest = unique_dir(READY_UPLOAD / channel, slug)
            dest.mkdir(parents=True, exist_ok=True)

            video_name = "final.mp4" if is_long else "short.mp4"
            shutil.move(str(src), str(dest / video_name))
            write_channel_metadata(dest, channel, n=n, kind="long" if is_long else "short")
            if not is_long:
                # copy into pool for module4 long assembly (keep original name)
                pool = SHORTS_POOL / channel
                pool.mkdir(parents=True, exist_ok=True)
                pool_name = f"ready_{channel}_{n}.mp4"
                shutil.copy2(str(dest / video_name), str(pool / pool_name))

            print(f"[+] {channel} {kind} n={n} → {dest}")
            moved += 1
    return moved


def main() -> None:
    print("Автовыгрузка мемов выключена.")
    print("Новые ролики уходят в Telegram через module3_tg_sender.py.")
    print("Очередь Ready_Upload не трогаем.")
    return
    print("=" * 50)
    print("Module 3: Ready_Upload watcher (без Telegram)")
    print(f"  out → {READY_UPLOAD}")
    print(f"  pool → {SHORTS_POOL}  (для лонгов)")
    print(
        f"  готовность: size≥{MIN_STABLE_BYTES // 1_000_000}MB, "
        f"stable {STABLE_CHECKS}×{STABLE_INTERVAL_SEC}s, "
        f"duration≥{MIN_DURATION_SEC}s"
    )
    print("  Остановка: Ctrl+C")
    print("=" * 50)
    while True:
        try:
            n = process_once()
            if n == 0:
                time.sleep(POLL_SEC)
        except KeyboardInterrupt:
            print("\n[stop]")
            break
        except Exception as e:
            print(f"[!] {e}")
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
