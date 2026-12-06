#!/usr/bin/env python3
"""Cloudflare Workers AI image gen with character refs + account rotation."""

from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path

import requests
from PIL import Image

# klein = faster/cheaper but drifts style; dev = stronger ref lock
DEFAULT_MODEL = "@cf/black-forest-labs/flux-2-dev"
MAX_REF = 512

# Errors that mean "switch Cloudflare account"
ROTATE_MARKERS = (
    "429",
    "402",
    "rate limit",
    "quota",
    "exceeded",
    "insufficient",
    "neurons",
    "limit",
    "too many",
    "capacity",
)


def load_accounts(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("accounts"):
        raise SystemExit(f"No accounts in {path}")
    data.setdefault("active_index", 0)
    return data


def save_accounts(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def current_account(data: dict) -> dict:
    idx = int(data.get("active_index") or 0) % len(data["accounts"])
    data["active_index"] = idx
    return data["accounts"][idx]


def rotate_account(path: Path, data: dict, reason: str) -> dict:
    old = current_account(data)
    data["active_index"] = (int(data["active_index"]) + 1) % len(data["accounts"])
    save_accounts(path, data)
    new = current_account(data)
    print(
        f"CF rotate: {old.get('name')} -> {new.get('name')} ({reason})"
    )
    return new


def should_rotate(exc: BaseException, status: int | None = None) -> bool:
    if status in (402, 429, 503):
        return True
    msg = str(exc).lower()
    return any(m in msg for m in ROTATE_MARKERS)


def prepare_ref(
    src: Path,
    dest: Path,
    *,
    max_side: int = MAX_REF,
    crop_face: bool = False,
) -> Path:
    """CF requires refs <512px. Face: center-crop bust for stronger identity."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    im = Image.open(src).convert("RGB")
    w, h = im.size
    if crop_face:
        # Focus upper-center (face), square crop
        side = min(w, h)
        left = max(0, (w - side) // 2)
        top = max(0, int(h * 0.02))
        if top + side > h:
            top = max(0, h - side)
        im = im.crop((left, top, left + side, top + side))
        w, h = im.size
    scale = min(1.0, max_side / max(w, h))
    if scale < 1.0:
        im = im.resize(
            (max(1, int(w * scale)), max(1, int(h * scale))),
            Image.Resampling.LANCZOS,
        )
    im.save(dest, format="JPEG", quality=95)
    return dest


def character_refs(chars_dir: Path, character: str, cache_dir: Path) -> tuple[Path, Path]:
    who = chars_dir / character
    face = who / "face.jpg"
    body = who / "body.jpg"
    if not face.is_file() or not body.is_file():
        raise FileNotFoundError(
            f"Need {face} and {body}. Drop refs via characters/DROP_HERE first."
        )
    face_c = prepare_ref(
        face, cache_dir / f"{character}_face.jpg", crop_face=True
    )
    body_c = prepare_ref(
        body, cache_dir / f"{character}_body.jpg", crop_face=False
    )
    return face_c, body_c


def build_prompt(scene: str, character: str) -> str:
    # Keep style locked to refs; avoid "cute cel" drift and CF moderation triggers.
    return (
        f"Using image 0 as the character face reference and image 1 as the body/outfit reference, "
        f"create a new illustration of the same adult male character ({character}). "
        f"Preserve identity from image 0 (face, hair, expression range). "
        f"Match the art style of the references: mature graphic-novel illustration with "
        f"stipple and soft ink shading, muted earthy colors, textured parchment background. "
        f"Clothing like image 1: dark turtleneck and dark overcoat. "
        f"Composition: {scene}. "
        f"Avoid anime, chibi, childish cartoon, and photorealism."
    )


def _decode_image_response(resp: requests.Response) -> bytes:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    raw = resp.content
    if "image/" in ctype or raw[:3] == b"\xff\xd8\xff" or raw[:8] == b"\x89PNG\r\n\x1a\n":
        return raw
    # JSON with base64
    try:
        data = resp.json()
    except Exception as e:
        raise RuntimeError(f"CF bad response ({ctype}): {raw[:200]!r}") from e

    # common shapes
    if isinstance(data, dict):
        if "result" in data and isinstance(data["result"], dict):
            data = data["result"]
        for key in ("image", "image_b64", "b64_json"):
            if key in data and isinstance(data[key], str):
                b64 = data[key]
                if b64.startswith("data:"):
                    b64 = b64.split(",", 1)[-1]
                return base64.b64decode(b64)
        if data.get("success") is False:
            raise RuntimeError(f"CF API error: {data}")
    raise RuntimeError(f"CF unknown JSON image payload: {str(data)[:300]}")


def generate_cf(
    *,
    account_id: str,
    api_token: str,
    model: str,
    prompt: str,
    face_path: Path,
    body_path: Path,
    width: int,
    height: int,
    seed: int | None,
    timeout: float,
) -> bytes:
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
        f"/ai/run/{model}"
    )
    files = {
        "input_image_0": ("face.jpg", face_path.read_bytes(), "image/jpeg"),
        "input_image_1": ("body.jpg", body_path.read_bytes(), "image/jpeg"),
    }
    data = {
        "prompt": prompt,
        "width": str(width),
        "height": str(height),
    }
    if seed is not None:
        data["seed"] = str(int(seed))

    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_token}"},
        data=data,
        files=files,
        timeout=timeout,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:500]}")
    return _decode_image_response(resp)


def generate_with_rotation(
    accounts_path: Path,
    *,
    model: str,
    prompt: str,
    face_path: Path,
    body_path: Path,
    width: int,
    height: int,
    seed: int | None,
    timeout: float,
    max_rotations: int | None = None,
) -> bytes:
    data = load_accounts(accounts_path)
    n = len(data["accounts"])
    tries = n if max_rotations is None else min(n, max_rotations)
    last_err: Exception | None = None

    for attempt in range(tries):
        acc = current_account(data)
        name = acc.get("name") or f"idx{data['active_index']}"
        try:
            print(f"  CF account={name} model={model}")
            return generate_cf(
                account_id=acc["account_id"],
                api_token=acc["api_token"],
                model=model,
                prompt=prompt,
                face_path=face_path,
                body_path=body_path,
                width=width,
                height=height,
                seed=seed,
                timeout=timeout,
            )
        except Exception as e:
            last_err = e
            status = None
            msg = str(e)
            if msg.startswith("HTTP "):
                try:
                    status = int(msg.split()[1].rstrip(":"))
                except Exception:
                    status = None
            if attempt + 1 < tries and should_rotate(e, status):
                rotate_account(accounts_path, data, msg[:120])
                data = load_accounts(accounts_path)
                time.sleep(1.0)
                continue
            raise

    assert last_err is not None
    raise last_err


def jpeg_to_file(image_bytes: bytes, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # normalize to jpeg
    if image_bytes[:3] == b"\xff\xd8\xff":
        out_path.write_bytes(image_bytes)
        return
    im = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    im.save(out_path, format="JPEG", quality=92)
