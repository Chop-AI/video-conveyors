#!/usr/bin/env python3
"""Batch montage: input/<title>/ scenes -> Ready_Videos/<title>/."""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

META_NAMES = ("metadata.txt", "meta.txt", "description.txt", "seo.txt")
THUMB_NAMES = (
    "thumb",
    "thumbnail",
    "preview",
    "cover",
    "poster",
)


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def ensure_dirs(cfg: dict) -> None:
    for key in ("input_dir", "ready_dir", "archive_dir", "bgm_dir"):
        Path(cfg[key]).mkdir(parents=True, exist_ok=True)


def list_bgm(bgm_dir: Path) -> list[Path]:
    if not bgm_dir.is_dir():
        return []
    return sorted(
        p
        for p in bgm_dir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    )


def scene_index_from_stem(stem: str) -> int | None:
    """Accept exact '12' or Flow-style '12_20261017023429'. Not thumbnails."""
    if stem.isdigit():
        return int(stem)
    m = re.match(r"^(\d+)_", stem)
    if m:
        return int(m.group(1))
    return None


def prefer_exact_index(idx: int, paths: list[Path]) -> Path | None:
    """Prefer N.ext over N_timestamp.ext when both exist."""
    if not paths:
        return None
    exact = [p for p in paths if p.stem == str(idx)]
    if exact:
        return sorted(exact, key=lambda p: p.name.lower())[0]
    return sorted(paths, key=lambda p: p.name.lower())[0]


def find_scene_pairs(project_dir: Path) -> list[tuple[int, Path, Path]]:
    """Return (index, visual, audio) for N / N_* visuals + N / N_* audio."""
    buckets: dict[int, dict[str, list[Path]]] = {}
    for p in project_dir.iterdir():
        if not p.is_file():
            continue
        idx = scene_index_from_stem(p.stem)
        if idx is None:
            continue
        ext = p.suffix.lower()
        bucket = buckets.setdefault(idx, {"video": [], "image": [], "audio": []})
        if ext in VIDEO_EXTS:
            bucket["video"].append(p)
        elif ext in IMAGE_EXTS:
            bucket["image"].append(p)
        elif ext in AUDIO_EXTS:
            bucket["audio"].append(p)

    pairs: list[tuple[int, Path, Path]] = []
    for idx, bucket in buckets.items():
        audio = prefer_exact_index(idx, bucket["audio"])
        visual = prefer_exact_index(idx, bucket["video"]) or prefer_exact_index(
            idx, bucket["image"]
        )
        if audio and visual:
            pairs.append((idx, visual, audio))
    pairs.sort(key=lambda x: x[0])
    return pairs


def find_metadata(project_dir: Path) -> Path | None:
    lower_map = {p.name.lower(): p for p in project_dir.iterdir() if p.is_file()}
    for name in META_NAMES:
        if name in lower_map:
            return lower_map[name]
    skip = {
        "prompts_for_flow.txt",
        "producer_package.txt",
        "readme.txt",
        "shorts_metadata.txt",
        "shorts_plan.json",
        "metadata.txt",
    }
    txts = [
        p
        for p in project_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() == ".txt"
        and scene_index_from_stem(p.stem) is None
        and p.name.lower() not in skip
    ]
    return txts[0] if txts else None


def find_thumbnail(project_dir: Path) -> Path | None:
    images = [
        p
        for p in project_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() in IMAGE_EXTS
        and scene_index_from_stem(p.stem) is None
        and not p.stem.lower().startswith("shorts_")
    ]
    if not images:
        return None
    by_lower = {p.stem.lower(): p for p in images}
    for name in THUMB_NAMES:
        if name in by_lower:
            return by_lower[name]
    # Flow export: THUMBNAIL_20261017023429.jpg
    for p in images:
        if p.stem.lower().startswith("thumbnail"):
            return p
    for p in images:
        if re.search(r"thumb|preview|cover|poster", p.stem, re.I):
            return p
    return images[0]


def find_shorts_thumbnail(project_dir: Path) -> Path | None:
    for name in (
        "shorts_thumbnail.jpg",
        "shorts_thumbnail.jpeg",
        "shorts_thumbnail.png",
        "shorts_thumb.jpg",
    ):
        p = project_dir / name
        if p.is_file() and p.stat().st_size > 1000:
            return p
    for p in project_dir.iterdir():
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        if p.stem.lower().startswith("shorts_thumb"):
            return p
    return None


def list_projects(input_dir: Path, only: list[str] | None) -> list[Path]:
    projects = sorted(
        [p for p in input_dir.iterdir() if p.is_dir()],
        key=lambda p: p.name.lower(),
    )
    if not only:
        return projects
    selected: list[Path] = []
    for needle in only:
        n = needle.lower()
        matched = [p for p in projects if p.name.lower() == n or n in p.name.lower()]
        if not matched:
            print(f"WARNING: no project folder matching --only {needle!r}")
        for m in matched:
            if m not in selected:
                selected.append(m)
    return selected


def unique_dest(path: Path) -> Path:
    if not path.exists():
        return path
    stem, ext = path.stem, path.suffix
    parent = path.parent
    n = 1
    while True:
        cand = parent / f"{stem}_{n}{ext}"
        if not cand.exists():
            return cand
        n += 1


def detect_nvenc() -> bool:
    """True if h264_nvenc works with legacy-compatible -preset hq (not p1-p7)."""
    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if "h264_nvenc" not in (r.stdout or ""):
            return False
        # Probe with "hq" — works on old and new NVIDIA stacks.
        # Do NOT use p4 here: older ffmpeg/drivers reject p1–p7 presets.
        probe = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=64x64:d=0.1",
                "-c:v",
                "h264_nvenc",
                "-preset",
                "hq",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        return probe.returncode == 0
    except Exception:
        return False


def encode_params(use_nvenc: bool) -> tuple[str, list[str]]:
    if use_nvenc:
        # legacy-safe NVENC preset (not p4 — breaks older notebook drivers)
        return "h264_nvenc", ["-preset", "hq", "-rc", "vbr", "-cq", "23"]
    return "libx264", ["-preset", "medium", "-crf", "18"]


def write_videofile_resilient(
    clip,
    out_path: Path,
    *,
    fps: int,
    use_nvenc: bool,
    v_bitrate: str,
    a_bitrate: str,
) -> None:
    """Try NVENC (hq), then fall back to libx264 on any encode failure."""
    attempts: list[tuple[str, list[str]]] = []
    if use_nvenc:
        attempts.append(encode_params(True))
    attempts.append(encode_params(False))

    last_err: Exception | None = None
    for codec, ffmpeg_params in attempts:
        try:
            if out_path.exists():
                out_path.unlink()
        except Exception:
            pass
        print(f"  encode try codec={codec} params={ffmpeg_params}")
        try:
            clip.write_videofile(
                str(out_path),
                fps=fps,
                codec=codec,
                audio_codec="aac",
                bitrate=v_bitrate,
                audio_bitrate=a_bitrate,
                ffmpeg_params=ffmpeg_params,
                logger="bar",
            )
            if out_path.is_file() and out_path.stat().st_size > 1000:
                print(f"  encode OK codec={codec}")
                return
            last_err = RuntimeError(f"empty output from {codec}")
        except Exception as e:
            last_err = e
            print(f"  encode FAIL codec={codec}: {e}")
            try:
                if out_path.exists():
                    out_path.unlink()
            except Exception:
                pass
    raise RuntimeError(f"all encoders failed: {last_err}")


def fit_frame(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    h, w = frame.shape[:2]
    scale = max(width / w, height / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    img = Image.fromarray(frame).resize((nw, nh), Image.Resampling.LANCZOS)
    arr = np.asarray(img)
    y0 = max(0, (nh - height) // 2)
    x0 = max(0, (nw - width) // 2)
    crop = arr[y0 : y0 + height, x0 : x0 + width]
    if crop.shape[0] != height or crop.shape[1] != width:
        canvas = np.zeros((height, width, 3), dtype=np.uint8)
        ch, cw = crop.shape[:2]
        canvas[:ch, :cw] = crop
        return canvas
    return crop


# Motion presets: (zoom_start, zoom_end, pan_x start->end, pan_y start->end)
# pan is relative crop anchor in [0,1] (0=left/top, 1=right/bottom)
MOTION_PRESETS: dict[str, tuple[float, float, float, float, float, float]] = {
    "zoom_in": (1.00, 1.18, 0.50, 0.50, 0.50, 0.50),
    "zoom_out": (1.18, 1.00, 0.50, 0.50, 0.50, 0.50),
    "pan_left": (1.12, 1.12, 0.68, 0.32, 0.50, 0.50),
    "pan_right": (1.12, 1.12, 0.32, 0.68, 0.50, 0.50),
    "pan_up": (1.12, 1.12, 0.50, 0.50, 0.66, 0.34),
    "pan_down": (1.12, 1.12, 0.50, 0.50, 0.34, 0.66),
    "zoom_in_left": (1.00, 1.20, 0.62, 0.40, 0.46, 0.54),
    "zoom_in_right": (1.00, 1.20, 0.38, 0.60, 0.54, 0.46),
    "slow_drift": (1.06, 1.14, 0.42, 0.58, 0.45, 0.55),
    "punch_in": (1.00, 1.24, 0.50, 0.50, 0.50, 0.50),
    "punch_snap": (1.02, 1.22, 0.46, 0.54, 0.48, 0.52),
    "diag_in": (1.00, 1.20, 0.36, 0.62, 0.38, 0.60),
    "diag_out": (1.20, 1.02, 0.62, 0.38, 0.60, 0.40),
    "whip_left": (1.08, 1.18, 0.70, 0.30, 0.48, 0.52),
    "whip_right": (1.08, 1.18, 0.30, 0.70, 0.52, 0.48),
}

MOTION_WEIGHTS: dict[str, float] = {
    "punch_in": 2.4,
    "punch_snap": 2.2,
    "diag_in": 1.8,
    "zoom_in": 1.6,
    "zoom_in_left": 1.5,
    "zoom_in_right": 1.5,
    "whip_left": 1.4,
    "whip_right": 1.4,
    "diag_out": 1.2,
    "pan_left": 1.0,
    "pan_right": 1.0,
    "pan_up": 0.9,
    "pan_down": 0.9,
    "zoom_out": 0.8,
    "slow_drift": 0.4,
}


def pick_motion(prev: str | None = None, bias_punch: bool = True) -> str:
    names = list(MOTION_PRESETS.keys())
    if prev and len(names) > 1:
        names = [n for n in names if n != prev]
    if not bias_punch:
        return random.choice(names)
    weights = [MOTION_WEIGHTS.get(n, 1.0) for n in names]
    return random.choices(names, weights=weights, k=1)[0]


def _caption_font(size: int):
    from PIL import ImageFont

    for path in (
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\impact.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(path).is_file():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _clean_spoken(text: str) -> str:
    try:
        tools = Path(__file__).resolve().parent / "tools"
        if str(tools) not in sys.path:
            sys.path.insert(0, str(tools))
        from narrative_punch import clean_spoken

        return clean_spoken(text)
    except Exception:
        return (text or "").strip()


def _punch_short_scene(visual, voice, script, duration, width, height, fps, first):
    tools = Path(__file__).resolve().parent / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    from narrative_punch import apply_shorts_punch

    return apply_shorts_punch(visual, voice, script, duration, width, height, fps, first)


def load_long_scripts(project_dir: Path) -> dict[int, str]:
    """SCRIPT_N text from producer_package.txt (for YouTube SRT / Shorts burn)."""
    for name in ("producer_package.txt", "package.txt"):
        path = project_dir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        scripts: dict[int, str] = {}
        for m in re.finditer(
            r"^SCRIPT_(\d+)\s*:\s*\n?(.*?)(?=^SCRIPT_\d+\s*:|^IMAGE_PROMPT_|"
            r"^###SHORTS###|^###END###|\Z)",
            text,
            flags=re.I | re.M | re.S,
        ):
            body = m.group(2).strip()
            if body:
                scripts[int(m.group(1))] = _clean_spoken(body)
        if scripts:
            return scripts
    # Fallback: prompts_for_flow.txt "[N] text"
    flow = project_dir / "prompts_for_flow.txt"
    if flow.is_file():
        scripts = {}
        for m in re.finditer(
            r"^\[(\d+)\]\s+(.+)$",
            flow.read_text(encoding="utf-8"),
            flags=re.M,
        ):
            scripts[int(m.group(1))] = _clean_spoken(m.group(2).strip())
        if scripts:
            return scripts
    return {}


def load_shorts_scripts(project_dir: Path) -> dict[int, str]:
    """SHORTS_N SCRIPT text from producer_package.txt."""
    for name in ("producer_package.txt", "package.txt"):
        path = project_dir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        scripts: dict[int, str] = {}
        for m in re.finditer(
            r"^SHORTS_(\d+)\s*:\s*\n?(.*?)(?=^SHORTS_\d+\s*:|^###END###|\Z)",
            text,
            flags=re.I | re.M | re.S,
        ):
            block = m.group(2)
            sm = re.search(
                r"^SCRIPT\s*:\s*(.+)$",
                block,
                flags=re.I | re.M | re.S,
            )
            if not sm:
                continue
            # SCRIPT may be multi-line until next key; take until blank or end
            body = sm.group(1).strip()
            body = re.split(r"\n(?:IMAGE\s*:)", body, maxsplit=1)[0].strip()
            if body:
                scripts[int(m.group(1))] = _clean_spoken(body)
        if scripts:
            return scripts
    return {}


def chunk_caption_phrases(text: str, max_words: int = 6) -> list[str]:
    """Split narration into short on-screen phrases."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return []
    # Prefer sentence / clause breaks
    parts = re.split(r"(?<=[.!?])\s+|(?<=,)\s+", t)
    phrases: list[str] = []
    for part in parts:
        part = part.strip(" ,")
        if not part:
            continue
        words = part.split()
        if len(words) <= max_words:
            phrases.append(" ".join(words))
            continue
        for i in range(0, len(words), max_words):
            chunk = " ".join(words[i : i + max_words]).strip()
            if chunk:
                phrases.append(chunk)
    return phrases or [t]


def render_caption_rgba(
    text: str,
    width: int,
    height: int,
    fontsize: int,
) -> np.ndarray:
    """Full-frame RGBA with outlined caption near bottom (YouTube style)."""
    from PIL import ImageDraw

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _caption_font(fontsize)
    max_w = int(width * 0.92)

    # Wrap to at most ~3 lines
    words = text.split()
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        test = " ".join(cur + [w])
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] <= max_w or not cur:
            cur.append(w)
        else:
            lines.append(" ".join(cur))
            cur = [w]
    if cur:
        lines.append(" ".join(cur))
    lines = lines[:3]

    line_gap = int(fontsize * 1.15)
    block_h = line_gap * len(lines)
    # Sit above bottom safe area (long ~12%, shorts a bit higher)
    y0 = int(height * 0.78) - block_h // 2
    y0 = max(int(height * 0.55), min(y0, height - block_h - int(height * 0.06)))
    stroke = max(3, fontsize // 14)

    for i, line in enumerate(lines):
        x = width // 2
        y = y0 + i * line_gap
        for ox in range(-stroke, stroke + 1):
            for oy in range(-stroke, stroke + 1):
                if ox == 0 and oy == 0:
                    continue
                draw.text(
                    (x + ox, y + oy),
                    line,
                    font=font,
                    fill=(0, 0, 0, 255),
                    anchor="mm",
                )
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 255), anchor="mm")
    return np.array(img)


def make_caption_overlay(
    text: str,
    duration: float,
    width: int,
    height: int,
    fontsize: int,
):
    from moviepy import ImageClip

    rgba = render_caption_rgba(text, width, height, fontsize)
    rgb = rgba[:, :, :3]
    alpha = rgba[:, :, 3].astype(np.float64) / 255.0
    clip = ImageClip(rgb, duration=duration)
    mask = ImageClip(alpha, is_mask=True, duration=duration)
    return clip.with_mask(mask)


def burn_captions(
    visual,
    script: str,
    duration: float,
    width: int,
    height: int,
    fontsize: int,
    max_words: int = 6,
):
    """Composite timed caption phrases onto a scene visual (Shorts only)."""
    from moviepy import CompositeVideoClip

    phrases = chunk_caption_phrases(script, max_words=max_words)
    if not phrases or duration <= 0.05:
        return visual

    weights = [max(1, len(p.split())) for p in phrases]
    total_w = float(sum(weights))
    layers = [visual]
    t0 = 0.0
    for phrase, w in zip(phrases, weights):
        dur = max(0.12, duration * (w / total_w))
        if t0 + dur > duration:
            dur = max(0.08, duration - t0)
        if dur < 0.08:
            break
        cap = make_caption_overlay(phrase, dur, width, height, fontsize)
        layers.append(cap.with_start(t0))
        t0 += dur
        if t0 >= duration - 0.01:
            break

    out = CompositeVideoClip(layers, size=(width, height)).with_duration(duration)
    if getattr(visual, "audio", None) is not None:
        out = out.with_audio(visual.audio)
    return out


def srt_timestamp(seconds: float) -> str:
    ms = max(0, int(round(float(seconds) * 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt_cues(
    scenes: list[tuple[float, str]],
    max_words: int = 6,
) -> list[tuple[float, float, str]]:
    """(duration, script) scenes → timed SRT cues for YouTube upload."""
    cues: list[tuple[float, float, str]] = []
    t = 0.0
    for dur, script in scenes:
        dur = float(dur)
        phrases = chunk_caption_phrases(script, max_words=max_words)
        if not phrases or dur <= 0:
            t += max(0.0, dur)
            continue
        weights = [max(1, len(p.split())) for p in phrases]
        total_w = float(sum(weights))
        local = 0.0
        for phrase, w in zip(phrases, weights):
            pd = dur * (w / total_w)
            start = t + local
            end = t + local + pd
            if end > start + 0.04:
                cues.append((start, end, phrase))
            local += pd
        t += dur
    return cues


def write_srt_file(path: Path, cues: list[tuple[float, float, str]]) -> None:
    blocks: list[str] = []
    for i, (start, end, text) in enumerate(cues, start=1):
        blocks.append(str(i))
        blocks.append(f"{srt_timestamp(start)} --> {srt_timestamp(end)}")
        blocks.append(text.strip())
        blocks.append("")
    path.write_text("\n".join(blocks), encoding="utf-8")


def motion_clip(
    frame: np.ndarray,
    duration: float,
    width: int,
    height: int,
    fps: int,
    motion: str,
    zoom_boost: float = 1.12,
):
    """Animated crop/zoom on a still frame for `duration` seconds."""
    from moviepy import VideoClip

    z0, z1, x0, x1, y0, y1 = MOTION_PRESETS.get(motion, MOTION_PRESETS["zoom_in"])
    # Scale preset zooms around config ken_burns_zoom
    scale = max(float(zoom_boost), 1.05) / 1.12
    z0 = 1.0 + (z0 - 1.0) * scale
    z1 = 1.0 + (z1 - 1.0) * scale

    base = fit_frame(frame, width, height)
    over = max(z0, z1, 1.01) + 0.02
    src_w = int(round(width * over)) + 2
    src_h = int(round(height * over)) + 2
    src = np.asarray(
        Image.fromarray(base).resize((src_w, src_h), Image.Resampling.LANCZOS)
    )

    def lerp(a: float, b: float, t: float) -> float:
        return a + (b - a) * t

    def ease(t: float) -> float:
        # Most of the move lands in the first third, then a short settle.
        t = min(max(t, 0.0), 1.0)
        if t < 0.32:
            u = t / 0.32
            return 0.84 * (u * u * (3.0 - 2.0 * u))
        u = (t - 0.32) / 0.68
        return 0.84 + 0.16 * (u * u * (3.0 - 2.0 * u))

    def make_frame(t: float):
        p = 0.0 if duration <= 0 else ease(t / duration)
        z = lerp(z0, z1, p)
        ax = lerp(x0, x1, p)
        ay = lerp(y0, y1, p)
        cw = max(1, min(src_w, int(round(src_w / z))))
        ch = max(1, min(src_h, int(round(src_h / z))))
        max_x = max(0, src_w - cw)
        max_y = max(0, src_h - ch)
        x = int(round(max_x * min(max(ax, 0.0), 1.0)))
        y = int(round(max_y * min(max(ay, 0.0), 1.0)))
        if t < 0.20 and max_x > 10:
            kick = int(round(12 * (1.0 - t / 0.20) * math.sin(t * 90.0)))
            x = min(max(0, x + kick), max_x)
        crop = src[y : y + ch, x : x + cw]
        return np.asarray(
            Image.fromarray(crop).resize((width, height), Image.Resampling.LANCZOS)
        )

    return VideoClip(make_frame, duration=duration).with_fps(fps)


def build_visual(
    visual_path: Path,
    duration: float,
    width: int,
    height: int,
    fps: int,
    zoom_end: float,
    motion: str | None = None,
):
    from moviepy import VideoFileClip, concatenate_videoclips

    motion = motion or pick_motion()
    ext = visual_path.suffix.lower()
    if ext in IMAGE_EXTS:
        frame = np.asarray(Image.open(visual_path).convert("RGB"))
        return motion_clip(frame, duration, width, height, fps, motion, zoom_end), motion

    clip = VideoFileClip(str(visual_path))
    try:

        def transform(get_frame, t):
            return fit_frame(get_frame(t), width, height)

        sized = clip.transform(transform).with_fps(fps)

        if sized.duration >= duration - 0.05:
            return sized.subclipped(0, duration), "video_trim"

        last_t = max(0.0, sized.duration - (1.0 / max(fps, 1)))
        last_frame = sized.get_frame(last_t)
        remain = duration - sized.duration
        kb = motion_clip(last_frame, remain, width, height, fps, motion, zoom_end)
        return concatenate_videoclips([sized, kb], method="compose"), motion
    except Exception:
        clip.close()
        raise


def build_bgm_audio(
    bgm_files: list[Path],
    duration: float,
    volume: float,
    speed_min: float = 1.15,
    speed_max: float = 1.32,
):
    """Bed music: near-inaudible + sped/pitched to reduce Content ID hits."""
    from moviepy import AudioFileClip, concatenate_audioclips

    if not bgm_files or duration <= 0 or volume <= 0:
        return None

    pool = list(bgm_files)
    random.shuffle(pool)
    parts = []
    total = 0.0
    idx = 0
    opened = []
    smin = max(1.05, float(speed_min))
    smax = max(smin, float(speed_max))

    try:
        while total < duration:
            path = pool[idx % len(pool)]
            idx += 1
            if idx % len(pool) == 0:
                random.shuffle(pool)
            raw = AudioFileClip(str(path))
            opened.append(raw)
            need = duration - total
            speed = random.uniform(smin, smax)

            # Random in-point so fingerprint start ≠ original track head
            src = raw
            if raw.duration > 4.0:
                # Need enough source so that after speedup we still cover `need`
                want_src = min(raw.duration, need * speed + 2.0)
                max_start = max(0.0, raw.duration - want_src)
                start = random.uniform(0.0, max_start) if max_start > 0.4 else 0.0
                src = raw.subclipped(start, start + want_src)

            warped = src.with_speed_scaled(speed)
            opened.append(warped)
            if warped.duration <= need + 0.05:
                parts.append(warped)
                total += warped.duration
            else:
                parts.append(warped.subclipped(0, need))
                total += need
                break

        if not parts:
            return None
        mixed = concatenate_audioclips(parts)
        if mixed.duration > duration:
            mixed = mixed.subclipped(0, duration)
        return mixed.with_volume_scaled(volume)
    except Exception:
        for c in opened:
            try:
                c.close()
            except Exception:
                pass
        raise


def bgm_speed_range(cfg: dict) -> tuple[float, float]:
    return (
        float(cfg.get("bgm_speed_min", 1.15)),
        float(cfg.get("bgm_speed_max", 1.32)),
    )


def archive_project(project_dir: Path, archive_dir: Path, retries: int = 8) -> Path:
    import time

    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / project_dir.name
    if dest.exists():
        dest = unique_dest(dest)
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            shutil.move(str(project_dir), str(dest))
            return dest
        except PermissionError as e:
            last_err = e
            time.sleep(0.6 * attempt)
        except OSError as e:
            # WinError 32: file in use
            last_err = e
            time.sleep(0.6 * attempt)
    raise RuntimeError(f"archive failed for {project_dir}: {last_err}")


def copy_sidecars(
    ready_project: Path,
    thumb: Path | None,
    meta: Path | None,
    shorts_meta: Path | None = None,
    shorts_thumb: Path | None = None,
) -> None:
    ready_project.mkdir(parents=True, exist_ok=True)
    if thumb and thumb.is_file():
        shutil.copy2(str(thumb), str(ready_project / f"thumbnail{thumb.suffix.lower()}"))
    if shorts_thumb and shorts_thumb.is_file():
        shutil.copy2(
            str(shorts_thumb),
            str(ready_project / f"shorts_thumbnail{shorts_thumb.suffix.lower()}"),
        )
    if meta and meta.is_file():
        shutil.copy2(str(meta), str(ready_project / "metadata.txt"))
    if shorts_meta and shorts_meta.is_file():
        shutil.copy2(str(shorts_meta), str(ready_project / "shorts_metadata.txt"))


def resolve_visual(project_dir: Path, image_id: int) -> Path | None:
    """Find visual for scene id: exact N.ext or Flow-style N_timestamp.ext."""
    videos: list[Path] = []
    images: list[Path] = []
    for p in project_dir.iterdir():
        if not p.is_file():
            continue
        if scene_index_from_stem(p.stem) != image_id:
            continue
        ext = p.suffix.lower()
        if ext in VIDEO_EXTS:
            videos.append(p)
        elif ext in IMAGE_EXTS:
            images.append(p)
    return prefer_exact_index(image_id, videos) or prefer_exact_index(
        image_id, images
    )


def load_shorts_plan(project_dir: Path) -> dict | None:
    path = project_dir / "shorts_plan.json"
    if not path.is_file():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_shorts_video(
    project_dir: Path,
    ready_project: Path,
    cfg: dict,
    bgm_files: list[Path],
    use_nvenc: bool,
) -> Path | None:
    """Build vertical Shorts from shorts_plan.json into ready_project/short.mp4."""
    from moviepy import (
        AudioFileClip,
        CompositeAudioClip,
        concatenate_audioclips,
        concatenate_videoclips,
    )

    plan = load_shorts_plan(project_dir)
    if not plan:
        print("  Shorts: no shorts_plan.json — skip")
        return None

    scenes = plan.get("scenes") or []
    if not scenes:
        print("  Shorts: empty plan — skip")
        return None

    width = int(cfg.get("shorts_width", 1080))
    height = int(cfg.get("shorts_height", 1920))
    fps = int(cfg.get("fps", 30))
    zoom = float(cfg.get("ken_burns_zoom", 1.12))
    bias_punch = bool(cfg.get("motion_bias_punch", True))
    bgm_vol = float(cfg.get("shorts_bgm_volume", cfg.get("bgm_volume", 0.06)))
    v_bitrate = cfg.get("video_bitrate", "8M")
    a_bitrate = cfg.get("audio_bitrate", "192k")
    burn_on = bool(cfg.get("captions_shorts_burn", True))
    cap_size = int(cfg.get("caption_fontsize_shorts", 72))
    cap_words = int(cfg.get("caption_max_words", 5))
    shorts_scripts = load_shorts_scripts(project_dir) if burn_on else {}
    out_path = ready_project / "short.mp4"

    pairs: list[tuple[int, Path, Path]] = []
    for sc in sorted(scenes, key=lambda x: int(x["id"])):
        sid = int(sc["id"])
        image_id = int(sc["image"])
        audio_name = sc.get("audio") or f"shorts_{sid}.mp3"
        audio_path = project_dir / audio_name
        visual = resolve_visual(project_dir, image_id)
        if not visual:
            raise FileNotFoundError(
                f"Shorts scene {sid}: missing visual for IMAGE {image_id}"
            )
        if not audio_path.is_file():
            raise FileNotFoundError(f"Shorts scene {sid}: missing {audio_path.name}")
        pairs.append((sid, visual, audio_path))

    print(f"  Shorts: {len(pairs)} scene(s) -> {out_path.name} ({width}x{height})")
    if burn_on:
        print(f"  Shorts burned captions: on (<= {cap_words} words, font={cap_size})")
    for sid, visual, audio in pairs:
        print(f"    shorts {sid}: {visual.name} + {audio.name}")

    if bool(cfg.get("shorts_revideo", False)):
        try:
            tools = Path(__file__).resolve().parent / "tools"
            if str(tools) not in sys.path:
                sys.path.insert(0, str(tools))
            from shorts_revideo_bridge import render_shorts_revideo

            rv = render_shorts_revideo(
                project_dir, ready_project, cfg, pairs, shorts_scripts
            )
            if rv is not None:
                return rv
        except Exception as e:
            print(f"  Revideo soft failed ({e}) — MoviePy fallback")

    voice_clips = []
    video_clips = []
    bgm = None
    final = None
    voice_concat = None
    video_concat = None
    prev_motion: str | None = None

    try:
        for sid, visual, audio in pairs:
            voice = AudioFileClip(str(audio))
            dur = float(voice.duration)
            first_scene = sid == pairs[0][0]
            motion = (
                "punch_in"
                if first_scene
                else pick_motion(prev_motion, bias_punch=bias_punch)
            )
            vis, used_motion = build_visual(
                visual, dur, width, height, fps, zoom, motion=motion
            )
            prev_motion = used_motion
            script = shorts_scripts.get(sid, "")
            if burn_on and script:
                vis = burn_captions(
                    vis, script, dur, width, height, cap_size, cap_words
                )
            voice_mix = voice
            try:
                vis, voice_mix = _punch_short_scene(
                    vis, voice, script, dur, width, height, fps, first_scene
                )
            except Exception as punch_error:
                print(f"    [{sid}] punch skipped: {punch_error}")
                voice_mix = voice
            print(f"    [{sid}] dur={dur:.2f}s motion={used_motion}")
            vis = vis.with_audio(voice_mix).with_duration(dur)
            voice_clips.append(voice)
            video_clips.append(vis)

        video_concat = concatenate_videoclips(video_clips, method="compose")
        voice_concat = concatenate_audioclips(voice_clips)
        total_dur = float(voice_concat.duration)
        if total_dur > 59.5:
            print(
                f"  WARNING: Shorts length {total_dur:.1f}s > 59s "
                "(YouTube Shorts limit)"
            )

        smin, smax = bgm_speed_range(cfg)
        bgm = build_bgm_audio(bgm_files, total_dur, bgm_vol, smin, smax)
        if bgm is not None:
            print(f"  Shorts BGM vol={bgm_vol:.3f} speed={smin:.2f}-{smax:.2f}x")
            final_audio = CompositeAudioClip([voice_concat, bgm])
        else:
            final_audio = voice_concat

        final = video_concat.with_audio(final_audio).with_duration(total_dur)

        ready_project.mkdir(parents=True, exist_ok=True)
        if out_path.exists():
            out_path = unique_dest(out_path)

        write_videofile_resilient(
            final,
            out_path,
            fps=fps,
            use_nvenc=use_nvenc,
            v_bitrate=v_bitrate,
            a_bitrate=a_bitrate,
        )
        print(f"  Shorts OK -> {out_path} ({total_dur:.1f}s)")
        return out_path
    finally:
        for obj in [final, video_concat, voice_concat, bgm, *video_clips, *voice_clips]:
            if obj is None:
                continue
            try:
                obj.close()
            except Exception:
                pass


def process_project(
    project_dir: Path,
    cfg: dict,
    bgm_files: list[Path],
    use_nvenc: bool,
    dry_run: bool,
) -> bool:
    from moviepy import (
        AudioFileClip,
        CompositeAudioClip,
        concatenate_audioclips,
        concatenate_videoclips,
    )

    title = project_dir.name
    pairs = find_scene_pairs(project_dir)
    thumb = find_thumbnail(project_dir)
    shorts_thumb = find_shorts_thumbnail(project_dir)
    meta = find_metadata(project_dir)
    shorts_meta = project_dir / "shorts_metadata.txt"
    if not shorts_meta.is_file():
        shorts_meta = None

    if not pairs:
        print(f"[{title}] SKIP: no scene pairs (need N.mp4|N.jpg + N.mp3)")
        return False

    ready_root = Path(cfg["ready_dir"])
    archive_dir = Path(cfg["archive_dir"])
    try:
        import validate_package as vp

        channel = vp.read_channel(project_dir) or "_unknown"
    except Exception:
        channel = "_unknown"
    ready_project = ready_root / channel / title
    out_path = ready_project / "final.mp4"
    print(f"[{title}] Ready path: Ready_Videos\\{channel}\\{title}")
    has_shorts_plan = (project_dir / "shorts_plan.json").is_file()


    width = int(cfg.get("width", 1920))
    height = int(cfg.get("height", 1080))
    fps = int(cfg.get("fps", 30))
    zoom = float(cfg.get("ken_burns_zoom", 1.12))
    bias_punch = bool(cfg.get("motion_bias_punch", True))
    bgm_vol = float(cfg.get("bgm_volume", 0.08))
    v_bitrate = cfg.get("video_bitrate", "8M")
    a_bitrate = cfg.get("audio_bitrate", "192k")
    srt_on = bool(cfg.get("captions_srt", True))
    cap_words = int(cfg.get("caption_max_words", 6))
    long_scripts = load_long_scripts(project_dir) if srt_on else {}

    print(
        f"[{title}] scenes={len(pairs)} "
        f"thumb={'yes' if thumb else 'no'} "
        f"shorts_thumb={'yes' if shorts_thumb else 'no'} "
        f"meta={'yes' if meta else 'no'} "
        f"shorts={'yes' if has_shorts_plan else 'no'} "
        f"srt={'yes' if srt_on else 'no'}"
    )
    if srt_on:
        print(f"[{title}] SRT scripts loaded: {len(long_scripts)}")
    for idx, visual, audio in pairs:
        print(f"  scene {idx}: {visual.name} + {audio.name}")

    if dry_run:
        return True

    voice_clips = []
    video_clips = []
    bgm = None
    final = None
    voice_concat = None
    video_concat = None
    prev_motion: str | None = None
    srt_scenes: list[tuple[float, str]] = []

    try:
        for idx, visual, audio in pairs:
            voice = AudioFileClip(str(audio))
            dur = float(voice.duration)
            motion = pick_motion(prev_motion, bias_punch=bias_punch)
            prev_motion = motion
            print(f"  [{idx}] build visual dur={dur:.2f}s motion={motion}")
            vis, used_motion = build_visual(
                visual, dur, width, height, fps, zoom, motion=motion
            )
            prev_motion = used_motion
            if srt_on:
                script = long_scripts.get(idx, "")
                if not script:
                    print(f"  [{idx}] WARNING: no SCRIPT_{idx} for SRT")
                srt_scenes.append((dur, script))
            vis = vis.with_audio(voice).with_duration(dur)
            voice_clips.append(voice)
            video_clips.append(vis)

        video_concat = concatenate_videoclips(video_clips, method="compose")
        voice_concat = concatenate_audioclips(voice_clips)
        total_dur = float(voice_concat.duration)
        print(f"[{title}] total={total_dur:.2f}s -> {out_path}")

        smin, smax = bgm_speed_range(cfg)
        bgm = build_bgm_audio(bgm_files, total_dur, bgm_vol, smin, smax)
        if bgm is not None:
            print(f"[{title}] BGM vol={bgm_vol:.3f} speed={smin:.2f}-{smax:.2f}x")
            final_audio = CompositeAudioClip([voice_concat, bgm])
        else:
            print(f"[{title}] WARNING: no BGM - voice only")
            final_audio = voice_concat

        final = video_concat.with_audio(final_audio).with_duration(total_dur)

        print(f"[{title}] encode (nvenc={use_nvenc}, auto-fallback libx264)")

        ready_project.mkdir(parents=True, exist_ok=True)
        if out_path.exists():
            out_path = unique_dest(out_path)

        write_videofile_resilient(
            final,
            out_path,
            fps=fps,
            use_nvenc=use_nvenc,
            v_bitrate=v_bitrate,
            a_bitrate=a_bitrate,
        )

        copy_sidecars(ready_project, thumb, meta, shorts_meta, shorts_thumb)

        if srt_on and srt_scenes:
            cues = build_srt_cues(srt_scenes, max_words=cap_words)
            srt_path = ready_project / "captions.srt"
            write_srt_file(srt_path, cues)
            print(f"[{title}] SRT -> {srt_path.name} ({len(cues)} cues) — upload in YouTube Studio")

        # Close long-form handles before Shorts encode / archive.
        for obj in [final, video_concat, voice_concat, bgm, *video_clips, *voice_clips]:
            if obj is None:
                continue
            try:
                obj.close()
            except Exception:
                pass
        final = video_concat = voice_concat = bgm = None
        voice_clips.clear()
        video_clips.clear()

        if has_shorts_plan:
            try:
                build_shorts_video(
                    project_dir, ready_project, cfg, bgm_files, use_nvenc
                )
            except Exception as se:
                print(f"[{title}] SHORTS ERROR: {se}", file=sys.stderr)
                return False

        archived = archive_project(project_dir, archive_dir)
        print(f"[{title}] OK -> Ready_Videos\\{title}\\ + {archived}")
        return True
    except Exception as e:
        print(f"[{title}] ERROR: {e}", file=sys.stderr)
        return False
    finally:
        for obj in [final, video_concat, voice_concat, bgm, *video_clips, *voice_clips]:
            if obj is None:
                continue
            try:
                obj.close()
            except Exception:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Batch editor: input/<title>/ scenes -> Ready_Videos/<title>/"
    )
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parent / "config.json"),
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--only",
        nargs="+",
        help="Process only these project folder names (exact or substring)",
    )
    parser.add_argument(
        "--init-dirs",
        action="store_true",
        help="Create input/ready/archive/bgm and exit",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    ensure_dirs(cfg)
    if args.init_dirs:
        print("Dirs ready:")
        for k in ("input_dir", "ready_dir", "archive_dir", "bgm_dir"):
            print(f"  {k}: {cfg[k]}")
        return 0

    input_dir = Path(cfg["input_dir"])
    projects = list_projects(input_dir, args.only)
    if not projects:
        print(
            f"No project folders in {input_dir}\n"
            "Expected: input/<Video Title>/1.mp3 + 1.mp4|1.jpg ..."
        )
        return 0

    bgm_files = list_bgm(Path(cfg["bgm_dir"]))
    print(
        f"Projects: {len(projects)} | BGM tracks: {len(bgm_files)} | "
        f"dry_run={args.dry_run}"
    )
    use_nvenc = False if args.dry_run else detect_nvenc()
    print(f"Encoder: {'h264_nvenc' if use_nvenc else 'libx264'}")

    ok = 0
    for project in projects:
        if process_project(project, cfg, bgm_files, use_nvenc, args.dry_run):
            ok += 1

    print(f"\nDone: {ok}/{len(projects)}")
    return 0 if ok == len(projects) else 1


if __name__ == "__main__":
    raise SystemExit(main())
