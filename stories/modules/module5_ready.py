"""Module 5 — финализация: work/ → ready_videos/ с полными метаданными.

Готовые части одного ролика лежат в его папке:
  ready_videos/<Название ролика>/part01/final.mp4
  ready_videos/<Название ролика>/part02/final.mp4
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import common

CFG = common.load_config()
common.ensure_dirs(CFG)
log = common.setup_logger("module5_ready")

WORK = Path(CFG["work_dir"])
READY = Path(CFG["ready_dir"])
META_CFG = CFG["metadata"]


def _part_dirs() -> list[Path]:
    if not WORK.is_dir():
        return []
    # Только части конвейера. Превью без part_meta.json сюда не попадают.
    return sorted(
        d for d in WORK.iterdir()
        if d.is_dir() and (d / "final.mp4").is_file() and (d / "part_meta.json").is_file()
    )


def build_metadata(part_dir: Path) -> dict:
    meta_path = part_dir / "part_meta.json"
    base = {}
    if meta_path.is_file():
        base = json.loads(meta_path.read_text(encoding="utf-8"))
    part = base.get("part", 0)
    total = base.get("total", 0)
    story = base.get("story_title") or part_dir.name.split("_part")[0]
    title = base.get("title") or story
    part_label = f"Часть {part} из {total}" if total > 1 else ""
    metadata = {
        "story_title": story,
        "part": part,
        "total": total,
        "part_label": part_label,
        "part_title": title,
        "hook": base.get("hook", ""),
        "summary": base.get("summary", ""),
        "cliffhanger": base.get("cliffhanger", ""),
        "source_note": base.get("source_note", ""),
        "source_transcript": base.get("_source", ""),
        "background": base.get("background", ""),
        "accent_color": base.get("accent_color", ""),
        "platforms": META_CFG.get("platforms", []),
        "hashtags": META_CFG.get("hashtags", []),
        "caption_for_post": title + "\n\n" + (base.get("hook") or "") +
                            ("\n\n" + part_label if part_label else ""),
    }
    return metadata


def build_plaintext(meta: dict) -> str:
    """Удобный для копирования текстовый файл с метаданными."""
    hashtags = " ".join(meta.get("hashtags") or [])
    platforms = ", ".join(meta.get("platforms") or [])
    lines = [
        "=" * 60,
        f"ИСТОРИЯ: {meta.get('story_title', '')}",
        f"ЧАСТЬ: {meta.get('part', '?')} из {meta.get('total', '?')}"
        + (f"  ({meta.get('part_label')})" if meta.get('part_label') else ""),
        f"ЗАГОЛОВОК ЧАСТИ: {meta.get('part_title', '')}",
        f"ПЛАТФОРМЫ: {platforms}",
        "=" * 60,
        "",
        "--- ТЕКСТ ДЛЯ ПОСТА (копируй целиком) ---",
        "",
        (meta.get("caption_for_post") or "").strip(),
        "",
        hashtags,
        "",
        "-" * 60,
        "--- СЛУЖЕБНОЕ ---",
        f"Хук: {meta.get('hook', '')}",
        f"Суть: {meta.get('summary', '')}",
        f"Клиффхэнгер: {meta.get('cliffhanger', '')}",
        f"Источник: {meta.get('source_note', '')}",
        f"Транскрипт: {meta.get('source_transcript', '')}",
        f"Фон: {meta.get('background', '')}",
        "",
    ]
    return "\n".join(lines)


def _nest_legacy() -> None:
    """Старый вид «Название__partNN» собирается в папку ролика."""
    if not READY.is_dir():
        return
    for old in list(READY.iterdir()):
        if not old.is_dir() or "__part" not in old.name:
            continue
        story, _, part = old.name.rpartition("__part")
        dest = READY / story / f"part{part}"
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        old.rename(dest)
        log.info("[ready] папка ролика: %s -> %s", old.name, dest.relative_to(READY))


def main() -> int:
    _nest_legacy()
    parts = _part_dirs()
    log.info("вход: %d готовых частей в work/", len(parts))
    moved = 0
    for part_dir in parts:
        meta = build_metadata(part_dir)
        slug = common.slugify(meta["story_title"], 80)
        dest = READY / slug / f"part{meta['part']:02d}"
        if dest.is_dir():
            # уже выгружено
            continue
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(part_dir / "final.mp4"), str(dest / "final.mp4"))
        done_dir = WORK / "done"
        done_dir.mkdir(parents=True, exist_ok=True)
        source = meta.get("source_transcript") or ""
        if source:
            (done_dir / f"{source}_part{meta.get('part', 0)}.done").write_text(
                dest.name + "\n", encoding="utf-8")
        (dest / "metadata.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # удобный для копирования текстовый файл
        (dest / "metadata.txt").write_text(build_plaintext(meta), encoding="utf-8")
        # переносим остатки (voice.wav, part_meta) в archive, чтобы не мусорить work
        for leftover in part_dir.iterdir():
            if leftover.is_file():
                leftover.unlink()
        try:
            part_dir.rmdir()
        except OSError:
            pass
        moved += 1
        log.info("[ready] %s -> %s", part_dir.name, dest.name)
    log.info("=== итог: в ready_videos перенесено %d ===", moved)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
