"""Шаблон кадра Konveir 6: стеклянные карточки и белые субтитры.

Верхняя карточка — иконка, название, «Часть N из M».
Нижняя держит целый абзац. Слова появляются по мере речи и остаются
белыми, тем же цветом, что и тема обсуждения.
"""
from __future__ import annotations

import json
import logging
import random
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
FONT_BOLD = Path(r"C:\Windows\Fonts\segoeuib.ttf")
FONT_REG = Path(r"C:\Windows\Fonts\segoeui.ttf")
FONTS_DIR = "C:/Windows/Fonts"

SUB_SIZE = 38
TITLE_SIZE = 34
PART_SIZE = 30

# Нижний край карточки не прыгает. Высота зависит от числа строк абзаца.
CARD_X = 36
CARD_W = 1008
CARD_BOTTOM = 1468
CARD_RADIUS = 42
LINE_H = 50
CARD_PAD = 28
MAX_LINES = 9
BADGE_POS = (40, 78)
BADGE_RADIUS = 32

FILL = (12, 18, 32, 156)
BORDER = (255, 255, 255, 78)
PART_COLOR = (215, 228, 255, 255)

# Жёлтый → зелёный → голубой, как на референсе.
STOPS = (
    (0.00, (242, 208, 86)),
    (0.42, (176, 216, 92)),
    (0.72, (110, 214, 168)),
    (1.00, (96, 224, 220)),
)


def _log():
    return logging.getLogger("konveir6.look")


def ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def ass_bgr(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    return f"&H00{b:02X}{g:02X}{r:02X}&"


def esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def color_at(t: float) -> tuple[int, int, int]:
    t = min(1.0, max(0.0, t))
    for (t0, c0), (t1, c1) in zip(STOPS, STOPS[1:]):
        if t <= t1 or t1 == STOPS[-1][0]:
            u = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
            u = min(1.0, max(0.0, u))
            return tuple(int(a + (b - a) * u) for a, b in zip(c0, c1))
    return STOPS[-1][1]


def _width(font: ImageFont.FreeTypeFont, words: list[dict]) -> float:
    if not words:
        return 0.0
    return font.getlength(" ".join(w["text"] for w in words))


def _ends(text: str, chars: str) -> bool:
    return bool(text) and text[-1] in chars


def _stem(text: str) -> str:
    return text.strip(".,!?;:\"«»()[]")


# Короткие слова не оставляем в конце строки: «человек, с» → «с» уходит на следующую.
_DANGLING = {"в", "к", "с", "о", "у", "на", "по", "из"}


def _short_lead(word: dict | None) -> bool:
    """«Ну,» после точки остаётся на той же строке, затем строка закрывается."""
    return bool(word) and len(_stem(word["text"])) <= 3 and _ends(word["text"], ",")


def _close_line(lines, cur, rest):
    lines.append(cur)
    if len(lines) >= 3:
        return lines, rest
    return None


def card_box(n_lines: int) -> tuple[int, int, int, int]:
    n = max(2, min(MAX_LINES, n_lines))
    height = CARD_PAD * 2 + n * LINE_H
    return (CARD_X, CARD_BOTTOM - height, CARD_W, height)


def _wrap_lines(words: list[dict], font: ImageFont.FreeTypeFont, max_w: float) -> list[list[dict]]:
    lines: list[list[dict]] = []
    cur: list[dict] = []
    i = 0
    while i < len(words):
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else None
        if (
            cur
            and nxt is not None
            and _stem(w["text"]).lower() in _DANGLING
            and _width(font, cur + [w, nxt]) > max_w
        ):
            lines.append(cur)
            cur = []
            continue
        if cur and _width(font, cur + [w]) > max_w:
            lines.append(cur)
            cur = []
            continue
        cur.append(w)
        i += 1
    if cur:
        lines.append(cur)
    return lines


def _sentences(words: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        cur.append(w)
        if _ends(w["text"], ".!?…"):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def paginate(words: list[dict], font: ImageFont.FreeTypeFont) -> list[list[list[dict]]]:
    """Страница — один абзац: целые предложения, пока есть пауза или место.
    Новая страница начинается только после точки, вопроса или восклицания.
    """
    max_w = float(CARD_W - 120)
    sentences = _sentences(words)
    blocks: list[list[dict]] = []
    buf: list[dict] = []
    for sent in sentences:
        if not buf:
            buf = list(sent)
            continue
        gap = float(sent[0]["start"]) - float(buf[-1]["end"])
        merged = buf + sent
        n_lines = len(_wrap_lines(merged, font, max_w))
        fits = n_lines <= MAX_LINES
        # Пауза не сбрасывает карточку, пока в ней есть место.
        # Новый блок — только когда следующая фраза уже не влезает
        # или карточка почти полная и говорящий замолчал.
        full = len(_wrap_lines(buf, font, max_w)) >= 8
        if not fits:
            blocks.append(buf)
            buf = list(sent)
        elif gap >= 2.4 and full:
            blocks.append(buf)
            buf = list(sent)
        else:
            buf = merged
    if buf:
        blocks.append(buf)
    pages: list[list[list[dict]]] = []
    for block in blocks:
        lines = _wrap_lines(block, font, max_w)
        if len(lines) <= MAX_LINES:
            pages.append(lines)
            continue
        for offset in range(0, len(lines), MAX_LINES):
            pages.append(lines[offset:offset + MAX_LINES])
    return pages


def _slot_ys(n_lines: int, card: tuple[int, int, int, int]) -> list[float]:
    """Строки стоят на местах: новая появляется ниже, уже сказанные не прыгают."""
    _, y, _, h = card
    block = n_lines * LINE_H
    top = y + (h - block) / 2
    return [top + (i + 0.5) * LINE_H for i in range(n_lines)]


def _word_colors(font: ImageFont.FreeTypeFont, line: list[dict]) -> list[str]:
    widths = [font.getlength(w["text"]) for w in line]
    space = font.getlength(" ")
    total = sum(widths) + space * max(0, len(line) - 1)
    acc = 0.0
    colors = []
    for i, width in enumerate(widths):
        t = 0.5 if total <= 0 else (acc + width / 2) / total
        colors.append(ass_bgr(color_at(t)))
        acc += width + space
    return colors


def _cs_list(durs: list[float], total_cs: int) -> list[int]:
    if not durs:
        return []
    raw = [max(1, int(round(d * 100))) for d in durs]
    raw[-1] = max(1, raw[-1] + (total_cs - sum(raw)))
    return raw


def _dialogue(start: float, end: float, text: str) -> str:
    if end <= start:
        end = start + 0.05
    return f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Sub,,0,0,0,,{text}\n"


def _line_body(line: list[dict], shown: int, cy: float, fade_ms: int) -> str:
    """Белый текст, как тема на бейдже. Новое слово проявляется и остаётся."""
    cx = CARD_X + CARD_W / 2
    white = "&H00FFFFFF&"
    parts = [f"{{\\an5\\pos({cx:.0f},{cy:.0f})}}"]
    for i, w in enumerate(line):
        piece = w["text"] if i == 0 else " " + w["text"]
        if i < shown:
            parts.append(f"{{\\alpha&H00&\\1c{white}}}{esc(piece)}")
        elif i == shown:
            parts.append(
                f"{{\\1c{white}\\alpha&HFF&\\t(0,{fade_ms},1.35,\\alpha&H00&)}}{esc(piece)}"
            )
        else:
            parts.append(f"{{\\alpha&HFF&}}{esc(piece)}")
    return "".join(parts)


def build_ass(pages: list[list[list[dict]]], font: ImageFont.FreeTypeFont) -> str:
    """Слова появляются, когда их произносят, и остаются до конца абзаца.
    Абзац закончился — страница сменяется целиком.
    """
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "YCbCr Matrix: TV.709\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Sub,Segoe UI,{SUB_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: list[str] = []
    for pi, lines in enumerate(pages):
        flat = [w for line in lines for w in line]
        if not flat:
            continue
        # Абзац остаётся на экране до первой фразы следующего, включая паузу.
        if pi + 1 < len(pages):
            page_end = float(pages[pi + 1][0][0]["start"]) - 0.04
        else:
            page_end = flat[-1]["end"] + 0.35
        page_end = max(page_end, flat[-1]["end"] + 0.08)
        slots = _slot_ys(len(lines), card_box(len(lines)))
        for li, line in enumerate(lines):
            cy = slots[li]
            for i, w in enumerate(line):
                start = max(0.0, float(w["start"]))
                end = float(line[i + 1]["start"]) if i + 1 < len(line) else page_end
                end = min(page_end, max(end, start + 0.05))
                if start >= page_end:
                    continue
                room = max(60, int((end - start) * 1000) - 30)
                fade_ms = min(240, max(110, room))
                events.append(_dialogue(start, end, _line_body(line, i, cy, fade_ms)))
    return header + "".join(events)


def draw_snoo(img: Image.Image, cx: float, cy: float, d: float) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(layer)
    r = d / 2
    dr.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 46), outline=(255, 255, 255, 210), width=3)
    s = d * 0.62
    white = (255, 255, 255, 255)
    ink = (18, 24, 34, 255)
    ax, ay = cx - s * 0.06, cy - s * 0.02
    dr.line([(ax, ay - s * 0.02), (ax - s * 0.24, ay - s * 0.40)], fill=white, width=max(3, int(d * 0.05)))
    br = s * 0.10
    bx, by = ax - s * 0.28, ay - s * 0.46
    dr.ellipse([bx - br, by - br, bx + br, by + br], fill=white)
    dr.ellipse([cx - s * 0.36, cy - s * 0.18, cx + s * 0.36, cy + s * 0.38], fill=white)
    er = max(2, int(s * 0.07))
    for ex in (cx - s * 0.13, cx + s * 0.12):
        ey = cy + s * 0.02
        dr.ellipse([ex - er, ey - er, ex + er, ey + er], fill=ink)
    smile_w = max(2, int(d * 0.035))
    dr.arc([cx - s * 0.16, cy + s * 0.04, cx + s * 0.20, cy + s * 0.30], 15, 165, fill=ink, width=smile_w)
    img.alpha_composite(layer)


def _glass(base: Image.Image, box: tuple[int, int, int, int], radius: int) -> None:
    x0, y0, x1, y1 = box
    shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([x0, y0 + 10, x1, y1 + 14], radius=radius, fill=(0, 0, 0, 120))
    base.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=BORDER)
    inset = 3
    d.rounded_rectangle(
        [x0 + inset, y0 + inset, x1 - inset, y1 - inset],
        radius=max(1, radius - inset),
        fill=FILL,
    )
    base.alpha_composite(layer)


def _wrap_title(text: str, font: ImageFont.FreeTypeFont, max_w: float, max_lines: int = 3) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = (cur + " " + w).strip()
        if not cur or font.getlength(trial) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


def draw_overlay(path: Path, title: str, part_label: str, n_lines: int = 4) -> None:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    max_text_w = 760
    title_size = TITLE_SIZE
    title_font = ImageFont.truetype(str(FONT_BOLD), title_size)
    lines = _wrap_title(title, title_font, max_text_w, 3) or [title or "История"]
    # Длинную тему уменьшаем, пока все слова не влезают в три строки.
    while title_size > 28 and len(" ".join(lines).split()) < len((title or "").split()):
        title_size -= 2
        title_font = ImageFont.truetype(str(FONT_BOLD), title_size)
        lines = _wrap_title(title, title_font, max_text_w, 3)
    part_font = ImageFont.truetype(str(FONT_REG), PART_SIZE)
    icon = 70
    gap = 14
    pad_x, pad_y = 16, 14
    text_w = max(
        max(title_font.getlength(ln) for ln in lines),
        part_font.getlength(part_label or ""),
    )
    line_gap = 2
    text_h = title_size * len(lines) + line_gap * max(0, len(lines) - 1) + 8 + PART_SIZE
    box_h = max(icon, int(text_h)) + pad_y * 2
    box_w = int(min(980, pad_x + icon + gap + text_w + pad_x + 8))
    x, y = BADGE_POS
    _glass(img, (x, y, x + box_w, y + box_h), BADGE_RADIUS)
    icx = x + pad_x + icon / 2
    icy = y + box_h / 2
    draw_snoo(img, icx, icy, icon - 6)
    dr = ImageDraw.Draw(img)
    tx = x + pad_x + icon + gap
    ty = y + (box_h - text_h) / 2 - 2
    for ln in lines:
        dr.text((tx, ty), ln, font=title_font, fill=(255, 255, 255, 255))
        ty += title_size + line_gap
    ty += 6
    if part_label:
        dr.text((tx, ty), part_label, font=part_font, fill=PART_COLOR)
    x0, y0, cw, ch = card_box(n_lines)
    _glass(img, (x0, y0, x0 + cw, y0 + ch), CARD_RADIUS)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)


def repair_words(words: list[dict]) -> list[dict]:
    """Раздать время словам, у которых whisper схлопнул таймкод в ноль."""
    words = [dict(w) for w in words]
    i = 0
    n = len(words)
    while i < n:
        if words[i]["end"] - words[i]["start"] >= 0.08:
            i += 1
            continue
        j = i
        while j < n and words[j]["end"] - words[j]["start"] < 0.08:
            j += 1
        # Пачка слов стоит на одной отметке. Время берём ПОСЛЕ неё,
        # паузу перед фразой не занимаем — иначе текст вылезает в тишину.
        floor = max(words[k]["start"] for k in range(i, j))
        if i:
            floor = max(floor, words[i - 1]["end"])
        nxt = words[j]["start"] if j < n else floor + 0.16 * (j - i)
        if nxt < floor + 0.08:
            nxt = floor + 0.14 * (j - i)
        step = (nxt - floor) / max(1, j - i)
        if j < n and floor + step * (j - i) > words[j]["start"] + 0.02:
            step = max(0.05, (words[j]["start"] - floor) / max(1, j - i))
        step = max(0.05, step)
        t0 = floor
        for k in range(i, j):
            words[k]["start"] = t0
            words[k]["end"] = t0 + step
            t0 += step
        i = j
    return words


def words_from_whisper_json(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    words: list[dict] = []
    cur = None
    for seg in data.get("transcription") or []:
        for tok in seg.get("tokens") or []:
            tx = tok.get("text") or ""
            if not tx or tx.startswith("["):
                continue
            off = tok.get("offsets") or {}
            st = float(off.get("from") or 0) / 1000.0
            en = float(off.get("to") or 0) / 1000.0
            if tx.startswith(" ") or cur is None:
                if cur:
                    words.append(cur)
                cur = {"text": tx.strip(), "start": st, "end": max(st, en)}
            else:
                cur["text"] += tx
                cur["end"] = max(cur["end"], en)
    if cur:
        words.append(cur)
    return repair_words([w for w in words if w["text"]])


def words_from_segments(segments: list[dict]) -> list[dict]:
    words: list[dict] = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        parts = text.split()
        if not parts:
            continue
        t0 = float(seg["start"])
        t1 = float(seg["end"])
        dur = max(0.05, t1 - t0)
        weights = [max(1, len(_stem(p))) for p in parts]
        total = sum(weights) or 1
        cursor = t0
        for part, weight in zip(parts, weights):
            wd = dur * weight / total
            words.append({"text": part, "start": cursor, "end": cursor + wd})
            cursor += wd
    return words


def scale_words(words: list[dict], factor: float) -> list[dict]:
    if abs(factor - 1.0) < 0.004:
        return words
    out = []
    for w in words:
        out.append({**w, "start": w["start"] * factor, "end": w["end"] * factor})
    return out


def _rms_track(path: Path, hop: float = 0.01) -> list[float]:
    """Громкость по кадрам. Нужна, чтобы слово загоралось на звуке, а не раньше."""
    import wave
    try:
        src = wave.open(str(path))
    except (wave.Error, FileNotFoundError):
        return []
    try:
        rate = src.getframerate()
        channels = src.getnchannels()
        width = src.getsampwidth()
        frames = src.readframes(src.getnframes())
    finally:
        src.close()
    if width != 2 or not frames:
        return []
    import array
    samples = array.array("h")
    samples.frombytes(frames)
    if channels > 1:
        samples = samples[::channels]
    step = max(1, int(rate * hop))
    out: list[float] = []
    for i in range(0, len(samples) - step, step):
        chunk = samples[i:i + step]
        acc = 0.0
        for sample in chunk:
            acc += sample * sample
        out.append((acc / len(chunk)) ** 0.5)
    return out


def snap_words_to_voice(words: list[dict], voice: Path) -> list[dict]:
    """Сдвигает появление слова к реальному началу слога.

    Таймкоды whisper часто на 0.2 секунды раньше голоса: текст уже идёт,
    а фразы ещё не слышно. Раньше отметки whisper слово не показываем.
    """
    rms = _rms_track(voice)
    if not rms or not words:
        return words
    hop = 0.01
    ordered = sorted(rms)
    floor = ordered[max(0, len(ordered) // 8)]
    loud = ordered[min(len(ordered) - 1, int(len(ordered) * 0.72))]
    thr = floor + 0.42 * (loud - floor)
    out: list[dict] = []
    prev = 0.0
    for i, word in enumerate(words):
        start = float(word["start"])
        end = max(start + 0.08, float(word["end"]))
        nxt = float(words[i + 1]["start"]) if i + 1 < len(words) else start + 0.5
        at = min(len(rms) - 1, max(0, int(max(prev, start) / hop)))
        if rms[at] >= thr:
            onset = max(prev, start + 0.05)
        else:
            hi = min(start + 0.55, nxt + 0.15)
            j0 = at
            j1 = min(len(rms) - 1, max(j0 + 1, int(hi / hop)))
            onset = None
            for j in range(j0, j1):
                if rms[j] < thr <= rms[j + 1]:
                    onset = (j + 1) * hop
                    break
            if onset is None:
                onset = min(hi, start + 0.12)
            onset = max(prev, onset)
        out.append({**word, "start": onset, "end": max(onset + 0.08, end)})
        prev = onset + 0.04
    return out


def probe_duration(path: Path, ffprobe: str) -> float:
    p = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def _encode(cmd: list[str], cwd: Path) -> tuple[int, str]:
    p = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(cwd), creationflags=0x08000000,
    )
    err = (p.stderr or "")[-1500:]
    return p.returncode, err


def render(
    voice: Path,
    words: list[dict],
    background: Path,
    out_mp4: Path,
    title: str,
    part_label: str,
    work_dir: Path,
    ffmpeg: str,
    ffprobe: str,
    *,
    bg_start: float | None = None,
    log: logging.Logger | None = None,
) -> bool:
    log = log or _log()
    work_dir.mkdir(parents=True, exist_ok=True)
    words = snap_words_to_voice(words, voice)
    font = ImageFont.truetype(str(FONT_BOLD), SUB_SIZE)
    pages = paginate(words, font)
    (work_dir / "pages.txt").write_text(
        "\n\n".join(
            "\n".join(" ".join(w["text"] for w in line) for line in page)
            for page in pages
        ),
        encoding="utf-8",
    )
    overlays: list[Path] = []
    for i, page in enumerate(pages):
        ov = work_dir / f"ov_{i}.png"
        draw_overlay(ov, title, part_label, len(page))
        overlays.append(ov)
    bounds = [0.0]
    for page in pages[1:]:
        bounds.append(float(page[0][0]["start"]))
    ass = work_dir / "subs.ass"
    ass.write_text(build_ass(pages, font), encoding="utf-8")
    dur = probe_duration(voice, ffprobe)
    if dur <= 0.2:
        log.error("[look] пустое аудио: %s", voice)
        return False
    if bg_start is None:
        bg_dur = probe_duration(background, ffprobe)
        bg_start = 0.0
        if bg_dur > dur + 1:
            bg_start = random.uniform(0, max(0.0, bg_dur - dur - 0.5))
    zoom = 0.015
    # Ночное небо без серой пелены: чуть воздуха в тенях, мягкая виньетка, тёплые блики.
    grade = (
        "eq=contrast=1.05:brightness=0.025:saturation=1.14:gamma=1.08,"
        "colorbalance=bs=0.04:gs=0.01:rh=0.05:gh=0.025:bh=-0.03,"
        "vignette=angle=PI/4.6,"
        "fps=30"
    )
    base = (
        "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:1920,"
        + grade
    )
    zoomed = (
        "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:1920,"
        f"scale=w='trunc(iw*(1+{zoom}*t/{dur:.3f})/2)*2':h='trunc(ih*(1+{zoom}*t/{dur:.3f})/2)*2':eval=frame:flags=lanczos,"
        "crop=1080:1920:(in_w-1080)/2:(in_h-1920)/2,"
        + grade
    )
    subs = "subtitles='subs.ass':fontsdir='C\\:/Windows/Fonts'"

    audio_index = 1 + len(overlays)

    def fc(vf: str) -> str:
        # Голос всегда 48 кГц стерео и нормальной громкости, без глухого 16 кГц.
        chain = [f"[0:v]{vf}[v0]"]
        prev = "v0"
        for i in range(len(overlays)):
            a = bounds[i]
            b = bounds[i + 1] if i + 1 < len(bounds) else dur
            nxt = f"v{i + 1}"
            chain.append(
                f"[{prev}][{i + 1}:v]overlay=0:0:format=auto:"
                f"enable='gte(t,{a:.3f})*lt(t,{b:.3f})'[{nxt}]"
            )
            prev = nxt
        chain.append(f"[{prev}]{subs}[v]")
        chain.append(
            f"[{audio_index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"highpass=f=70,loudnorm=I=-14:TP=-1.5:LRA=11[a]"
        )
        return ";".join(chain)

    def cmd(vf: str) -> list[str]:
        args = [
            ffmpeg, "-y",
            "-stream_loop", "-1", "-ss", f"{bg_start:.3f}", "-i", str(background),
        ]
        for ov in overlays:
            args += ["-loop", "1", "-i", str(ov)]
        args += [
            "-i", str(voice),
            "-filter_complex", fc(vf),
            "-map", "[v]", "-map", "[a]",
            "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-b:v", "8M",
            "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        return args

    code, err = _encode(cmd(zoomed), work_dir)
    if code != 0:
        log.warning("[look] зум не собрался, повтор без него: %s", err[-400:])
        code, err = _encode(cmd(base), work_dir)
    if code != 0:
        log.error("[look] ошибка рендера: %s", err[-1200:])
        return False
    return True
