import json
import os
import re
import random
import shutil
import subprocess
import tempfile
import time
import traceback

import imageio_ffmpeg

# === НАСТРОЙКИ ПУТЕЙ ===
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Шортсы сюда кладёт module3_tg_sender после отправки в TG (по каналам)
SENT_DIR = os.path.join(BASE_DIR, "sent_to_tg")
ARCHIVE_LONG_DIR = os.path.join(SENT_DIR, "archive_long")

OUTPUT_LONG_DIR = os.path.join(BASE_DIR, "output_long")
BROKEN_DIR = os.path.join(BASE_DIR, "broken")
MUSIC_DIR = os.path.join(BASE_DIR, "music_fun")
WORK_DIR = os.path.join(BASE_DIR, "_long_work")
CHANNEL_TURN_PATH = os.path.join(BASE_DIR, "channel_turn.json")
POLL_SEC = 30

OUT_LONG_M = os.path.join(OUTPUT_LONG_DIR, "MemeMotion")
OUT_LONG_V = os.path.join(OUTPUT_LONG_DIR, "VoidMemes")

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

LONG_W, LONG_H = 1920, 1080
TARGET_FPS = 30
MIN_SHORTS = 3
MUSIC_VOLUME_MIN = 0.05
MUSIC_VOLUME_MAX = 0.10

AUDIO_EXTS = (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac")

CHANNELS = [
    {"name": "MemeMotion", "out_dir": OUT_LONG_M},
    {"name": "VoidMemes", "out_dir": OUT_LONG_V},
]

for folder in [
    SENT_DIR,
    ARCHIVE_LONG_DIR,
    OUTPUT_LONG_DIR,
    OUT_LONG_M,
    OUT_LONG_V,
    BROKEN_DIR,
    WORK_DIR,
    os.path.join(ARCHIVE_LONG_DIR, "MemeMotion"),
    os.path.join(ARCHIVE_LONG_DIR, "VoidMemes"),
]:
    os.makedirs(folder, exist_ok=True)


def unique_dest(dest_dir, filename):
    base, ext = os.path.splitext(filename)
    candidate = os.path.join(dest_dir, filename)
    n = 1
    while os.path.exists(candidate):
        candidate = os.path.join(dest_dir, f"{base}_{n}{ext}")
        n += 1
    return candidate


def move_to(src_path, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    dest = unique_dest(dest_dir, os.path.basename(src_path))
    shutil.move(src_path, dest)
    return dest


def is_junk_name(name):
    """Временные аудио MoviePy и прочий мусор — не шортсы."""
    upper = name.upper()
    return "TEMP_MPY" in upper or name.startswith("Long_")


def list_channel_shorts(channel_name):
    """Шортсы канала в sent_to_tg/{Channel}/ready_{Channel}_*.mp4 или плоско в sent_to_tg/."""
    prefix = f"ready_{channel_name}_"
    search_dirs = [
        os.path.join(SENT_DIR, channel_name),
        SENT_DIR,
    ]
    files = []
    seen = set()
    for folder in search_dirs:
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if not os.path.isfile(path) or not name.endswith(".mp4"):
                continue
            if is_junk_name(name):
                print(f"[!] Мусорный файл → broken: {name}")
                move_to(path, BROKEN_DIR)
                continue
            if name.startswith(prefix) and name not in seen:
                # store relative as channel/name or just name for move helpers
                rel = name if folder == SENT_DIR else os.path.join(channel_name, name)
                files.append(rel)
                seen.add(name)
    return sorted(files)


def list_music_tracks():
    if not os.path.isdir(MUSIC_DIR):
        return []
    return [f for f in os.listdir(MUSIC_DIR) if f.lower().endswith(AUDIO_EXTS)]


def run_ffmpeg(args, label):
    cmd = [FFMPEG, "-y", *args]
    print(f"[~] ffmpeg: {label}")
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        tail = (proc.stderr or "")[-800:]
        raise RuntimeError(f"ffmpeg failed ({label}):\n{tail}")
    return proc


def short_to_landscape(src_path, dst_path):
    """
    9:16 → 16:9: по центру оригинал, по бокам заблюренный фон.
    Делается через ffmpeg (быстро и без KeyError video_fps).
    """
    # bg: растянуть/обрезать на 1920x1080 + blur
    # fg: вписать по высоте 1080 и наложить по центру
    filter_complex = (
        f"[0:v]scale={LONG_W}:{LONG_H}:force_original_aspect_ratio=increase,"
        f"crop={LONG_W}:{LONG_H},"
        f"gblur=sigma=25[bg];"
        f"[0:v]scale=-2:{LONG_H}[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[v]"
    )
    run_ffmpeg(
        [
            "-i", src_path,
            "-filter_complex", filter_complex,
            "-map", "[v]",
            "-map", "0:a?",
            "-r", str(TARGET_FPS),
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "20",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            dst_path,
        ],
        os.path.basename(src_path),
    )


def concat_clips(clip_paths, dst_path):
    """Склейка без перекодирования видео (concat demuxer)."""
    list_path = dst_path + ".txt"
    with open(list_path, "w", encoding="utf-8") as f:
        for p in clip_paths:
            # ffmpeg concat: экранируем одинарные кавычки в пути
            safe = p.replace("\\", "/").replace("'", r"'\''")
            f.write(f"file '{safe}'\n")
    try:
        run_ffmpeg(
            [
                "-f", "concat",
                "-safe", "0",
                "-i", list_path,
                "-c", "copy",
                dst_path,
            ],
            "concat",
        )
    finally:
        if os.path.exists(list_path):
            os.remove(list_path)


def mix_background_music(video_path, music_path, volume, dst_path):
    """Подкладывает музыку на всю длину ролика (loop), громкость 5–10%."""
    # duration=first — длина как у видео; music крутится через stream_loop
    filter_complex = (
        f"[1:a]volume={volume:.3f}[bg];"
        f"[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2[aout]"
    )
    run_ffmpeg(
        [
            "-i", video_path,
            "-stream_loop", "-1",
            "-i", music_path,
            "-filter_complex", filter_complex,
            "-map", "0:v",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            dst_path,
        ],
        "music mix",
    )


def assemble_long_for_channel(channel, shorts, music_tracks):
    channel_name = channel["name"]
    print(f"\n==================================================")
    print(f"[~] Лонг для #{channel_name}: {len(shorts)} шортсов")
    print(f"==================================================")

    random.shuffle(shorts)

    channel_work = os.path.join(WORK_DIR, channel_name)
    if os.path.isdir(channel_work):
        shutil.rmtree(channel_work, ignore_errors=True)
    os.makedirs(channel_work, exist_ok=True)

    landscape_paths = []
    used_shorts = []

    try:
        for i, name in enumerate(shorts, 1):
            src = os.path.join(SENT_DIR, name)
            dst = os.path.join(channel_work, f"clip_{i:03d}.mp4")
            print(f"[~] ({i}/{len(shorts)}) {name} → 16:9 + blur sides...")
            try:
                short_to_landscape(src, dst)
                landscape_paths.append(dst)
                used_shorts.append(name)
            except Exception as e:
                print(f"[!] Не удалось обработать {name}: {e}")
                if os.path.exists(src):
                    move_to(src, BROKEN_DIR)
                    print(f"[!] Убран в broken: {name}")

        if len(landscape_paths) < MIN_SHORTS:
            print(
                f"[!] После фильтрации осталось {len(landscape_paths)} клипов "
                f"(нужно ≥ {MIN_SHORTS}) — лонг не собираю."
            )
            return False

        merged_path = os.path.join(channel_work, "merged.mp4")
        print("[~] Склеиваю шортсы в лонг...")
        concat_clips(landscape_paths, merged_path)

        out_name = f"Long_{channel_name}_{random.randint(1000, 9999)}.mp4"
        out_path = os.path.join(channel["out_dir"], out_name)

        if music_tracks:
            track_name = random.choice(music_tracks)
            volume = random.uniform(MUSIC_VOLUME_MIN, MUSIC_VOLUME_MAX)
            print(f"[~] Фон. музыка: {track_name} (громкость {int(volume * 100)}%)")
            music_path = os.path.join(MUSIC_DIR, track_name)
            mix_background_music(merged_path, music_path, volume, out_path)
        else:
            print("[!] music_fun пуста — лонг без фоновой музыки.")
            shutil.copy2(merged_path, out_path)

        archive_dir = os.path.join(ARCHIVE_LONG_DIR, channel_name)
        for name in used_shorts:
            src = os.path.join(SENT_DIR, name)
            if os.path.exists(src):
                move_to(src, archive_dir)

        print(f"[+] Лонг готов: {out_path}")
        print(f"[+] Использованные шортсы → {archive_dir}")
        return True

    except Exception as e:
        print(f"[!] Ошибка сборки лонга #{channel_name}: {e}")
        traceback.print_exc()
        print("[!] Успешно обработанные шортсы оставлены в sent_to_tg.")
        return False

    finally:
        shutil.rmtree(channel_work, ignore_errors=True)


def _load_turn_idx(n):
    try:
        with open(CHANNEL_TURN_PATH, "r", encoding="utf-8") as f:
            return int(json.load(f).get("next_index", 0)) % max(1, n)
    except Exception:
        return 0


def _save_turn_idx(idx):
    with open(CHANNEL_TURN_PATH, "w", encoding="utf-8") as f:
        json.dump({"next_index": int(idx)}, f, ensure_ascii=False, indent=2)


def run_once():
    music_tracks = list_music_tracks()
    created = 0
    n = len(CHANNELS)
    start = _load_turn_idx(n)
    ordered = CHANNELS[start:] + CHANNELS[:start]
    for channel in ordered:
        shorts = list_channel_shorts(channel["name"])
        if len(shorts) < MIN_SHORTS:
            print(
                f"[~] #{channel['name']}: шортсов {len(shorts)} "
                f"(нужно ≥ {MIN_SHORTS}) — жду."
            )
            continue
        if assemble_long_for_channel(channel, shorts, music_tracks):
            created += 1
            nxt = (CHANNELS.index(channel) + 1) % n
            _save_turn_idx(nxt)
            print(f"[turn] next channel={CHANNELS[nxt]['name']}")
            break  # one channel per successful pass
    return created


def main():
    print("==================================================")
    print("Модуль 4: лонги watcher (ffmpeg)")
    print(f"  сырьё     : sent_to_tg/{{канал}}/ready_*.mp4")
    print(f"  архив     : sent_to_tg/archive_long/{{канал}}/")
    print(f"  результат : output_long/{{канал}}/ → снова module3 (TG)")
    print("  Остановка: Ctrl+C")
    print("==================================================")
    print(f"[~] Треков в music_fun: {len(list_music_tracks())}")

    while True:
        try:
            n = run_once()
            if n:
                print(f"[+] Лонгов создано за проход: {n}")
            time.sleep(POLL_SEC)
        except KeyboardInterrupt:
            print("\n[stop]")
            break
        except Exception as e:
            print(f"[!] {e}")
            traceback.print_exc()
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
