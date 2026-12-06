#!/usr/bin/env python3
"""Scan scripts_inbox, build input/<title>/, archive processed scenarios."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import shutil
import sys
from pathlib import Path


INVALID_WIN = r'<>:"/\\|?*'
PACKAGE_EXTS = {".txt", ".json"}


def load_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def ensure_dirs(cfg: dict) -> None:
    for key in (
        "input_dir",
        "input_work_dir",
        "montage_work_dir",
        "ready_dir",
        "archive_dir",
        "bgm_dir",
        "scripts_inbox",
        "scripts_archive",
    ):
        if key in cfg:
            Path(cfg[key]).mkdir(parents=True, exist_ok=True)


def safe_folder_name(title: str) -> str:
    name = title.strip()
    for ch in INVALID_WIN:
        name = name.replace(ch, "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name or "untitled"


def unique_path(path: Path) -> Path:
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


def voice_settings(cfg: dict, channel: str) -> dict:
    voices = cfg.get("voices") or {}
    if channel not in voices:
        raise ValueError(
            f"Unknown channel {channel!r}. "
            f"Known: {', '.join(voices) if voices else '(none)'}"
        )
    v = voices[channel]
    return {
        "voice": v.get("voice", "en-US-SteffanNeural"),
        "rate": v.get("rate", "+0%"),
        "pitch": v.get("pitch", "+0Hz"),
        "volume": v.get("volume", "+0%"),
    }


def _case_rep(m: re.Match, replacement: str) -> str:
    src = m.group(0)
    if src.isupper():
        return replacement.upper()
    if src[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def _clean_spoken(text: str) -> str:
    try:
        tools = Path(__file__).resolve().parent / "tools"
        if str(tools) not in sys.path:
            sys.path.insert(0, str(tools))
        from narrative_punch import clean_spoken

        return clean_spoken(text)
    except Exception:
        return (text or "").strip()


def humanize_for_tts(text: str) -> str:
    """Punchy Edge delivery: short beats, energy, sparse pauses (no drag)."""
    t = _clean_spoken(text)
    if not t:
        return t

    t = t.replace("—", ". ").replace("–", ". ").replace(" - ", ". ")
    t = re.sub(r";\s*", ". ", t)
    t = re.sub(r":\s+", ". ", t)
    # Strip leftover ellipsis from scripts — they make Edge crawl
    t = re.sub(r"\.{3,}", ". ", t)

    for pat, rep in (
        (r"\bdo not\b", "don't"),
        (r"\bdoes not\b", "doesn't"),
        (r"\bdid not\b", "didn't"),
        (r"\bcannot\b", "can't"),
        (r"\bcan not\b", "can't"),
        (r"\bwill not\b", "won't"),
        (r"\bis not\b", "isn't"),
        (r"\bare not\b", "aren't"),
        (r"\bwas not\b", "wasn't"),
        (r"\bwere not\b", "weren't"),
        (r"\bwould not\b", "wouldn't"),
        (r"\bcould not\b", "couldn't"),
        (r"\bshould not\b", "shouldn't"),
        (r"\bit is\b", "it's"),
        (r"\bthat is\b", "that's"),
        (r"\bwhat is\b", "what's"),
        (r"\bthere is\b", "there's"),
        (r"\byou are\b", "you're"),
        (r"\bthey are\b", "they're"),
        (r"\bwe are\b", "we're"),
        (r"\bI am\b", "I'm"),
        (r"\byou will\b", "you'll"),
        (r"\bthey will\b", "they'll"),
        (r"\blet us\b", "let's"),
        (r"\byou have\b", "you've"),
        (r"\bthey have\b", "they've"),
    ):
        t = re.sub(pat, lambda m, r=rep: _case_rep(m, r), t, flags=re.I)

    # Break long lines early → snappier cadence
    chunks: list[str] = []
    for s in re.split(r"(?<=[.!?])\s+", t):
        s = s.strip()
        if not s:
            continue
        words = s.rstrip(".!?").split()
        if len(words) >= 16 and "," in s:
            left, right = s.split(",", 1)
            left, right = left.strip(), right.strip()
            if len(left.split()) >= 5 and len(right.split()) >= 5:
                if not left.endswith((".", "!", "?")):
                    left += "."
                right = right[0].upper() + right[1:] if right else right
                chunks.extend([left, right])
                continue
        chunks.append(s)

    hook = re.compile(
        r"^(Stop|Listen|Wait|Look|Remember|Never|Don't|Watch|"
        r"Here's|Here is|Pay attention|Wake up)\b",
        re.I,
    )
    punch_kw = re.compile(
        r"\b(trap|lie|truth|fix|secret|mistake|weapon|game|pattern|"
        r"control|silence|status|power|fear|never|always|exactly|"
        r"leash|bait|frame|tempo|fix|lose|won|dead|kill)\b",
        re.I,
    )
    out: list[str] = []
    for s in chunks:
        core = s.rstrip(".!?")
        n = len(core.split())
        if hook.match(s) and not s.endswith(("!", "?")):
            s = core + "!"
        elif n <= 6 and s.endswith(".") and not s.endswith("..."):
            # Short lines hit harder with bang energy
            if punch_kw.search(s) or n <= 4:
                s = core + "!"
        out.append(s)
    t = " ".join(out)

    # Sparse dynamics only — long "..." chains were making it slow/monotone
    t = re.sub(r"\?\s+", "? ", t)
    t = re.sub(r"!\s+", "! ", t)
    # Micro-hit before contrast (comma beat, not ellipsis crawl)
    t = re.sub(
        r"\.\s+(But|And|So|Because|Now|Still|Yet|Then|Instead)\b",
        r". \1",
        t,
    )
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


def jitter_prosody(rate: str, pitch: str, text: str) -> tuple[str, str]:
    """Wide per-scene rate/pitch swings — kill flat metronome delivery."""
    def pct(s: str, default: int = 0) -> int:
        m = re.match(r"([+-]?\d+)%", (s or "").strip())
        return int(m.group(1)) if m else default

    def hz(s: str, default: int = 0) -> int:
        m = re.match(r"([+-]?\d+)\s*Hz", (s or "").strip(), re.I)
        return int(m.group(1)) if m else default

    r = pct(rate)
    p = hz(pitch)
    words = len((text or "").split())
    has_q = "?" in (text or "")
    has_bang = "!" in (text or "") or words <= 8

    if has_q and not has_bang:
        # Question: slight lean-in, still forward
        r += random.randint(-1, 2)
        p += random.randint(1, 3)
    elif has_bang:
        # Punch / short beat: push hard
        r += random.randint(4, 9)
        p += random.randint(1, 3)
    else:
        # Body: stay brisk with real variance
        r += random.randint(2, 7)
        p += random.randint(0, 2)

    if words >= 30:
        r -= 1  # barely ease monsters, don't drag

    r = max(2, min(24, r))
    p = max(-2, min(8, p))
    return f"{r:+d}%", f"{p:+d}Hz"


def _strip_package_wrappers(text: str) -> str:
    m = re.search(
        r"###PACKAGE###\s*(.*?)\s*###END###",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    return m.group(1).strip() if m else text.strip()


def _parse_kw_tags(description: str) -> tuple[str, str, str]:
    keywords = tags = hashtags = ""
    km = re.search(r"^Keywords\s*:\s*(.+)$", description, re.I | re.M)
    tm = re.search(r"^Tags\s*:\s*(.+)$", description, re.I | re.M)
    hm = re.search(r"^Hashtags\s*:\s*(.+)$", description, re.I | re.M)
    if km:
        keywords = km.group(1).strip()
    if tm:
        tags = tm.group(1).strip()
    if hm:
        hashtags = hm.group(1).strip()
    return keywords, tags, hashtags


def _clean_description(description: str) -> str:
    """Strip Keywords/Tags/Hashtags lines so they are not duplicated in metadata.txt."""
    clean = re.sub(r"^Keywords\s*:.*$", "", description, flags=re.I | re.M)
    clean = re.sub(r"^Tags\s*:.*$", "", clean, flags=re.I | re.M)
    clean = re.sub(r"^Hashtags\s*:.*$", "", clean, flags=re.I | re.M)
    return re.sub(r"\n{3,}", "\n\n", clean).strip()


def parse_shorts_block(body: str, long_scene_ids: set[int]) -> dict | None:
    """Parse ###SHORTS### ... section into shorts plan + metadata."""
    m = re.search(
        r"^###SHORTS###\s*(.*?)(?=^###END###|\Z)",
        body,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    if not m:
        return None
    sbody = m.group(1).strip()

    def sfield(name: str) -> str | None:
        mm = re.search(
            rf"^{name}\s*:\s*(.+)$",
            sbody,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        return mm.group(1).strip() if mm else None

    stitle = sfield("SHORTS_TITLE") or ""
    desc_m = re.search(
        r"^SHORTS_DESCRIPTION\s*:\s*\n?(.*?)(?=^SHORTS_THUMBNAIL_PROMPT\s*:|^SHORTS_SCENE_COUNT\s*:|^SHORTS_\d+\s*:)",
        sbody,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    description = (desc_m.group(1).strip() if desc_m else "").strip()
    keywords, tags, hashtags = _parse_kw_tags(description)
    description = _clean_description(description)

    sthumb_m = re.search(
        r"^SHORTS_THUMBNAIL_PROMPT\s*:\s*\n?(.*?)(?=^SHORTS_SCENE_COUNT\s*:|^SHORTS_\d+\s*:)",
        sbody,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    shorts_thumbnail_prompt = (sthumb_m.group(1).strip() if sthumb_m else "").strip()

    scenes: list[dict] = []
    for sm in re.finditer(
        r"^SHORTS_(\d+)\s*:\s*\n?(.*?)(?=^SHORTS_\d+\s*:|^###END###|\Z)",
        sbody,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    ):
        sid = int(sm.group(1))
        block = sm.group(2).strip()
        im = re.search(r"^IMAGE\s*:\s*(\d+)\s*$", block, re.I | re.M)
        tm = re.search(
            r"^SCRIPT\s*:\s*\n?(.*?)\s*$",
            block,
            flags=re.I | re.M | re.DOTALL,
        )
        if not im or not tm:
            raise ValueError(
                f"SHORTS_{sid} must contain IMAGE: <n> and SCRIPT: <text>"
            )
        image_id = int(im.group(1))
        script = tm.group(1).strip()
        if not script:
            raise ValueError(f"SHORTS_{sid} SCRIPT is empty")
        if long_scene_ids and image_id not in long_scene_ids:
            print(
                f"WARNING: SHORTS_{sid} IMAGE:{image_id} "
                f"not in long scene ids {sorted(long_scene_ids)}"
            )
        scenes.append({"id": sid, "image": image_id, "text": script})

    scenes.sort(key=lambda x: x["id"])
    if not scenes:
        raise ValueError("###SHORTS### present but no SHORTS_N blocks found")

    count_s = sfield("SHORTS_SCENE_COUNT")
    if count_s and count_s.isdigit() and int(count_s) != len(scenes):
        print(
            f"WARNING: SHORTS_SCENE_COUNT={count_s} "
            f"but found {len(scenes)} SHORTS blocks"
        )

    return {
        "title": stitle,
        "scenes": scenes,
        "thumbnail_prompt": shorts_thumbnail_prompt,
        "metadata": {
            "title": stitle,
            "description": description,
            "keywords": keywords,
            "tags": tags,
            "hashtags": hashtags,
        },
    }


def parse_producer_txt(text: str) -> dict:
    body = _strip_package_wrappers(text)

    def field(name: str) -> str | None:
        m = re.search(
            rf"^{name}\s*:\s*(.+)$",
            body,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        return m.group(1).strip() if m else None

    channel = field("CHANNEL")
    title = field("TITLE")
    if not channel or not title:
        raise ValueError("Producer file must contain CHANNEL: and TITLE:")

    # Long body without shorts section (avoids SCRIPT swallowing SHORTS)
    long_body = re.split(
        r"^###SHORTS###", body, maxsplit=1, flags=re.I | re.M
    )[0]

    desc_m = re.search(
        r"^DESCRIPTION\s*:\s*\n?(.*?)(?=^THUMBNAIL_PROMPT\s*:)",
        long_body,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    description = (desc_m.group(1).strip() if desc_m else "").strip()
    keywords, tags, hashtags = _parse_kw_tags(description)
    description = _clean_description(description)

    thumb_m = re.search(
        r"^THUMBNAIL_PROMPT\s*:\s*\n?(.*?)(?=^SCENE_COUNT\s*:|^IMAGE_PROMPT_\d+\s*:)",
        long_body,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    thumbnail_prompt = (thumb_m.group(1).strip() if thumb_m else "").strip()

    scene_count_s = field("SCENE_COUNT")
    scene_count = int(scene_count_s) if scene_count_s and scene_count_s.isdigit() else None

    stop = r"(?=^IMAGE_PROMPT_\d+\s*:|^SCRIPT_\d+\s*:|^###SHORTS###|^###END###|\Z)"
    image_prompts: dict[int, str] = {}
    for m in re.finditer(
        rf"^IMAGE_PROMPT_(\d+)\s*:\s*\n?(.*?){stop}",
        long_body,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    ):
        image_prompts[int(m.group(1))] = m.group(2).strip()

    scripts: dict[int, str] = {}
    for m in re.finditer(
        rf"^SCRIPT_(\d+)\s*:\s*\n?(.*?){stop}",
        long_body,
        flags=re.IGNORECASE | re.MULTILINE | re.DOTALL,
    ):
        scripts[int(m.group(1))] = m.group(2).strip()

    if not scripts:
        raise ValueError("No SCRIPT_N blocks found in producer file")

    ids = sorted(scripts.keys())
    if scene_count is not None and scene_count != len(ids):
        print(
            f"WARNING: SCENE_COUNT={scene_count} but found {len(ids)} SCRIPT blocks"
        )

    scenes = []
    for i in ids:
        text_i = scripts[i].strip()
        if not text_i:
            raise ValueError(f"SCRIPT_{i} is empty")
        scenes.append(
            {
                "id": i,
                "text": text_i,
                "image_prompt": image_prompts.get(i, "").strip(),
            }
        )

    missing_img = [s["id"] for s in scenes if not s["image_prompt"]]
    if missing_img:
        print(
            f"WARNING: missing IMAGE_PROMPT for scenes: "
            f"{', '.join(map(str, missing_img))}"
        )

    shorts = parse_shorts_block(body, set(ids))
    if shorts is None:
        print("WARNING: no ###SHORTS### block — Shorts will be skipped")

    shorts_thumb = ""
    if isinstance(shorts, dict):
        shorts_thumb = (shorts.get("thumbnail_prompt") or "").strip()

    return {
        "channel": channel,
        "title": title,
        "scenes": scenes,
        "thumbnail_prompt": thumbnail_prompt,
        "shorts_thumbnail_prompt": shorts_thumb,
        "shorts": shorts,
        "metadata": {
            "title": title,
            "description": description,
            "keywords": keywords,
            "tags": tags,
            "hashtags": hashtags,
        },
        "_source": "producer_txt",
    }


def load_project(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(raw)
        data["_source"] = "json"
        for i, scene in enumerate(data.get("scenes") or [], start=1):
            scene.setdefault("id", i)
            scene.setdefault("image_prompt", "")
        data.setdefault("thumbnail_prompt", "")
        data.setdefault("shorts_thumbnail_prompt", "")
        return data
    return parse_producer_txt(raw)


def write_metadata_file(
    path: Path,
    *,
    title: str,
    channel: str,
    meta: dict,
) -> Path:
    lines = [
        f"Title: {title}",
        f"Channel: {channel}",
        "",
        "Description:",
        str(meta.get("description", "")).strip(),
        "",
        f"Keywords: {meta.get('keywords', '')}",
        f"Tags: {meta.get('tags', '')}",
        f"Hashtags: {meta.get('hashtags', '')}",
        "",
    ]
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


def write_metadata(project_dir: Path, project: dict) -> Path:
    meta = project.get("metadata") or {}
    title = meta.get("title") or project.get("title") or project_dir.name
    return write_metadata_file(
        project_dir / "metadata.txt",
        title=title,
        channel=str(project.get("channel", "")),
        meta=meta,
    )


def write_shorts_artifacts(
    project_dir: Path,
    project: dict,
    plan_scenes: list[dict],
) -> tuple[Path, Path]:
    """Write shorts_plan.json + shorts_metadata.txt."""
    shorts = project.get("shorts") or {}
    meta = shorts.get("metadata") or {}
    stitle = meta.get("title") or shorts.get("title") or f"{project.get('title')} Shorts"
    plan = {
        "title": stitle,
        "scenes": plan_scenes,
    }
    plan_path = project_dir / "shorts_plan.json"
    plan_path.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    meta_path = write_metadata_file(
        project_dir / "shorts_metadata.txt",
        title=stitle,
        channel=str(project.get("channel", "")),
        meta=meta,
    )
    return plan_path, meta_path


def write_flow_prompts(project_dir: Path, project: dict) -> Path:
    lines: list[str] = []
    lines.append("GOOGLE FLOW - COPY PROMPTS BELOW")
    lines.append(f"Channel: {project.get('channel', '')}")
    lines.append(f"Title: {project.get('title', '')}")
    lines.append("")
    lines.append("=" * 60)
    lines.append("THUMBNAIL (copy everything between the lines)")
    lines.append("=" * 60)
    lines.append((project.get("thumbnail_prompt") or "").strip() or "(empty)")
    lines.append("=" * 60)
    lines.append("")
    lines.append("=" * 60)
    lines.append("SHORTS THUMBNAIL (copy everything between the lines)")
    lines.append("=" * 60)
    lines.append((project.get("shorts_thumbnail_prompt") or "").strip() or "(empty)")
    lines.append("=" * 60)
    lines.append("")

    scenes = sorted(project.get("scenes") or [], key=lambda s: int(s["id"]))
    for scene in scenes:
        sid = int(scene["id"])
        prompt = (scene.get("image_prompt") or "").strip() or "(empty)"
        lines.append("=" * 60)
        lines.append(f"IMAGE {sid}  ->  save as {sid}.jpg in this folder")
        lines.append("=" * 60)
        lines.append(prompt)
        lines.append("=" * 60)
        lines.append("")

    lines.append("SCRIPT REFERENCE (already used for TTS, do not paste to Flow)")
    lines.append("-" * 60)
    for scene in scenes:
        sid = int(scene["id"])
        lines.append(f"[{sid}] {scene.get('text', '').strip()}")
        lines.append("")

    path = project_dir / "prompts_for_flow.txt"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


async def synthesize_scene(
    text: str,
    out_path: Path,
    voice: str,
    rate: str,
    pitch: str,
    volume: str = "+0%",
    retries: int = 3,
) -> None:
    import edge_tts

    spoken = humanize_for_tts(text)
    use_rate, use_pitch = jitter_prosody(rate, pitch, spoken)
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            communicate = edge_tts.Communicate(
                text=spoken,
                voice=voice,
                rate=use_rate,
                pitch=use_pitch,
                volume=volume,
            )
            await communicate.save(str(out_path))
            if out_path.is_file() and out_path.stat().st_size > 1000:
                return
            last_err = RuntimeError("empty audio file")
        except Exception as e:
            last_err = e
        await asyncio.sleep(1.2 * attempt)
    raise RuntimeError(f"TTS failed for {out_path.name}: {last_err}")


def list_inbox_packages(inbox: Path) -> list[Path]:
    if not inbox.is_dir():
        return []
    files = [
        p
        for p in inbox.iterdir()
        if p.is_file()
        and p.suffix.lower() in PACKAGE_EXTS
        and not p.name.lower().startswith("readme")
    ]
    return sorted(files, key=lambda p: p.name.lower())


def archive_package(package_path: Path, archive_dir: Path) -> Path:
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_path(archive_dir / package_path.name)
    shutil.move(str(package_path), str(dest))
    return dest


async def build_async(
    project: dict,
    cfg: dict,
    force: bool,
    package_path: Path | None = None,
) -> Path:
    channel = project.get("channel")
    title = project.get("title")
    scenes = project.get("scenes") or []
    if not channel or not title:
        raise ValueError("Project needs 'channel' and 'title'")
    if not scenes:
        raise ValueError("Project needs non-empty scenes/scripts")

    vs = voice_settings(cfg, channel)
    # New packages land in input_work until generate promotes them to input
    input_dir = Path(cfg.get("input_work_dir") or cfg["input_dir"])
    project_dir = input_dir / safe_folder_name(title)
    project_dir.mkdir(parents=True, exist_ok=True)

    print(f"Project:  {project_dir}")
    print(f"Channel:  {channel}")
    print(f"Voice:    {vs['voice']} (rate={vs['rate']}, pitch={vs['pitch']})")
    print(f"Scenes:   {len(scenes)}")

    norm = []
    for i, scene in enumerate(scenes, start=1):
        sid = int(scene.get("id", i))
        text = (scene.get("text") or "").strip()
        if not text:
            raise ValueError(f"scene id={sid} has empty text")
        norm.append((sid, text, (scene.get("image_prompt") or "").strip()))
    norm.sort(key=lambda x: x[0])

    for sid, text, _img in norm:
        out_mp3 = project_dir / f"{sid}.mp3"
        if out_mp3.exists() and not force:
            print(f"  [{sid}] skip existing {out_mp3.name}")
            continue
        print(f"  [{sid}] TTS -> {out_mp3.name} ({len(text)} chars)")
        await synthesize_scene(
            text, out_mp3, vs["voice"], vs["rate"], vs["pitch"], vs.get("volume", "+0%")
        )

    meta_path = write_metadata(project_dir, project)
    flow_path = write_flow_prompts(project_dir, project)

    shorts = project.get("shorts")
    if shorts:
        print(f"Shorts:   {len(shorts.get('scenes') or [])} scene(s)")
        plan_scenes = []
        for sc in sorted(shorts["scenes"], key=lambda x: int(x["id"])):
            sid = int(sc["id"])
            out_mp3 = project_dir / f"shorts_{sid}.mp3"
            text = (sc.get("text") or "").strip()
            if out_mp3.exists() and not force:
                print(f"  [shorts {sid}] skip existing {out_mp3.name}")
            else:
                print(
                    f"  [shorts {sid}] TTS -> {out_mp3.name} "
                    f"(image={sc.get('image')}, {len(text)} chars)"
                )
                await synthesize_scene(
                    text,
                    out_mp3,
                    vs["voice"],
                    vs["rate"],
                    vs["pitch"],
                    vs.get("volume", "+0%"),
                )
            plan_scenes.append(
                {
                    "id": sid,
                    "image": int(sc["image"]),
                    "audio": out_mp3.name,
                }
            )
        plan_path, shorts_meta = write_shorts_artifacts(
            project_dir, project, plan_scenes
        )
        print(f"Shorts plan: {plan_path.name}")
        print(f"Shorts meta: {shorts_meta.name}")
    else:
        print("Shorts:   skipped (no ###SHORTS### block)")

    # keep package copy inside project
    dest_pkg = project_dir / "producer_package.txt"
    if package_path is not None and package_path.is_file():
        if package_path.suffix.lower() != ".json":
            dest_pkg.write_text(package_path.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            dest_pkg.write_text(
                json.dumps(project, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    else:
        dest_pkg.write_text(
            json.dumps(project, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print(f"Metadata: {meta_path.name}")
    print(f"Flow:     {flow_path.name}")

    missing_img = []
    for sid, _text, _img in norm:
        has_img = any(
            (project_dir / f"{sid}{ext}").exists()
            for ext in (".jpg", ".jpeg", ".png", ".webp", ".mp4")
        )
        if not has_img:
            missing_img.append(str(sid))

    print("\nNext:")
    root = Path(cfg.get("base_dir") or Path(__file__).resolve().parent)
    py = root / "venv" / "Scripts" / "python.exe"
    conf = root / "config.json"
    rg = root / "remote_generate.py"
    be = root / "batch_editor.py"
    print(f"  1) Generate images on notebook worker:")
    print(f'     {py} {rg} --config {conf} --only "{project_dir.name}"')
    print(f"  2) Optional: thumbnail.jpg in {project_dir}")
    if missing_img:
        print(f"     currently missing visuals: {', '.join(missing_img)}")
    print("  3) Render long + Shorts:")
    print(f'     {py} {be} --config {conf} --only "{project_dir.name}"')
    print(f"  (prompts also in {flow_path.name} if you need Flow fallback)")
    return project_dir


async def process_one(
    package_path: Path,
    cfg: dict,
    force: bool,
    do_archive: bool,
) -> bool:
    print(f"\n======== {package_path.name} ========")
    try:
        project = load_project(package_path)
        await build_async(project, cfg, force, package_path=package_path)
        if do_archive:
            archived = archive_package(
                package_path, Path(cfg["scripts_archive"])
            )
            print(f"Archived scenario -> {archived}")
        return True
    except Exception as e:
        print(f"ERROR: {package_path.name}: {e}", file=sys.stderr)
        print("Left in scripts_inbox (not archived).")
        return False


async def run_inbox(cfg: dict, force: bool) -> int:
    inbox = Path(cfg["scripts_inbox"])
    packages = list_inbox_packages(inbox)
    if not packages:
        print(f"No new scenarios in {inbox}")
        print("Drop producer .txt files there, then run build_project.py again.")
        return 0

    print(f"Found {len(packages)} scenario(s) in inbox:")
    for p in packages:
        print(f"  - {p.name}")

    ok = 0
    for package_path in packages:
        if await process_one(package_path, cfg, force, do_archive=True):
            ok += 1

    print(f"\nDone: {ok}/{len(packages)}")
    return 0 if ok == len(packages) else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Process producer scenarios from scripts_inbox "
            "(or one explicit file), then archive them"
        )
    )
    parser.add_argument(
        "package",
        nargs="?",
        default=None,
        help="Optional: process one file instead of scanning inbox",
    )
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parent / "config.json"),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate mp3 even if files already exist",
    )
    parser.add_argument(
        "--init-dirs",
        action="store_true",
        help="Create inbox/archive/input dirs and exit",
    )
    parser.add_argument(
        "--no-archive",
        action="store_true",
        help="Do not move source file to scripts_archive (only with explicit file)",
    )
    args = parser.parse_args()

    try:
        import edge_tts  # noqa: F401
    except ImportError:
        print("Install edge-tts: pip install edge-tts", file=sys.stderr)
        return 1

    cfg = load_json(Path(args.config))
    ensure_dirs(cfg)

    if args.init_dirs:
        print("Dirs ready:")
        for k in (
            "scripts_inbox",
            "scripts_archive",
            "input_dir",
            "ready_dir",
            "archive_dir",
            "bgm_dir",
        ):
            print(f"  {k}: {cfg.get(k)}")
        return 0

    if args.package:
        package_path = Path(args.package)
        if not package_path.is_file():
            print(f"Not found: {package_path}", file=sys.stderr)
            return 1
        ok = asyncio.run(
            process_one(
                package_path,
                cfg,
                args.force,
                do_archive=not args.no_archive,
            )
        )
        return 0 if ok else 1

    return asyncio.run(run_inbox(cfg, args.force))


if __name__ == "__main__":
    raise SystemExit(main())
