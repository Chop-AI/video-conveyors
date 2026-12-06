#!/usr/bin/env python3
"""Google Flow images via useapi.net (character-locked Nano Banana)."""

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from urllib.parse import quote

import requests

API = "https://api.useapi.net/v1/google-flow"


def load_flow_cfg(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("api_token") or "YOUR_" in str(data.get("api_token")):
        raise SystemExit(f"Fill api_token in {path}")
    if not data.get("email") or "@" not in str(data.get("email")):
        raise SystemExit(f"Fill email (Pro Gmail) in {path}")
    return data


def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def list_characters(token: str, email: str) -> list[dict]:
    r = requests.get(
        f"{API}/characters",
        headers=_headers(token),
        params={"email": email},
        timeout=60,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"list characters HTTP {r.status_code}: {r.text[:400]}")
    return list((r.json() or {}).get("characters") or [])


def account_emails(cfg: dict) -> list[str]:
    """Primary email first, then extras from emails[] / accounts{}."""
    ordered: list[str] = []
    primary = str(cfg.get("email") or "").strip()
    if primary:
        ordered.append(primary)
    for e in cfg.get("emails") or []:
        e = str(e).strip()
        if e and e not in ordered:
            ordered.append(e)
    for e in (cfg.get("accounts") or {}).keys():
        e = str(e).strip()
        if e and e not in ordered:
            ordered.append(e)
    return ordered


def resolve_character_id(cfg: dict, name: str, email: str | None = None) -> str:
    email = (email or cfg.get("email") or "").strip()
    accounts = cfg.get("accounts") or {}
    if email and isinstance(accounts.get(email), dict):
        chars = (accounts[email].get("characters") or {}) if accounts.get(email) else {}
        cid = chars.get(name)
        if cid and "PASTE_" not in str(cid) and len(str(cid)) > 10:
            return str(cid)
    # fallback: top-level characters map (primary account)
    if not email or email == cfg.get("email"):
        chars = cfg.get("characters") or {}
        cid = chars.get(name)
        if cid and "PASTE_" not in str(cid) and len(str(cid)) > 10:
            return str(cid)
    # auto-resolve by displayName on that email
    listed = list_characters(cfg["api_token"], email or cfg["email"])
    for c in listed:
        if str(c.get("displayName") or "").lower() == name.lower():
            return str(c["character"])
    names = [c.get("displayName") for c in listed]
    raise RuntimeError(
        f"Character {name!r} not found on Flow account {email!r}. Have: {names}. "
        f"Put id into flow_accounts.json accounts.{email}.characters.{name}"
    )


def prompt_for_flow(scene: str, character_name: str) -> str:
    """Keep producer style; bind character via @character_1 marker."""
    text = scene
    text = re.sub(rf"@{re.escape(character_name)}\b", "@character_1", text, flags=re.I)
    for alias in ("Julian", "Marcus", "Nova", "Cole"):
        text = re.sub(rf"@{re.escape(alias)}\b", "@character_1", text, flags=re.I)
    if "@character_1" not in text:
        text = f"@character_1 {text}"
    return text.strip()


def _extract_images(payload: dict) -> list[dict]:
    # Response shapes vary; collect generatedImage dicts
    found: list[dict] = []

    def walk(obj):
        if isinstance(obj, dict):
            if "fifeUrl" in obj or "encodedImage" in obj:
                found.append(obj)
            gi = obj.get("generatedImage")
            if isinstance(gi, dict) and ("fifeUrl" in gi or "encodedImage" in gi):
                found.append(gi)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(payload)
    return found


def download_image(img: dict, timeout: float = 120) -> bytes:
    url = img.get("fifeUrl")
    if url:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
        return r.content
    enc = img.get("encodedImage")
    if enc:
        if isinstance(enc, str) and enc.startswith("data:"):
            enc = enc.split(",", 1)[-1]
        return base64.b64decode(enc)
    raise RuntimeError(f"No fifeUrl/encodedImage in {list(img)[:12]}")


def _generate_image_on_email(
    cfg: dict,
    *,
    email: str,
    prompt: str,
    character_name: str,
    seed: int | None,
    timeout: float,
    aspect_ratio: str | None = None,
) -> bytes:
    token = cfg["api_token"]
    model = cfg.get("model") or "nano-banana-pro"
    aspect = aspect_ratio or cfg.get("aspect_ratio") or "16:9"
    count = int(cfg.get("count") or 1)
    char_id = resolve_character_id(cfg, character_name, email=email)
    flow_prompt = prompt_for_flow(prompt, character_name)

    body: dict = {
        "email": email,
        "prompt": flow_prompt,
        "model": model,
        "aspectRatio": aspect,
        "count": count,
        "character_1": char_id,
    }
    if seed is not None:
        body["seed"] = int(seed)

    r = requests.post(
        f"{API}/images",
        headers=_headers(token),
        json=body,
        timeout=timeout,
    )
    if r.status_code == 429:
        raise RuntimeError(f"RATE_LIMIT 429: {r.text[:400]}")
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:500]}")

    data = r.json()
    job_id = data.get("jobId")
    status = str(data.get("status") or "").lower()
    if job_id and status in ("created", "pending", "running", "processing", ""):
        data = _poll_job(token, job_id, timeout=timeout)

    images = _extract_images(data)
    if not images:
        media = data.get("media") or data.get("result") or []
        if isinstance(media, list):
            for m in media:
                images.extend(_extract_images(m) if isinstance(m, dict) else [])
    if not images:
        raise RuntimeError(f"No image in response: {str(data)[:500]}")
    return download_image(images[0], timeout=min(120, timeout))



def _signal_flow_pause(err: BaseException) -> None:
    try:
        import sys
        from pathlib import Path as _P
        tools = _P(__file__).resolve().parent / "tools"
        if str(tools) not in sys.path:
            sys.path.insert(0, str(tools))
        import flow_budget as _fb
        if _fb.is_quota_error(str(err)):
            root = _P(__file__).resolve().parent
            _fb.pause_from_error(err, source=str(root.name))
            print(f"FLOW PAUSE armed until refill ({root.name})")
    except Exception as _e:
        print(f"flow pause notify failed: {_e}")


def generate_image(
    cfg: dict,
    *,
    prompt: str,
    character_name: str,
    seed: int | None = None,
    timeout: float = 180,
    aspect_ratio: str | None = None,
) -> bytes:
    """Try primary email, then other emails on daily quota / throttle."""
    emails = account_emails(cfg)
    if not emails:
        raise RuntimeError("flow_accounts.json has no email")
    last_err: Exception | None = None
    for i, email in enumerate(emails):
        try:
            if i > 0:
                print(f"Flow failover -> {email}")
            return _generate_image_on_email(
                cfg,
                email=email,
                prompt=prompt,
                character_name=character_name,
                seed=seed,
                timeout=timeout,
                aspect_ratio=aspect_ratio,
            )
        except Exception as e:
            last_err = e
            msg = str(e)
            retryable = (
                "PER_MODEL_DAILY_QUOTA_REACHED" in msg
                or "USER_QUOTA_REACHED" in msg
                or "USER_REQUESTS_THROTTLED" in msg
                or "RATE_LIMIT 429" in msg
            )
            if retryable and i + 1 < len(emails):
                continue
            _signal_flow_pause(e)
            raise
    assert last_err is not None
    _signal_flow_pause(last_err)
    raise last_err


def _poll_job(token: str, job_id: str, timeout: float = 180) -> dict:
    deadline = time.time() + timeout
    jid = quote(job_id, safe="")
    while time.time() < deadline:
        r = requests.get(
            f"{API}/jobs/{jid}",
            headers=_headers(token),
            timeout=60,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"job poll HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        st = str(data.get("status") or "").lower()
        if st in ("completed", "complete", "success", "succeeded", "done"):
            return data
        if st in ("failed", "error", "cancelled"):
            raise RuntimeError(f"Flow job failed: {data}")
        # if images already present, done
        if _extract_images(data):
            return data
        time.sleep(2.5)
    raise RuntimeError(f"Flow job timeout: {job_id}")


def save_accounts_characters(path: Path, cfg: dict, mapping: dict[str, str]) -> None:
    cfg = dict(cfg)
    chars = dict(cfg.get("characters") or {})
    chars.update(mapping)
    cfg["characters"] = chars
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
