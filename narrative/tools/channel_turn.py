"""Round-robin between a conveyor's two channels."""
from __future__ import annotations

import json
from pathlib import Path


def load_index(state_path: Path, n: int) -> int:
    if n <= 0:
        return 0
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return int(data.get("next_index", 0)) % n
    except Exception:
        return 0


def save_index(state_path: Path, idx: int) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"next_index": int(idx)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def channels_from_voices(cfg: dict) -> list[str]:
    voices = cfg.get("voices") or {}
    return list(voices.keys())


def preferred_channel(state_path: Path, channels: list[str]) -> str | None:
    if not channels:
        return None
    return channels[load_index(state_path, len(channels))]


def advance(state_path: Path, channels: list[str]) -> str | None:
    """Move to the other channel; return the new preferred name."""
    if not channels:
        return None
    nxt = (load_index(state_path, len(channels)) + 1) % len(channels)
    save_index(state_path, nxt)
    return channels[nxt]


def sort_by_preferred(
    items: list,
    channel_of,
    preferred: str | None,
) -> list:
    """Stable: preferred channel first, then others."""
    if not preferred:
        return list(items)

    def key(item):
        ch = channel_of(item) or ""
        return (0 if ch == preferred else 1, ch.lower(), str(item))

    return sorted(items, key=key)
