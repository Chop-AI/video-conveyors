#!/usr/bin/env python3
"""Validate project folders / Ready outputs. Shared by prepare / generate / montage."""

from __future__ import annotations

import json
import re
from pathlib import Path

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv"}
MIN_MEDIA = 1000


def scene_index(stem: str) -> int | None:
    if stem.isdigit():
        return int(stem)
    m = re.match(r"^(\d+)_", stem)
    return int(m.group(1)) if m else None


def is_fat(path: Path, min_size: int = MIN_MEDIA) -> bool:
    return path.is_file() and path.stat().st_size >= min_size


def delete_if_broken(path: Path, min_size: int = MIN_MEDIA) -> bool:
    """Delete empty/tiny files. Returns True if deleted."""
    if path.is_file() and path.stat().st_size < min_size:
        try:
            path.unlink()
            return True
        except OSError:
            return False
    return False


def read_channel(proj: Path) -> str:
    for name in ("metadata.txt", "producer_package.txt", "prompts_for_flow.txt"):
        p = proj / name
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"(?im)^CHANNEL\s*:\s*(.+)\s*$", text)
        if m:
            return m.group(1).strip()
        m = re.search(r"(?im)^Channel\s*:\s*(.+)\s*$", text)
        if m:
            return m.group(1).strip()
    meta = proj / "project.json"
    if meta.is_file():
        try:
            return str(json.loads(meta.read_text(encoding="utf-8")).get("channel") or "").strip()
        except Exception:
            pass
    return ""


def scrub_broken_media(proj: Path) -> list[str]:
    removed = []
    if not proj.is_dir():
        return removed
    for p in list(proj.iterdir()):
        if not p.is_file():
            continue
        if p.suffix.lower() in AUDIO_EXTS | IMAGE_EXTS | VIDEO_EXTS:
            if delete_if_broken(p):
                removed.append(p.name)
    return removed


def _scene_sets(proj: Path) -> tuple[set[int], set[int]]:
    audio: set[int] = set()
    visual: set[int] = set()
    for p in proj.iterdir():
        if not p.is_file() or p.name.lower().startswith("shorts_"):
            continue
        idx = scene_index(p.stem)
        if idx is None:
            continue
        if not is_fat(p):
            continue
        ext = p.suffix.lower()
        if ext in AUDIO_EXTS:
            audio.add(idx)
        elif ext in IMAGE_EXTS | VIDEO_EXTS:
            visual.add(idx)
    return audio, visual


def has_thumbnail(proj: Path) -> bool:
    for name in ("thumbnail.jpg", "thumbnail.jpeg", "thumbnail.png", "thumb.jpg"):
        if is_fat(proj / name):
            return True
    for p in proj.iterdir():
        if (
            p.is_file()
            and p.suffix.lower() in IMAGE_EXTS
            and p.stem.lower().startswith("thumbnail")
            and is_fat(p)
        ):
            return True
    return False


def has_shorts_thumbnail(proj: Path) -> bool:
    for name in ("shorts_thumbnail.jpg", "shorts_thumbnail.jpeg", "shorts_thumbnail.png"):
        if is_fat(proj / name):
            return True
    return False


def validate_after_prepare(proj: Path) -> tuple[bool, list[str]]:
    """TTS + meta + prompts ready (images not required yet)."""
    errors: list[str] = []
    if not proj.is_dir():
        return False, ["missing project folder"]
    scrub_broken_media(proj)
    if not read_channel(proj):
        errors.append("missing CHANNEL in metadata/package")
    if not (proj / "metadata.txt").is_file():
        errors.append("missing metadata.txt")
    audio, _ = _scene_sets(proj)
    if not audio:
        errors.append("no scene audio (N.mp3)")
    if not (proj / "producer_package.txt").is_file() and not (proj / "prompts_for_flow.txt").is_file():
        errors.append("missing producer_package.txt / prompts_for_flow.txt")
    return (len(errors) == 0, errors)


def validate_full_package(proj: Path) -> tuple[bool, list[str]]:
    """Ready for montage: audio + visuals + thumb (+ shorts if planned)."""
    errors: list[str] = []
    ok_prep, prep_err = validate_after_prepare(proj)
    if not ok_prep:
        errors.extend(prep_err)
    scrub_broken_media(proj)
    audio, visual = _scene_sets(proj)
    missing = sorted(audio - visual)
    if missing:
        errors.append(f"missing visuals for scenes: {missing}")
    if not has_thumbnail(proj):
        errors.append("missing thumbnail.jpg")
    plan = proj / "shorts_plan.json"
    if plan.is_file():
        try:
            data = json.loads(plan.read_text(encoding="utf-8"))
            scenes = data.get("scenes") or []
            for sc in scenes:
                sid = int(sc["id"])
                ap = proj / f"shorts_{sid}.mp3"
                if not is_fat(ap):
                    errors.append(f"missing shorts_{sid}.mp3")
            if not has_shorts_thumbnail(proj):
                errors.append("missing shorts_thumbnail.jpg")
        except Exception as e:
            errors.append(f"bad shorts_plan.json: {e}")
    return (len(errors) == 0, errors)


def validate_ready_output(ready_proj: Path, *, expect_shorts: bool = False) -> tuple[bool, list[str]]:
    errors: list[str] = []
    if not ready_proj.is_dir():
        return False, ["missing Ready folder"]
    final = ready_proj / "final.mp4"
    if not is_fat(final, 100_000):
        errors.append("missing/too small final.mp4")
        if final.is_file() and final.stat().st_size < 100_000:
            delete_if_broken(final, 100_000)
    if not has_thumbnail(ready_proj):
        errors.append("missing thumbnail in Ready")
    if not (ready_proj / "metadata.txt").is_file():
        errors.append("missing metadata.txt in Ready")
    if expect_shorts or (ready_proj / "shorts_metadata.txt").is_file() or (
        ready_proj / "shorts_plan.json"
    ).is_file():
        short = None
        for name in ("short.mp4", "shorts.mp4", "final_shorts.mp4"):
            if is_fat(ready_proj / name, 10_000):
                short = ready_proj / name
                break
        if short is None:
            errors.append("missing short.mp4")
    return (len(errors) == 0, errors)
