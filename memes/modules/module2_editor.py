import os
import json
import random
import shutil
import gc
import time
import numpy as np
from moviepy.audio.AudioClip import AudioArrayClip
from moviepy.editor import VideoFileClip, ImageClip, concatenate_videoclips, vfx, CompositeVideoClip

# === НАСТРОЙКИ ПУТЕЙ ===
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INPUT_DIR = os.path.join(BASE_DIR, "input_memes")
OUTPUT_DIR = os.path.join(BASE_DIR, "output_ready")
ARCHIVE_DIR = os.path.join(BASE_DIR, "archive")
BROKEN_DIR = os.path.join(BASE_DIR, "broken")
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
CHANNEL_STATE_PATH = os.path.join(BASE_DIR, "channel_turn.json")

OUT_M = os.path.join(OUTPUT_DIR, "MemeMotion")
OUT_V = os.path.join(OUTPUT_DIR, "VoidMemes")

# Пачка клипов до ~40 сек. В начале короткая надпись, между клипами заставка канала.
TARGET_DURATION = 40.0
MIN_BATCH_DURATION = 20.0
# Один исходник не длиннее 15 сек, иначе пачка снова схлопывается в один ролик.
MAX_CLIP_SEC = 15.0
TITLE_CARD_SEC = 0.35
POLL_SEC = 15

for folder in [INPUT_DIR, OUTPUT_DIR, ARCHIVE_DIR, BROKEN_DIR, ASSETS_DIR, OUT_M, OUT_V]:
    os.makedirs(folder, exist_ok=True)


def make_vertical(clip):
    """Оптимизированная подгонка под вертикальный формат без утечек памяти"""
    resized_clip = clip.resize(width=1080)
    return resized_clip.on_color(size=(1080, 1920), color=(0, 0, 0), pos="center")


def compilation_title_card():
    """Чёрный кадр с надписью. Стоит в самом начале вместо брендовой заставки."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1080, 1920), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = None
    for path in (
        r"C:\Windows\Fonts\impact.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
    ):
        if os.path.isfile(path):
            font = ImageFont.truetype(path, 92)
            break
    if font is None:
        font = ImageFont.load_default()
    lines = ["Memes", "Compilation"]
    gap = 18
    boxes = [draw.textbbox((0, 0), line, font=font) for line in lines]
    heights = [box[3] - box[1] for box in boxes]
    total_h = sum(heights) + gap
    y = (1920 - total_h) // 2
    for line, box, height in zip(lines, boxes, heights):
        width = box[2] - box[0]
        x = (1080 - width) // 2 - box[0]
        draw.text((x, y - box[1]), line, font=font, fill=(255, 255, 255))
        y += height + gap
    return ImageClip(np.array(image)).set_duration(TITLE_CARD_SEC)


def ensure_audio(clip):
    """Без звука склейка с клипами, где звук есть, падает. Тишина — нормальная дорожка."""
    if clip.audio is not None:
        return clip
    fps = 44100
    samples = max(1, int(round(float(clip.duration or 0) * fps)))
    silent = np.zeros((samples, 2), dtype=np.float32)
    return clip.set_audio(AudioArrayClip(silent, fps=fps))


def unique_dest(dest_dir, filename):
    """Если имя уже занято — добавляем суффикс, чтобы не перезаписать."""
    base, ext = os.path.splitext(filename)
    candidate = os.path.join(dest_dir, filename)
    n = 1
    while os.path.exists(candidate):
        candidate = os.path.join(dest_dir, f"{base}_{n}{ext}")
        n += 1
    return candidate


def move_to(src_path, dest_dir):
    dest = unique_dest(dest_dir, os.path.basename(src_path))
    shutil.move(src_path, dest)
    return dest


def load_next_channel_index(num_channels):
    """Чей сейчас ход. Между запусками помним очередь в channel_turn.json."""
    try:
        with open(CHANNEL_STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        idx = int(data.get("next_index", 0))
        return idx % num_channels
    except (FileNotFoundError, json.JSONDecodeError, TypeError, ValueError):
        return 0


def save_next_channel_index(idx):
    with open(CHANNEL_STATE_PATH, "w", encoding="utf-8") as f:
        json.dump({"next_index": idx}, f, ensure_ascii=False, indent=2)


def quarantine_broken(meme_file):
    src = os.path.join(INPUT_DIR, meme_file)
    if not os.path.exists(src):
        return
    dest = move_to(src, BROKEN_DIR)
    print(f"[!] Битый клип → broken: {os.path.basename(dest)}")


def list_input_mp4():
    try:
        return [f for f in os.listdir(INPUT_DIR) if f.lower().endswith(".mp4")]
    except FileNotFoundError:
        os.makedirs(INPUT_DIR, exist_ok=True)
        return []


def sleep_until_input_changes(reason: str, snapshot: frozenset[str]) -> frozenset[str]:
    """Не хватает клипов. Запоминаем набор и выходим, чтобы не держать слот супервизора."""
    hold = os.path.join(INPUT_DIR, ".editor_hold.json")
    payload = {"reason": reason, "files": sorted(snapshot)}
    with open(hold, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n[hold] {reason}", flush=True)
    print("[hold] Исходников мало. Выхожу, слот супервизора свободен.", flush=True)
    raise SystemExit(0)


def _stay_in_background() -> None:
    """Рендер не должен забирать все ядра и подвисать весь компьютер."""
    if os.name != "nt":
        return
    try:
        import ctypes
        below_normal = 0x00004000
        ctypes.windll.kernel32.SetPriorityClass(
            ctypes.windll.kernel32.GetCurrentProcess(), below_normal
        )
    except Exception:
        pass


def main():
    _stay_in_background()
    print("==================================================")
    print("🎬 Монтаж шортсов: пачка клипов ~40 сек и заставка канала между ними")
    print(f"   Ждёт input_memes; короче {int(MIN_BATCH_DURATION)} сек не публикует")
    print("   Остановка: Ctrl+C")
    print("==================================================")

    channels = [
        {"name": "MemeMotion", "trans": "logo_animM.mp4", "water": "logoM.jpg", "out_dir": OUT_M},
        {"name": "VoidMemes", "trans": "logo_animV.mp4", "water": "logoV.jpg", "out_dir": OUT_V},
    ]

    next_channel_idx = load_next_channel_index(len(channels))
    print(f"[~] Очередь каналов: следующим будет {channels[next_channel_idx]['name']}")

    videos_created = 0

    try:
        while True:
            all_memes = list_input_mp4()

            if not all_memes:
                sleep_until_input_changes(
                    "input_memes пуст — жду видео из Telegram.",
                    frozenset(),
                )
                continue

            random.shuffle(all_memes)

            selected_memes = []
            current_duration = 0.0
            for candidate in all_memes:
                clip_path = os.path.join(INPUT_DIR, candidate)
                try:
                    with VideoFileClip(clip_path) as temp_clip:
                        clip_duration = float(temp_clip.duration or 0)
                except Exception:
                    print(f"[!] Ошибка чтения {candidate}, убираю из очереди...")
                    quarantine_broken(candidate)
                    continue
                if clip_duration < 1.0:
                    quarantine_broken(candidate)
                    continue
                take = min(clip_duration, MAX_CLIP_SEC)
                # Один длинный исходник не публикуем, пока рядом есть клип, который ещё влезает.
                if selected_memes and current_duration + take > 55.0:
                    if len(selected_memes) >= 2 and current_duration >= TARGET_DURATION:
                        break
                    continue
                selected_memes.append(candidate)
                current_duration += take
                if current_duration >= TARGET_DURATION and len(selected_memes) >= 2:
                    break

            if len(selected_memes) < 2:
                sleep_until_input_changes(
                    "Для монтажа нужно минимум два клипа. Жду ещё исходники.",
                    frozenset(list_input_mp4()),
                )
                continue

            if not selected_memes:
                sleep_until_input_changes(
                    "Во входе не осталось целых клипов — жду новые.",
                    frozenset(list_input_mp4()),
                )
                continue

            remaining_after = [
                name for name in list_input_mp4() if name not in selected_memes
            ]
            if current_duration < MIN_BATCH_DURATION and not remaining_after:
                sleep_until_input_changes(
                    f"Набралось ~{int(current_duration)} сек, для монтажа нужно от {int(MIN_BATCH_DURATION)}.",
                    frozenset(list_input_mp4()),
                )
                continue

            selected_channel = channels[next_channel_idx]
            print("\n--------------------------------------------------")
            print(
                f"[~] Сборка шортса #{videos_created + 1} "
                f"(~{int(current_duration)} сек, фрагментов: {len(selected_memes)})"
            )
            print(f"[~] Канал: {selected_channel['name']}")

            trans_path = os.path.join(ASSETS_DIR, selected_channel["trans"])
            water_path = os.path.join(ASSETS_DIR, selected_channel["water"])
            if not os.path.isfile(trans_path) or not os.path.isfile(water_path):
                print(f"[!] Нет заставки или водяного знака: {trans_path}")
                time.sleep(POLL_SEC)
                continue

            final_clips = []
            loaded_source_clips = []

            try:
                title_card = ensure_audio(compilation_title_card())
                loaded_source_clips.append(title_card)
                final_clips.append(title_card)

                for i, meme_file in enumerate(selected_memes):
                    clip_path = os.path.join(INPUT_DIR, meme_file)
                    try:
                        clip = VideoFileClip(clip_path)
                    except Exception:
                        print(f"[!] Ошибка открытия {meme_file} при монтаже, в broken...")
                        quarantine_broken(meme_file)
                        raise RuntimeError(f"broken during assemble: {meme_file}")

                    loaded_source_clips.append(clip)
                    if clip.duration and clip.duration > MAX_CLIP_SEC:
                        clip = clip.subclip(0, MAX_CLIP_SEC)
                    speed_factor = random.uniform(1.02, 1.06)
                    clip_fx = clip.fx(vfx.speedx, speed_factor)
                    if random.random() > 0.7:
                        clip_fx = clip_fx.fx(vfx.mirror_x)
                    final_clips.append(ensure_audio(make_vertical(clip_fx)))

                    if i < len(selected_memes) - 1:
                        transition = VideoFileClip(trans_path)
                        loaded_source_clips.append(transition)
                        final_clips.append(ensure_audio(make_vertical(transition)))

                print("[~] Склеиваю фрагменты и накладываю водяной знак...")
                base_video = concatenate_videoclips(final_clips, method="compose")

                watermark = (
                    ImageClip(water_path)
                    .resize(width=180)
                    .set_opacity(0.35)
                    .set_position(("right", 150))
                    .set_duration(base_video.duration)
                )

                final_video = CompositeVideoClip([base_video, watermark])

                output_filename = f"ready_{selected_channel['name']}_{random.randint(1000, 9999)}.mp4"
                output_path = os.path.join(selected_channel["out_dir"], output_filename)
                # Пишем во временный файл — watcher TG/Ready_Upload не должен
                # подхватывать ролик, пока рендер не закончен (иначе уходят обрубки).
                partial_path = output_path + ".partial.mp4"

                print(f"[~] Рендер: {output_filename} ...")
                try:
                    final_video.write_videofile(
                        partial_path,
                        fps=30,
                        codec="libx264",
                        audio_codec="aac",
                        preset="veryfast",
                        threads=2,
                        logger=None,
                    )
                except Exception:
                    if os.path.exists(partial_path):
                        try:
                            os.remove(partial_path)
                        except OSError:
                            pass
                    raise

                # Хвосты MoviePy (*TEMP_MPY*) не должны попасть в sent_to_tg
                for junk in os.listdir(selected_channel["out_dir"]):
                    if "TEMP_MPY" in junk.upper() and junk.lower().endswith(".mp4"):
                        try:
                            os.remove(os.path.join(selected_channel["out_dir"], junk))
                        except OSError:
                            pass

                final_video.close()
                base_video.close()
                watermark.close()

                # Атомарно публикуем готовый файл (на том же диске — replace)
                os.replace(partial_path, output_path)
            except Exception as e:
                print(f"[!] Сборка сорвалась: {e}")
                if str(e).startswith("broken during assemble"):
                    print("[!] Битый убран, пробую следующий набор. Очередь канала не сдвигаю.")
                    continue
                print(
                    f"[!] Сплю {POLL_SEC}с и попробую снова "
                    "(очередь канала не сдвигаю). Ctrl+C — стоп."
                )
                time.sleep(POLL_SEC)
                continue
            finally:
                for c in loaded_source_clips:
                    try:
                        c.close()
                    except Exception:
                        pass
                gc.collect()

            for meme_file in selected_memes:
                src = os.path.join(INPUT_DIR, meme_file)
                if os.path.exists(src):
                    move_to(src, ARCHIVE_DIR)

            print(f"[+] Шортс #{videos_created + 1} сохранен в: {selected_channel['out_dir']}")
            videos_created += 1

            # Успешный ролик → следующий канал в очереди (и запоминаем между запусками)
            next_channel_idx = (next_channel_idx + 1) % len(channels)
            save_next_channel_index(next_channel_idx)
            print(f"[~] Следующим будет: {channels[next_channel_idx]['name']}")
            if os.environ.get("MEME_EDITOR_ONCE") == "1":
                break

    except KeyboardInterrupt:
        print(f"\n[stop] Остановка. Всего создано шортсов за сессию: {videos_created}")


if __name__ == "__main__":
    main()
