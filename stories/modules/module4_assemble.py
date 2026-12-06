"""Module 4 — сборка роликов по инструкции.

Для каждой части из instructions/<stem>.json:
1. Режем аудио по segments_to_keep (выкидываем segments_to_cut), склеиваем.
2. Лёгкие эффекты на голос: питч/темп ±2-4% + loudness-нормализация.
3. Накладываем на залипательный фон (9:16, анти-Content ID сдвиг/скорость).
4. Рендер через h264_nvenc в work/, потом module5 перенесёт в ready.

Минимальная нагрузка: по одной части за прогон, ffmpeg без re-encode где можно,
кодирование на NVENC (GPU).
"""
from __future__ import annotations

import json
import random
import subprocess
from pathlib import Path

import common
import look

CFG = common.load_config()
common.ensure_dirs(CFG)
log = common.setup_logger("module4_assemble")

FFMPEG = common.ffmpeg_path(CFG)
FFPROBE = common.ffprobe_path(CFG)
RAW_AUDIO = Path(CFG["raw_audio_dir"])
TRANS = Path(CFG["transcripts_dir"])
INSTR = Path(CFG["instructions_dir"])
BG_DIR = Path(CFG["raw_backgrounds_dir"])
WORK = Path(CFG["work_dir"])
V = CFG["video"]
FX = CFG["audio_fx"]
SUB = CFG.get("subtitles") or {}
BADGE = CFG.get("title_badge") or {}


def _wav_for_stem(stem: str) -> Path | None:
    """Найти wav по имени без wildcard-интерпретации скобок [id]."""
    target = stem + ".wav"
    for p in RAW_AUDIO.iterdir():
        if p.is_file() and p.name == target:
            return p
    return None


def _video_bitrate(path: Path) -> int:
    p = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=bit_rate",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        return int(float((p.stdout or "0").strip().splitlines()[-1]))
    except (TypeError, ValueError):
        return 0


def _video_size(path: Path) -> tuple[int, int]:
    p = subprocess.run(
        [FFPROBE, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        w, h = (p.stdout or "").strip().splitlines()[-1].split(",")[:2]
        return int(w), int(h)
    except (TypeError, ValueError, IndexError):
        return 0, 0


def _vertical_proxy(src: Path) -> Path:
    """Кадр 9:16 из 4K, уменьшенный до 1080×1920. Так кроп не растягивает 1080p."""
    out_dir = BG_DIR / "vertical"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (src.stem + "_q.mp4")
    if out.is_file() and out.stat().st_size > 1_000_000:
        return out
    w, h = _video_size(src)
    sharp = "unsharp=5:5:0.45:3:3:0.0"
    if h > w * 1.15:
        vf = f"scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:1920,{sharp}"
    else:
        vf = (
            "crop=trunc(ih*9/16/2)*2:ih:(in_w-trunc(ih*9/16/2)*2)/2:0,"
            f"scale=1080:1920:flags=lanczos,{sharp}"
        )
    cmd = [
        FFMPEG, "-y", "-i", str(src), "-an", "-vf", vf,
        "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-threads", "2",
        "-pix_fmt", "yuv420p", str(out),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0 or not out.is_file():
        log.error("[assemble] не собрался резкий фон %s: %s", src.name, (p.stderr or "")[-400:])
        return src
    log.info("[assemble] резкий фон: %s", src.name)
    return out


def _backgrounds() -> list[Path]:
    """Только исходники от 1440p. Из них заранее собирается резкий вертикальный кадр."""
    ranked = []
    for src in sorted(BG_DIR.glob("*.mp4")):
        _w, h = _video_size(src)
        br = _video_bitrate(src)
        if h >= 2160 and br >= 8_000_000:
            ranked.append((br, src))
    ranked.sort(reverse=True)
    if ranked:
        top = ranked[0][0]
        # Только самые плотные 4K: мягкий ролик не мешается с резким.
        best = [src for br, src in ranked if br >= max(10_000_000, top * 0.72)]
        return [_vertical_proxy(src) for src in best]
    log.warning("[assemble] нет резкого 4K, беру любой 2160p")
    fallback = []
    for src in sorted(BG_DIR.glob("*.mp4")):
        _w, h = _video_size(src)
        if h >= 2160 and _video_bitrate(src) >= 3_000_000:
            fallback.append(_vertical_proxy(src))
    return fallback or sorted(BG_DIR.glob("*.mp4"))


def _probe_duration(path: Path) -> float:
    p = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return float(p.stdout.strip())
    except Exception:
        return 0.0


# ---------- субтитры и плашка темы ----------

def _ass_time(sec: float) -> str:
    """Секунды -> ASS-таймкод h:mm:ss.cc (сотые)."""
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _hex_to_ass(rgb_hex: str) -> str:
    """'#RRGGBB' -> ASS &H00BBGGRR (BGR-порядок)."""
    t = (rgb_hex or "").strip().lstrip("#")
    if len(t) != 6:
        return "&H00FFFFFF"
    try:
        r = int(t[0:2], 16); g = int(t[2:4], 16); b = int(t[4:6], 16)
    except ValueError:
        return "&H00FFFFFF"
    return f"&H00{b:02X}{g:02X}{r:02X}"


def _wrap_text(text: str, max_chars: int, max_lines: int) -> list[str]:
    """Перенос текста по строкам (без разрыва слов)."""
    words = text.split()
    lines = []
    cur = ""
    for w in words:
        trial = (cur + " " + w).strip() if cur else w
        if len(trial) <= max_chars:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    # если всё равно слишком длинная строка — режем жёстко
    out = []
    for ln in lines:
        while len(ln) > max_chars:
            out.append(ln[:max_chars])
            ln = ln[max_chars:]
        out.append(ln)
    return out[:max_lines]


def build_ass(segs: list[dict], badge_title: str = "", part_label: str = "",
              offset: float = 0.0, accent_color: str = "") -> str:
    r"""Собрать единый ASS: караоке-карточка субтитров + карточка-заголовок.

    Субтитры: непрозрачная карточка (BorderStyle=3) со скруглением через
    \bord+BackColour, чёткая обводка, текст ровно по центру. Караоке через
    {\k}: ещё не произнесённое — белым (SecondaryColour), произнесённое —
    акцентным цветом (PrimaryColour). Тайминги строго из сегментов.
    """
    accent = _hex_to_ass(accent_color) if accent_color else BADGE.get(
        "accent_color", "&H00E8B84B")
    if not segs and not (badge_title and BADGE.get("enabled", True)):
        return ""
    font = SUB.get("font_name", "Arial")
    size = SUB.get("font_size", 56)
    bold = -1 if SUB.get("bold", True) else 0
    primary = SUB.get("primary_color", "&H0046DCFA")     # произнесённое
    secondary = SUB.get("secondary_color", "&H00FFFFFF") # ещё не произнесённое
    center_off = SUB.get("center_offset_y", 140)
    max_chars = SUB.get("max_chars_per_line", 30)
    max_lines = SUB.get("max_lines", 2)
    uppercase = SUB.get("uppercase", False)
    border_w = int(SUB.get("card_border_width", 4))
    border_color = SUB.get("card_border_color", "&H00FFFFFF")
    card_color = SUB.get("card_color", "&HFF000000")     # непрозрачный (FF)

    # непрозрачная подложка через BorderStyle=3 + BackColour; обводка Outline
    sub_style = (
        f"Style: Sub,{font},{size},{primary},{secondary},{border_color},{card_color},"
        f"{bold},0,0,0,100,100,0,0,3,{border_w},0,2,60,60,60,1"
    )
    styles = [sub_style]
    badge_st = badge_style_lines(accent)
    if badge_st:
        styles.append(badge_st)

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        "YCbCr Matrix: TV.709\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        + "\n".join(styles) + "\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    events = []
    badge_ev = build_ass_badge(badge_title, part_label, accent)
    if badge_ev:
        events.append(badge_ev)

    # --- субтитры: караоке по одному сегменту (надёжно, без потери слов) ---
    for s in segs:
        t = (s["text"] or "").strip()
        if not t:
            continue
        if uppercase:
            t = t.upper()
        s0 = float(s["start"])
        s1 = float(s["end"])
        # блок не длиннее ~1 строки чтения; длинные фразы режем по словам
        words = t.split()
        if not words:
            continue
        # разбиваем на порции по max_chars (учитывая перенос строки \N)
        chunks: list[list[str]] = []
        cur: list[str] = []
        cur_len = 0
        for w in words:
            add = len(w) + (1 if cur else 0)
            if cur and cur_len + add > max_chars:
                chunks.append(cur)
                cur = []
                cur_len = 0
            cur.append(w)
            cur_len += len(w) + (1 if len(cur) > 1 else 0)
        if cur:
            chunks.append(cur)
        if len(chunks) > max_lines:
            chunks = chunks[:max_lines]

        # тайминги слов: пропорционально длине сегмента
        all_words = [w for c in chunks for w in c]
        total_chars = sum(len(w) for w in all_words)
        dur = max(0.05, s1 - s0)
        word_times = []
        cursor = s0
        for i, w in enumerate(all_words):
            share = len(w) / max(1, total_chars) * dur
            word_times.append((cursor, cursor + share))
            cursor += share

        # собираем караоке-текст
        text_parts = []
        wi = 0
        for ci, chunk in enumerate(chunks):
            for j, w in enumerate(chunk):
                wt0, wt1 = word_times[wi]
                if wi > 0:
                    text_parts.append(" ")
                # \k — время произнесения этого слова
                text_parts.append(f"{{\\k{max(1, int((wt1 - wt0) * 100))}}}{_escape_ass(w)}")
                wi += 1
            if ci < len(chunks) - 1:
                text_parts.append("\\N")

        # показываем карточку с лёгким хвостом после фразы
        show_end = s1 + 0.25
        events.append(
            f"Dialogue: 1,{_ass_time(s0 + offset)},{_ass_time(show_end + offset)},"
            f"Sub,,0,0,0,,{''.join(text_parts)}"
        )
    return header + "\n".join(events) + "\n"


def _split_words_timed(start: float, end: float, text: str) -> list[tuple[str, float, float]]:
    """Разбить фразу на слова, время распределить пропорционально длине."""
    words = text.split()
    total = sum(len(w) for w in words) + max(0, len(words) - 1)
    if total <= 0 or not words:
        return []
    dur = max(0.1, end - start)
    out = []
    cursor = start
    for i, w in enumerate(words):
        share = (len(w) + (1 if i < len(words) - 1 else 0)) / total * dur
        out.append((w, cursor, cursor + share))
        cursor += share
    return out


def _rounded_rect(cx: float, cy: float, w: float, h: float, r: float) -> str:
    """ASS-вектор: скруглённый прямоугольник с центром (cx, cy)."""
    x0, y0 = cx - w / 2, cy - h / 2
    x1, y1 = cx + w / 2, cy + h / 2
    return (f"{x0+r:.0f} {y0:.0f} l {x1-r:.0f} {y0:.0f} "
            f"{x1-r/2:.0f} {y0:.0f} {x1:.0f} {y0+r/2:.0f} {x1:.0f} {y0+r:.0f} "
            f"l {x1:.0f} {y1-r:.0f} {x1:.0f} {y1-r/2:.0f} {x1-r/2:.0f} {y1:.0f} "
            f"{x1-r:.0f} {y1:.0f} l {x0+r:.0f} {y1:.0f} {x0+r/2:.0f} {y1:.0f} "
            f"{x0:.0f} {y1-r/2:.0f} {x0:.0f} {y1-r:.0f} l {x0:.0f} {y0+r:.0f} "
            f"{x0:.0f} {y0+r/2:.0f} {x0+r/2:.0f} {y0:.0f} {x0+r:.0f} {y0:.0f}")


def build_ass_subtitles(segs: list[dict], offset: float = 0.0) -> str:
    """Обратная совместимость: только субтитры, без закладки."""
    return build_ass(segs, "", "", offset)


def build_ass_badge(title: str, part_label: str, accent: str = "") -> str:
    """Карточка-заголовок в левом верхнем углу: непрозрачная, обводка,
    сильное скругление, текст по центру карточки.

    Возвращает события: подложка (BorderStyle=3, BadgeBox) + текст (Badge).
    """
    if not BADGE.get("enabled", True) or not title:
        return ""
    max_chars = BADGE.get("max_chars_per_line", 26)
    bsize = BADGE.get("font_size", 46)
    psize = BADGE.get("part_font_size", 42)
    ml = BADGE.get("margin_left", 30)
    mt = BADGE.get("margin_top", 40)
    border_w = int(BADGE.get("card_border_width", 3))
    border_color = BADGE.get("card_border_color", "&H00FFFFFF")
    card_color = BADGE.get("card_color", "&HFF16181D")  # непрозрачный тёмный
    pad = BADGE.get("card_pad", 18)

    tlines = _wrap_text(title, max_chars, 2)
    if not tlines:
        return ""

    body = "\\N".join(_escape_ass(x) for x in tlines)
    if part_label:
        body += f"\\N{{\\c{accent}\\fs{psize}}}{_escape_ass(part_label)}"

    # подложка: непрозрачный бокс (BorderStyle=3 в стиле Badge) строится
    # вокруг текста и центрируется автоматически
    events = [
        f"Dialogue: 0,0:00:00.00,9:59:59.99,Badge,,0,0,0,,{body}",
    ]
    return "\n".join(events)


def badge_style_lines(accent: str = "") -> str:
    """Стили ASS для плашки: подложка BadgeBox (BorderStyle=3) + текст Badge.

    Подложка — отдельный диалог с пустым текстом не нужен: используем сам текст
    Badge с BorderStyle=3 — бокс строится вокруг текста и центрируется по нему.
    """
    if not BADGE.get("enabled", True):
        return ""
    accent = accent or BADGE.get("accent_color", "&H00E8B84B")
    border_color = BADGE.get("card_border_color", "&H00FFFFFF")
    card_color = BADGE.get("card_color", "&HFF16181D")
    border_w = int(BADGE.get("card_border_width", 3))
    pad = BADGE.get("card_pad", 18)
    font = BADGE.get("font_name", "Arial")
    size = BADGE.get("font_size", 46)
    text_color = BADGE.get("text_color", "&H00FFFFFF")
    ml = BADGE.get("margin_left", 30)
    mt = BADGE.get("margin_top", 40)
    # BorderStyle=3 = непрозрачный бокс вокруг текста; Outline = обводка;
    # Alignment=7 = левый верхний угол.
    badge = (
        f"Style: Badge,{font},{size},{text_color},{accent},{border_color},{card_color},"
        f"-1,0,0,0,100,100,0,0,3,{border_w},{pad},7,{ml},{ml},{mt},1"
    )
    return badge


def _escape_ass(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def build_part_audio(wav: Path, keep: list[dict], cut: list[dict], out_wav: Path) -> bool:
    """Склеить нужные фрагменты, исключив вырезанные."""
    # строим список интервалов "keep" (оставляем), гарантируем сортировку
    keep_sorted = sorted(keep, key=lambda s: s["start"])
    # фильтр: применяем эффекты питч/темп через фильтр asetrate/atempo в финале
    concat_file = WORK / "concat.txt"
    lines = []
    for s in keep_sorted:
        t0 = max(0.0, float(s["start"]))
        t1 = float(s["end"])
        dur = t1 - t0
        if dur <= 0.05:
            continue
        lines.append(f"file '{str(wav).replace(chr(39), chr(39)*4)}'")
        # используем -ss/-t через segment через отдельные вырезки сложно; проще: один проход с filter_complex
    # Проще и надёжнее: конкатенация через filter_complex trim+atrim в один вызов
    n = len(keep_sorted)
    if n == 0:
        return False
    inputs = [["-i", str(wav)]]
    fc_parts = []
    for i, s in enumerate(keep_sorted):
        t0 = max(0.0, float(s["start"]))
        t1 = float(s["end"])
        fc_parts.append(f"[0:a]atrim=start={t0:.3f}:end={t1:.3f},asetpts=PTS-STARTPTS[a{i}]")
    concat_inputs = "".join(f"[a{i}]" for i in range(n))
    # лёгкий питч + темп + нормализация громкости
    pitch = random.uniform(FX["pitch_min"], FX["pitch_max"])
    tempo = random.uniform(FX["tempo_min"], FX["tempo_max"])
    rate = f"asetrate=48000*{pitch:.4f},aresample=48000"
    fc = ";".join(fc_parts)
    fc += f";{concat_inputs}concat=n={n}:v=0:a=1[cat]"
    fc += f";[cat]{rate},atempo={tempo:.4f},loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
    cmd = [FFMPEG, "-y"] + inputs[0] + ["-filter_complex", fc, "-map", "[aout]",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out_wav)]
    log.info("[assemble] склейка аудио части (питч=%.3f темп=%.3f)", pitch, tempo)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        log.error("[assemble] ошибка аудио: %s", p.stderr[-800:])
        return False
    return True


def make_part_video(audio_wav: Path, bg: Path, out_mp4: Path,
                    ass_path: Path | None = None, badge_title: str = "",
                    part_label: str = "") -> bool:
    """Наложить аудио на фон, кроп 1080x1920, рендер + субтитры + плашка темы."""
    aud_dur = _probe_duration(audio_wav)
    bg_dur = _probe_duration(bg)
    if bg_dur <= 0:
        log.error("[assemble] битый фон: %s", bg.name)
        return False
    # случайный старт в фоне (анти-Content ID), не выходя за пределы
    start = 0.0
    if FX.get("bg_random_start", True) and bg_dur > aud_dur + 1:
        start = random.uniform(0, bg_dur - aud_dur - 1)
    speed = random.uniform(FX["bg_speed_min"], FX["bg_speed_max"])
    # фон: кроп 9:16 + скорость + заглушка звука; голос поверх
    w = V["width"]; h = V["height"]; fps = V["fps"]
    vf = f"crop=ih*{w}/{h}:ih,scale={w}:{h},setpts=PTS/{speed:.4f},fps={fps}"

    # «премиальный» оверлей: лёгкое виньетирование и мягкое затемнение
    # по краям, чтобы фон не выглядел мусором и читались элементы.
    ovl_cfg = SUB.get("overlay") or {}
    if ovl_cfg.get("enabled", True):
        vig = ovl_cfg.get("vignette", "PI/4.2")
        vf += f",vignette={vig}"
        # лёгкое затемнение всего кадра + чуть плотнее снизу под субтитры
        dim = ovl_cfg.get("dim", 0.12)
        if dim > 0:
            vf += f",colorlevels=rimax={1 - dim:.3f}:gimax={1 - dim:.3f}:bimax={1 - dim:.3f}"

    # субтитры + закладка канала (ASS) — добавляются после кропа/масштаба
    subs_vf = ""
    if ass_path and ass_path.is_file():
        # фильтр subtitles ломается на ':' в "C:" и на пробелах в пути,
        # поэтому работаем с относительным именем файла при cwd=папка части.
        subs_vf = "subtitles='subs.ass':fontsdir='C\\:/Windows/Fonts'"

    # цепочка видео-фильтров
    chain = [vf]
    if subs_vf:
        chain.append(subs_vf)
    vf_full = ",".join(chain)

    # cwd для FFmpeg: папка с subs.ass (относительное имя файла),
    # иначе папка выходного видео. Пути к фону/аудио/выходу — абсолютные.
    run_cwd = str(Path(ass_path).parent) if (subs_vf and ass_path) else str(Path(out_mp4).parent)
    bg_abs = str(bg.resolve())
    aud_abs = str(Path(audio_wav).resolve())
    out_abs = str(Path(out_mp4).resolve())

    cmd = [
        FFMPEG, "-y",
        # фон зацикливаем: скачанные фоны часто короче части (15-60 сек)
        "-stream_loop", "-1",
        "-ss", f"{start:.3f}", "-i", bg_abs,
        "-i", aud_abs,
        "-filter_complex",
        (f"[0:v]{vf_full}[v];"
         f"[0:a]volume=0.0[a0];"
         f"[1:a]volume=1.0[a1];"
         f"[a0][a1]amix=inputs=2:duration=first[a]"),
        "-map", "[v]", "-map", "[a]",
        "-t", f"{aud_dur:.3f}",
        "-c:v", V["encoder"], "-preset", V.get("preset", "veryfast"),
        "-b:v", V["video_bitrate"],
        "-pix_fmt", "yuv420p",
        "-profile:v", "high",
        "-c:a", "aac", "-b:a", V["audio_bitrate"],
        "-movflags", "+faststart",
        out_abs,
    ]
    log.info("[assemble] рендер части (фон=%s, start=%.1fs, speed=%.3f, субтитры=%s)",
             bg.name, start, speed, bool(ass_path and ass_path.is_file()))
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=run_cwd, creationflags=0x08000000)
    if p.returncode != 0:
        log.error("[assemble] ошибка рендера: %s", p.stderr[-1200:])
        return False
    return True


def _segments_for_keep(transcript_segments: list[dict], keep: list[dict]) -> list[dict]:
    """Выбрать сегменты транскрибации, попадающие в keep-интервалы,
    и пересчитать их таймкоды в склеенную шкалу (start/end от 0)."""
    keep_sorted = sorted((k for k in keep if k["end"] - k["start"] > 0.05),
                         key=lambda s: s["start"])
    result = []
    cursor = 0.0  # смещение в склеенной шкале
    for k in keep_sorted:
        k0, k1 = k["start"], k["end"]
        for s in transcript_segments:
            s0, s1 = s["start"], s["end"]
            if s1 <= k0 or s0 >= k1:
                continue
            # пересечение
            a0 = max(s0, k0)
            a1 = min(s1, k1)
            if a1 - a0 <= 0.05:
                continue
            result.append({
                "start": cursor + (a0 - k0),
                "end": cursor + (a1 - k0),
                "text": s["text"],
            })
        cursor += (k1 - k0)
    # убрать дубликаты по тексту (пересечения соседних keep)
    return result


def process_one_instruction(instr_path: Path) -> int:
    data = json.loads(instr_path.read_text(encoding="utf-8"))
    stem = instr_path.stem
    wav = _wav_for_stem(stem)
    if not wav:
        log.warning("[assemble] нет wav для %s", stem)
        return 0
    bgs = _backgrounds()
    if not bgs:
        log.warning("[assemble] нет фонов в raw_backgrounds/ — запусти module1")
        return 0
    # сегменты транскрибации (для субтитров)
    trans_segs = []
    trans_json = TRANS / (stem + ".json")
    if trans_json.is_file():
        try:
            trans_segs = json.loads(trans_json.read_text(encoding="utf-8")).get("segments") or []
        except Exception:
            trans_segs = []
    story_title = data.get("title") or ""
    accent = data.get("accent_color") or ""
    parts = data.get("parts") or []
    done = 0
    failed = 0
    total = len(parts)
    for p in parts:
        idx = p.get("part", 0)
        keep = p.get("segments_to_keep") or []
        # поддиректория части в work/
        part_dir = WORK / f"{stem}_part{idx}"
        audio_wav = part_dir / "voice.wav"
        out_mp4 = part_dir / "final.mp4"
        done_flag = WORK / "done" / f"{stem}_part{idx}.done"
        if out_mp4.is_file() or done_flag.is_file():
            done += 1
            continue
        part_dir.mkdir(parents=True, exist_ok=True)
        if not build_part_audio(wav, keep, p.get("segments_to_cut") or [], audio_wav):
            failed += 1
            continue
        part_label = f"Часть {idx} из {total}" if total > 1 else ""
        part_segs = _segments_for_keep(trans_segs, keep) if trans_segs else []
        words = look.words_from_segments(part_segs)
        src_dur = sum(max(0.0, float(s["end"]) - float(s["start"])) for s in keep)
        out_dur = _probe_duration(audio_wav)
        if src_dur > 0.4 and out_dur > 0.4:
            words = look.scale_words(words, out_dur / src_dur)
        bg = random.choice(bgs)
        if not look.render(
            audio_wav, words, bg, out_mp4, story_title, part_label, part_dir,
            FFMPEG, FFPROBE, log=log,
        ):
            failed += 1
            log.error("[assemble] не собралась часть %s #%s", stem, idx)
            continue
        meta = {"_source": stem, "part": idx, "total": total,
                "title": p.get("title"), "hook": p.get("hook"),
                "summary": p.get("summary"), "cliffhanger": p.get("cliffhanger"),
                "story_title": story_title, "source_note": data.get("source_note"),
                "accent_color": accent, "background": bg.name}
        (part_dir / "part_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        done += 1
    log.info("[assemble] %s: готово %d/%d частей", stem, done, total)
    if failed:
        raise RuntimeError(f"{stem}: не собралось {failed} частей")
    return done


def main() -> int:
    if not Path(FFMPEG).is_file():
        log.error("ffmpeg не найден: %s", FFMPEG)
        return 2
    instrs = sorted(INSTR.glob("*.json"))
    log.info("вход: %d инструкций", len(instrs))
    done = 0
    failed = 0
    for ip in instrs:
        try:
            done += process_one_instruction(ip)
        except Exception as e:
            failed += 1
            log.error("[assemble] ошибка %s: %s", ip.name, e)
    log.info("=== итог: собрано частей %d ===", done)
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
