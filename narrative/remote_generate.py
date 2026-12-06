#!/usr/bin/env python3
"""Generate scene images: Cloudflare (character refs) or LAN notebook worker."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import cf_provider
import flow_provider

DEFAULT_NEGATIVE = (
    "blurry, low quality, watermark, text, logo, deformed, "
    "photorealistic, photo, 3d render, realistic skin, empty eyes"
)
JPEG_MAGIC = b"\xff\xd8\xff"
ROOT = Path(__file__).resolve().parent

def _flow_quota_stop(err: BaseException) -> bool:
    try:
        import sys
        from pathlib import Path as _P
        tools = _P(__file__).resolve().parent / "tools"
        if str(tools) not in sys.path:
            sys.path.insert(0, str(tools))
        import flow_budget as _fb
        if _fb.is_quota_error(str(err)):
            _fb.pause_from_error(err, source=str(ROOT))
            print("FLOW QUOTA/LIMIT — conveyor paused until refill", file=sys.stderr)
            return True
    except Exception as _e:
        print(f"flow quota check failed: {_e}", file=sys.stderr)
    return False




def clean_prompt_for_worker(prompt: str) -> str:
    text = prompt
    text = re.sub(r"@Julian\b", "the same man", text, flags=re.I)
    text = re.sub(r"@Marcus\b", "the same man", text, flags=re.I)
    text = re.sub(r"@Nova\b", "the same woman", text, flags=re.I)
    text = re.sub(r"@Cole\b", "the same man", text, flags=re.I)
    text = re.sub(r",?\s*matching the character reference", "", text, flags=re.I)
    return re.sub(r"\s{2,}", " ", text).strip(" ,")


def load_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def provider_name(cfg: dict, args: argparse.Namespace) -> str:
    if args.provider:
        return args.provider
    return str((cfg.get("image_provider") or "cloudflare")).lower()


def worker_base(cfg: dict) -> str:
    remote = cfg.get("remote_worker") or {}
    base = (remote.get("base_url") or "").rstrip("/")
    if not base:
        raise SystemExit("config.json missing remote_worker.base_url")
    return base


def health_check_lan(base: str, timeout: float = 15.0) -> dict:
    req = urllib.request.Request(f"{base}/health", method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def generate_lan(
    base: str,
    *,
    prompt: str,
    out_path: Path,
    negative: str,
    width: int,
    height: int,
    steps: int,
    seed: int | None,
    upscale: bool,
    timeout: float,
    character: str | None,
) -> None:
    payload: dict = {
        "prompt": prompt,
        "negative_prompt": negative,
        "width": width,
        "height": height,
        "steps": steps,
        "upscale": upscale,
        "return_base64": False,
    }
    if seed is not None:
        payload["seed"] = seed
    if character:
        payload["character"] = character

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/generate",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
        ctype = (resp.headers.get("Content-Type") or "").lower()

    if body.startswith(JPEG_MAGIC) or "jpeg" in ctype or "jpg" in ctype:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(body)
        return
    try:
        err = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        err = body[:300]
    raise RuntimeError(f"LAN generate not JPEG: {err}")


def find_project_dir(cfg: dict, name: str) -> Path:
    root = Path(cfg["input_dir"])
    direct = root / name
    if direct.is_dir():
        return direct
    raise SystemExit(f"Project folder not found under {root}: {name}")


def load_project_meta(project_dir: Path) -> dict:
    meta = project_dir / "project.json"
    return load_json(meta) if meta.is_file() else {}


def load_scenes(project_dir: Path) -> list[dict]:
    data = load_project_meta(project_dir)
    scenes = data.get("scenes") or []
    if scenes:
        return sorted(scenes, key=lambda s: int(s["id"]))

    flow = project_dir / "prompts_for_flow.txt"
    if not flow.is_file():
        raise SystemExit(f"No project.json or prompts_for_flow.txt in {project_dir}")

    text = flow.read_text(encoding="utf-8")
    scenes = []
    for m in re.finditer(
        r"IMAGE\s+(\d+)\s+.*?={3,}\s*\n(.*?)(?=\n={3,}|\Z)",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    ):
        sid = int(m.group(1))
        prompt = m.group(2).strip()
        prompt = re.sub(r"^=+\s*", "", prompt).strip()
        prompt = re.sub(r"\n=+\s*$", "", prompt).strip()
        if prompt and prompt != "(empty)":
            scenes.append({"id": sid, "image_prompt": prompt})
    if not scenes:
        raise SystemExit(f"No IMAGE prompts parsed from {flow}")
    return scenes


def read_channel(project_dir: Path) -> str:
    meta = load_project_meta(project_dir)
    channel = str(meta.get("channel") or "").strip()
    if channel:
        return channel
    for name in ("metadata.txt", "prompts_for_flow.txt", "producer_package.txt"):
        path = project_dir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"(?im)^Channel:\s*(.+)\s*$", text)
        if m:
            return m.group(1).strip()
        m = re.search(r"(?im)^CHANNEL:\s*(.+)\s*$", text)
        if m:
            return m.group(1).strip()
    return ""


def character_for_project(cfg: dict, project_dir: Path) -> str | None:
    remote = cfg.get("remote_worker") or {}
    cf = cfg.get("cloudflare") or {}
    flow = cfg.get("flow") or {}
    mapping = (
        flow.get("channel_character")
        or cf.get("channel_character")
        or remote.get("channel_character")
        or {
            "WhyNow": "Nova",
            "FactHook": "Cole",
            "ShadowMind": "Julian",
            "BrainForge": "Marcus",
        }
    )
    channel = read_channel(project_dir)
    return mapping.get(channel) or flow.get("character") or cf.get("character") or remote.get("character")


def already_has_image(project_dir: Path, sid: int) -> Path | None:
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        p = project_dir / f"{sid}{ext}"
        if p.is_file() and p.stat().st_size > 1000:
            return p
    return None


def already_has_thumbnail(project_dir: Path) -> Path | None:
    for name in ("thumbnail.jpg", "thumbnail.jpeg", "thumbnail.png", "thumb.jpg"):
        p = project_dir / name
        if p.is_file() and p.stat().st_size > 1000:
            return p
    for p in project_dir.iterdir():
        if not p.is_file():
            continue
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            continue
        if p.stem.lower().startswith("thumbnail") and p.stat().st_size > 1000:
            return p
    return None


def load_thumbnail_prompt(project_dir: Path) -> str:
    meta = load_project_meta(project_dir)
    tp = (meta.get("thumbnail_prompt") or "").strip()
    if tp and tp != "(empty)":
        return tp

    pkg = project_dir / "producer_package.txt"
    if pkg.is_file():
        text = pkg.read_text(encoding="utf-8", errors="replace")
        m = re.search(
            r"^THUMBNAIL_PROMPT\s*:\s*\n?(.*?)(?=^SCENE_COUNT\s*:|^IMAGE_PROMPT_\d+\s*:|^SHORTS_THUMBNAIL_PROMPT\s*:|\Z)",
            text,
            flags=re.I | re.M | re.S,
        )
        if m:
            val = m.group(1).strip()
            if val and val != "(empty)":
                return val

    flow = project_dir / "prompts_for_flow.txt"
    if flow.is_file():
        text = flow.read_text(encoding="utf-8", errors="replace")
        m = re.search(
            r"THUMBNAIL(?!\s*SHORTS).*?\n={3,}\s*\n(.*?)(?=\n={3,}|\Z)",
            text,
            flags=re.I | re.S,
        )
        if m:
            val = m.group(1).strip()
            val = re.sub(r"^=+\s*", "", val).strip()
            if val and val != "(empty)":
                return val
    return ""


def load_shorts_thumbnail_prompt(project_dir: Path) -> str:
    meta = load_project_meta(project_dir)
    tp = (meta.get("shorts_thumbnail_prompt") or "").strip()
    if tp and tp != "(empty)":
        return tp

    pkg = project_dir / "producer_package.txt"
    if pkg.is_file():
        text = pkg.read_text(encoding="utf-8", errors="replace")
        m = re.search(
            r"^SHORTS_THUMBNAIL_PROMPT\s*:\s*\n?(.*?)(?=^SHORTS_SCENE_COUNT\s*:|^SHORTS_\d+\s*:|\Z)",
            text,
            flags=re.I | re.M | re.S,
        )
        if m:
            val = m.group(1).strip()
            if val and val != "(empty)":
                return val

    flow = project_dir / "prompts_for_flow.txt"
    if flow.is_file():
        text = flow.read_text(encoding="utf-8", errors="replace")
        m = re.search(
            r"SHORTS\s+THUMBNAIL.*?\n={3,}\s*\n(.*?)(?=\n={3,}|\Z)",
            text,
            flags=re.I | re.S,
        )
        if m:
            val = m.group(1).strip()
            val = re.sub(r"^=+\s*", "", val).strip()
            if val and val != "(empty)":
                return val

    # Fallback: adapt long thumb for vertical Shorts cover
    long_p = load_thumbnail_prompt(project_dir)
    if not long_p:
        return ""
    return (
        long_p.rstrip().rstrip(".")
        + ", vertical 9:16 phone composition, subject large and centered, "
        "bold readable text, no tiny details at edges"
    )


def already_has_shorts_thumbnail(project_dir: Path) -> Path | None:
    for name in ("shorts_thumbnail.jpg", "shorts_thumbnail.jpeg", "shorts_thumbnail.png"):
        p = project_dir / name
        if p.is_file() and p.stat().st_size > 1000:
            return p
    return None


def _gen_one_image(
    *,
    prov: str,
    prompt: str,
    out_path: Path,
    character: str | None,
    seed: int | None,
    timeout: float,
    flow_cfg,
    face_path,
    body_path,
    accounts_path,
    model: str,
    negative: str,
    width: int,
    height: int,
    steps: int,
    upscale: bool,
    cfg: dict,
    aspect_ratio: str | None = None,
) -> None:
    if prov == "flow":
        assert flow_cfg and character
        raw = flow_provider.generate_image(
            flow_cfg,
            prompt=prompt,
            character_name=character,
            seed=seed,
            timeout=timeout,
            aspect_ratio=aspect_ratio,
        )
        out_path.write_bytes(raw)
    elif prov == "cloudflare":
        assert face_path and body_path and accounts_path and character
        prompt_clean = clean_prompt_for_worker(prompt)
        full = cf_provider.build_prompt(prompt_clean, character)
        raw = cf_provider.generate_with_rotation(
            accounts_path,
            model=model,
            prompt=full,
            face_path=face_path,
            body_path=body_path,
            width=width,
            height=height,
            seed=seed,
            timeout=timeout,
        )
        cf_provider.jpeg_to_file(raw, out_path)
    else:
        prompt_clean = clean_prompt_for_worker(prompt)
        generate_lan(
            worker_base(cfg),
            prompt=prompt_clean,
            out_path=out_path,
            negative=negative,
            width=width,
            height=height,
            steps=steps,
            seed=seed,
            upscale=upscale,
            timeout=timeout,
            character=character,
        )


def run_project(cfg: dict, project_dir: Path, args: argparse.Namespace) -> int:
    prov = provider_name(cfg, args)
    remote = cfg.get("remote_worker") or {}
    cf_cfg = cfg.get("cloudflare") or {}

    width = int(args.width or cf_cfg.get("width") or remote.get("width") or 1280)
    height = int(args.height or cf_cfg.get("height") or remote.get("height") or 720)
    # CF klein ignores steps; keep for LAN
    steps = int(args.steps or remote.get("steps") or 30)
    negative = args.negative or remote.get("negative_prompt") or DEFAULT_NEGATIVE
    upscale = (
        args.upscale
        if args.upscale is not None
        else bool(remote.get("upscale", False))
    )
    timeout = float(
        args.timeout
        or cf_cfg.get("timeout_sec")
        or remote.get("timeout_sec")
        or 180
    )
    pause = float(args.pause or cf_cfg.get("pause_sec") or remote.get("pause_sec") or 0.3)

    thumbs_only = bool(getattr(args, "thumbs_only", False))
    try:
        scenes = load_scenes(project_dir)
    except SystemExit:
        if thumbs_only:
            scenes = []
        else:
            raise
    character = args.character or character_for_project(cfg, project_dir)
    print(f"Provider: {prov}")
    print(f"Project:  {project_dir.name}")
    print(f"Scenes:   {len(scenes)}" + (" (thumbs-only)" if thumbs_only else ""))
    print(f"Character:{character or '(none)'}")
    print(f"Size:     {width}x{height}")

    face_path = body_path = None
    accounts_path = None
    flow_cfg = None
    flow_path = None
    model = cf_provider.DEFAULT_MODEL

    if prov == "flow":
        if not character:
            print("ERROR: Flow needs character (Julian/Marcus)", file=sys.stderr)
            return 1
        flow_path = Path(
            (cfg.get("flow") or {}).get("accounts_file")
            or (ROOT / "flow_accounts.json")
        )
        if not flow_path.is_file():
            print(
                f"ERROR: missing {flow_path}\n"
                f"See SETUP_FLOW_USEAPI.txt and flow_accounts.example.json",
                file=sys.stderr,
            )
            return 1
        flow_cfg = flow_provider.load_flow_cfg(flow_path)
        print(f"Flow:     {flow_cfg.get('email')}")
        print(f"Model:    {flow_cfg.get('model') or 'nano-banana-pro'}")
        try:
            cid = flow_provider.resolve_character_id(flow_cfg, character)
            print(f"Char ID:  {cid[:48]}…")
        except Exception as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
    elif prov == "cloudflare":
        if not character:
            print("ERROR: Cloudflare needs character (Julian/Marcus)", file=sys.stderr)
            return 1
        accounts_path = Path(
            cf_cfg.get("accounts_file")
            or (ROOT / "cloudflare_accounts.json")
        )
        if not accounts_path.is_file():
            print(
                f"ERROR: missing {accounts_path}\n"
                f"Copy cloudflare_accounts.example.json -> cloudflare_accounts.json "
                f"and fill account_id + api_token (several accounts for rotation).",
                file=sys.stderr,
            )
            return 1
        chars_dir = Path(cfg.get("characters_dir") or (ROOT / "characters"))
        cache = chars_dir / ".cf_refs"
        face_path, body_path = cf_provider.character_refs(chars_dir, character, cache)
        model = str(cf_cfg.get("model") or cf_provider.DEFAULT_MODEL)
        print(f"Refs:     {face_path.name}, {body_path.name}")
        print(f"Accounts: {accounts_path}")
        print(f"Model:    {model}")
    else:
        base = worker_base(cfg)
        print(f"Worker:   {base}")
        try:
            h = health_check_lan(base)
            print(f"Health:   {h}")
        except Exception as e:
            print(f"ERROR: LAN health failed: {e}", file=sys.stderr)
            return 1

    ok = skip = fail = 0
    for scene in ([] if thumbs_only else scenes):
        sid = int(scene["id"])
        prompt = (scene.get("image_prompt") or "").strip()
        out = project_dir / f"{sid}.jpg"

        if not args.force:
            existing = already_has_image(project_dir, sid)
            if existing:
                print(f"[{sid}] skip ({existing.name})")
                skip += 1
                ok += 1
                continue

        if not prompt:
            print(f"[{sid}] FAIL empty prompt", file=sys.stderr)
            fail += 1
            continue

        seed = args.seed
        if seed is None and (
            cf_cfg.get("seed_from_id", True) if prov == "cloudflare" else remote.get("seed_from_id")
        ):
            seed = sid

        print(f"[{sid}] generate -> {out.name}")
        try:
            if prov == "flow":
                assert flow_cfg and character
                # Keep Flow-style prompt; provider rewrites @Julian -> @character_1
                raw = flow_provider.generate_image(
                    flow_cfg,
                    prompt=prompt,
                    character_name=character,
                    seed=seed,
                    timeout=timeout,
                )
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(raw)
            elif prov == "cloudflare":
                assert face_path and body_path and accounts_path and character
                prompt_clean = clean_prompt_for_worker(prompt)
                full = cf_provider.build_prompt(prompt_clean, character)
                raw = cf_provider.generate_with_rotation(
                    accounts_path,
                    model=model,
                    prompt=full,
                    face_path=face_path,
                    body_path=body_path,
                    width=width,
                    height=height,
                    seed=seed,
                    timeout=timeout,
                )
                cf_provider.jpeg_to_file(raw, out)
            else:
                prompt_clean = clean_prompt_for_worker(prompt)
                generate_lan(
                    worker_base(cfg),
                    prompt=prompt_clean,
                    out_path=out,
                    negative=negative,
                    width=width,
                    height=height,
                    steps=steps,
                    seed=seed,
                    upscale=upscale,
                    timeout=timeout,
                    character=character,
                )
            print(f"[{sid}] OK {out.stat().st_size} bytes")
            ok += 1
        except Exception as e:
            print(f"[{sid}] FAIL {e}", file=sys.stderr)
            fail += 1
            if _flow_quota_stop(e):
                print(f"\nDone: ok={ok} skip={skip} fail={fail} (flow limit)")
                return 75
        if pause > 0:
            time.sleep(pause)

    # Long thumbnail (16:9) from THUMBNAIL_PROMPT
    thumb_out = project_dir / "thumbnail.jpg"
    thumb_prompt = load_thumbnail_prompt(project_dir)
    existing_thumb = None if args.force else already_has_thumbnail(project_dir)
    if existing_thumb:
        print(f"[thumb] skip ({existing_thumb.name})")
        skip += 1
        ok += 1
    elif not thumb_prompt:
        print("[thumb] SKIP: no THUMBNAIL_PROMPT found", file=sys.stderr)
    else:
        thumb_seed = args.seed if args.seed is not None else 0
        print(f"[thumb] generate -> {thumb_out.name}")
        try:
            _gen_one_image(
                prov=prov,
                prompt=thumb_prompt,
                out_path=thumb_out,
                character=character,
                seed=thumb_seed,
                timeout=timeout,
                flow_cfg=flow_cfg,
                face_path=face_path,
                body_path=body_path,
                accounts_path=accounts_path,
                model=model,
                negative=negative,
                width=width,
                height=height,
                steps=steps,
                upscale=upscale,
                cfg=cfg,
                aspect_ratio="16:9",
            )
            print(f"[thumb] OK {thumb_out.stat().st_size} bytes")
            ok += 1
        except Exception as e:
            print(f"[thumb] FAIL {e}", file=sys.stderr)
            fail += 1
        if pause > 0:
            time.sleep(pause)

    # Shorts thumbnail (9:16) when shorts_plan exists or prompt present
    need_shorts_thumb = (project_dir / "shorts_plan.json").is_file() or bool(
        load_shorts_thumbnail_prompt(project_dir)
    )
    if need_shorts_thumb:
        s_out = project_dir / "shorts_thumbnail.jpg"
        s_prompt = load_shorts_thumbnail_prompt(project_dir)
        existing_s = None if args.force else already_has_shorts_thumbnail(project_dir)
        if existing_s:
            print(f"[shorts_thumb] skip ({existing_s.name})")
            skip += 1
            ok += 1
        elif not s_prompt:
            print("[shorts_thumb] SKIP: no SHORTS_THUMBNAIL_PROMPT", file=sys.stderr)
        else:
            s_seed = (args.seed + 1) if args.seed is not None else 1
            print(f"[shorts_thumb] generate -> {s_out.name}")
            try:
                _gen_one_image(
                    prov=prov,
                    prompt=s_prompt,
                    out_path=s_out,
                    character=character,
                    seed=s_seed,
                    timeout=timeout,
                    flow_cfg=flow_cfg,
                    face_path=face_path,
                    body_path=body_path,
                    accounts_path=accounts_path,
                    model=model,
                    negative=negative,
                    width=720,
                    height=1280,
                    steps=steps,
                    upscale=upscale,
                    cfg=cfg,
                    aspect_ratio="9:16",
                )
                print(f"[shorts_thumb] OK {s_out.stat().st_size} bytes")
                ok += 1
            except Exception as e:
                print(f"[shorts_thumb] FAIL {e}", file=sys.stderr)
                fail += 1
                if _flow_quota_stop(e):
                    print(f"\nDone: ok={ok} skip={skip} fail={fail} (flow limit)")
                    return 75
            if pause > 0:
                time.sleep(pause)

    print(f"\nDone: ok={ok} skip={skip} fail={fail}")
    if fail == 0 and prov == "cloudflare":
        print(
            "\nNEXT (montage on NOTEBOOK):\n"
            f'  1) Copy folder to notebook:\n'
            f'     {project_dir}\n'
            f"  2) On notebook run batch_editor (see remote_bridge\\TO_NOTEBOOK_MONTAGE.txt)"
        )
    return 0 if fail == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate project images (cloudflare | lan)"
    )
    parser.add_argument("--config", default=str(ROOT / "config.json"))
    parser.add_argument("--only", default=None, help="Project folder under input/")
    parser.add_argument(
        "--provider",
        choices=("cloudflare", "lan", "flow"),
        default=None,
        help="Override config image_provider",
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--thumbs-only",
        action="store_true",
        help="Generate only thumbnail.jpg + shorts_thumbnail.jpg (skip scenes)",
    )
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--steps", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--negative", default=None)
    parser.add_argument(
        "--upscale", action=argparse.BooleanOptionalAction, default=None
    )
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--pause", type=float, default=None)
    parser.add_argument("--character", default=None)
    parser.add_argument(
        "--health-only",
        action="store_true",
        help="LAN worker health (or CF accounts file check)",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="One Cloudflare test image using Julian refs -> remote_bridge/_cf_smoke.jpg",
    )
    args = parser.parse_args()
    cfg = load_json(Path(args.config))
    prov = provider_name(cfg, args)

    if args.health_only:
        if prov == "flow":
            path = Path(
                (cfg.get("flow") or {}).get("accounts_file")
                or (ROOT / "flow_accounts.json")
            )
            if not path.is_file():
                print(f"MISSING {path}", file=sys.stderr)
                return 1
            fcfg = flow_provider.load_flow_cfg(path)
            chars = flow_provider.list_characters(fcfg["api_token"], fcfg["email"])
            print(
                json.dumps(
                    {
                        "provider": "flow",
                        "email": fcfg["email"],
                        "model": fcfg.get("model"),
                        "characters": [
                            {"name": c.get("displayName"), "id": c.get("character")}
                            for c in chars
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if prov == "cloudflare":
            cf_cfg = cfg.get("cloudflare") or {}
            path = Path(cf_cfg.get("accounts_file") or (ROOT / "cloudflare_accounts.json"))
            if not path.is_file():
                print(f"MISSING {path}", file=sys.stderr)
                return 1
            data = cf_provider.load_accounts(path)
            acc = cf_provider.current_account(data)
            print(
                json.dumps(
                    {
                        "provider": "cloudflare",
                        "accounts": len(data["accounts"]),
                        "active": acc.get("name"),
                        "model": cf_cfg.get("model") or cf_provider.DEFAULT_MODEL,
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        try:
            print(json.dumps(health_check_lan(worker_base(cfg)), ensure_ascii=False))
            return 0
        except Exception as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1

    if args.smoke:
        # Default smoke target follows config provider; force with --provider
        smoke_prov = args.provider or provider_name(cfg, args)
        if smoke_prov == "flow":
            path = Path(
                (cfg.get("flow") or {}).get("accounts_file")
                or (ROOT / "flow_accounts.json")
            )
            fcfg = flow_provider.load_flow_cfg(path)
            char_name = args.character or "Nova"
            prompt = (
                f"@{char_name} leaning close toward the viewer with a curious smile, "
                "one finger raised as if revealing a surprising fact, "
                "hand-drawn 2D digital illustration matching the character reference, "
                "indie graphic novel art, clean ink outlines, soft cel shading, "
                "textured off-white parchment background, muted earthy and slate colors"
            )
            raw = flow_provider.generate_image(
                fcfg,
                prompt=prompt,
                character_name=char_name,
                seed=11,
                timeout=180,
            )
            out = ROOT / "remote_bridge" / "_flow_smoke.jpg"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(raw)
            print(f"SMOKE OK {out} ({out.stat().st_size} bytes) character={char_name}")
            return 0

        args.provider = "cloudflare"
        cf_cfg = cfg.get("cloudflare") or {}
        accounts_path = Path(
            cf_cfg.get("accounts_file") or (ROOT / "cloudflare_accounts.json")
        )
        chars_dir = Path(cfg.get("characters_dir") or (ROOT / "characters"))
        face, body = cf_provider.character_refs(
            chars_dir, "Julian", chars_dir / ".cf_refs"
        )
        prompt = cf_provider.build_prompt(
            "man leaning toward viewer with polite smile, one finger raised",
            "Julian",
        )
        raw = cf_provider.generate_with_rotation(
            accounts_path,
            model=str(cf_cfg.get("model") or cf_provider.DEFAULT_MODEL),
            prompt=prompt,
            face_path=face,
            body_path=body,
            width=int(cf_cfg.get("width") or 1280),
            height=int(cf_cfg.get("height") or 720),
            seed=11,
            timeout=float(cf_cfg.get("timeout_sec") or 180),
        )
        out = ROOT / "remote_bridge" / "_cf_smoke.jpg"
        cf_provider.jpeg_to_file(raw, out)
        print(f"SMOKE OK {out} ({out.stat().st_size} bytes)")
        return 0

    if not args.only:
        print("ERROR: --only <project folder> required", file=sys.stderr)
        return 2

    return run_project(cfg, find_project_dir(cfg, args.only), args)


if __name__ == "__main__":
    raise SystemExit(main())
