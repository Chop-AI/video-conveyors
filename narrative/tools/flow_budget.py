#!/usr/bin/env python3
"""Daily Flow production budget + pause-on-quota for Konveir 1/2/5.

Per Flow channel (default): 1 long + 1 short / day (Europe/Moscow).
When Flow returns daily quota / hard throttle after all account failovers,
pause generate across conveyors until refill (nextRefresh or next midnight MSK).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")
TOOLS = Path(__file__).resolve().parent
PROJECTS = TOOLS.parent
GLOBAL_PAUSE = PROJECTS / "flow_pause.json"

QUOTA_MARKERS = (
    "PER_MODEL_DAILY_QUOTA_REACHED",
    "USER_QUOTA_REACHED",
    "QUOTA_EXCEEDED",
    "RATE_LIMIT 429",
    "USER_REQUESTS_THROTTLED",
)


def _now() -> datetime:
    return datetime.now(MSK)


def today_key() -> str:
    return _now().strftime("%Y-%m-%d")


def budget_cfg(cfg: dict) -> dict:
    b = dict(cfg.get("flow_daily_budget") or {})
    b.setdefault("enabled", True)
    b.setdefault("long_per_channel", 1)
    b.setdefault("short_per_channel", 1)
    return b


def state_path(root: Path, cfg: dict | None = None) -> Path:
    if cfg and cfg.get("flow_budget_file"):
        return Path(cfg["flow_budget_file"])
    return root / "flow_budget_state.json"


def _load(path: Path) -> dict:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _roll_day(st: dict) -> dict:
    if st.get("date") != today_key():
        return {
            "date": today_key(),
            "channels": {},
            "updated_at": _now().isoformat(timespec="seconds"),
        }
    st.setdefault("channels", {})
    return st


def load_state(root: Path, cfg: dict | None = None) -> dict:
    path = state_path(root, cfg)
    return _roll_day(_load(path))


def save_state(root: Path, st: dict, cfg: dict | None = None) -> None:
    st["updated_at"] = _now().isoformat(timespec="seconds")
    st["date"] = today_key()
    _save(state_path(root, cfg), st)


def channel_counts(st: dict, channel: str) -> dict[str, int]:
    ch = (st.get("channels") or {}).get(channel) or {}
    return {
        "long": int(ch.get("long") or 0),
        "short": int(ch.get("short") or 0),
    }


def channel_done(cfg: dict, st: dict, channel: str) -> bool:
    b = budget_cfg(cfg)
    if not b.get("enabled"):
        return False
    if not channel:
        return False
    c = channel_counts(st, channel)
    return c["long"] >= int(b["long_per_channel"]) and c["short"] >= int(b["short_per_channel"])


def remaining(cfg: dict, st: dict, channel: str) -> dict[str, int]:
    b = budget_cfg(cfg)
    c = channel_counts(st, channel)
    return {
        "long": max(0, int(b["long_per_channel"]) - c["long"]),
        "short": max(0, int(b["short_per_channel"]) - c["short"]),
    }


def record_package(
    root: Path,
    cfg: dict,
    channel: str,
    *,
    has_long: bool,
    has_short: bool,
    title: str | None = None,
) -> dict:
    """Increment daily counters after a full package is produced (images done)."""
    st = load_state(root, cfg)
    if not channel:
        return st
    ch = dict((st.get("channels") or {}).get(channel) or {})
    done = list(ch.get("titles") or [])
    if title and title in done:
        return st  # already counted this package today
    if has_long:
        ch["long"] = int(ch.get("long") or 0) + 1
    if has_short:
        ch["short"] = int(ch.get("short") or 0) + 1
    if title:
        done.append(title)
        ch["titles"] = done[-40:]
    st.setdefault("channels", {})[channel] = ch
    save_state(root, st, cfg)
    return st


def package_flags(proj: Path) -> tuple[bool, bool]:
    """(has_long, has_short) heuristics for a project folder."""
    has_short = (proj / "shorts_plan.json").is_file()
    # long-form: scene prompts / project.json / non-shorts audio
    has_long = (
        (proj / "project.json").is_file()
        or (proj / "prompts_for_flow.txt").is_file()
        or any(proj.glob("[0-9]*.mp3"))
        or any(proj.glob("[0-9]*.jpg"))
    )
    if not has_long and not has_short:
        has_long = True
    return has_long, has_short


def is_quota_error(msg: str) -> bool:
    u = msg.upper()
    return any(m in msg or m in u for m in QUOTA_MARKERS)


def parse_next_refresh(msg: str) -> datetime | None:
    """Best-effort parse nextRefresh from error payload."""
    # ISO in JSON
    m = re.search(
        r"nextRefresh[\"']?\s*[:=]\s*[\"']([^\"']+)[\"']",
        msg,
        re.I,
    )
    if m:
        raw = m.group(1).strip()
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt.astimezone(MSK)
        except Exception:
            pass
    return None


def next_midnight_msk() -> datetime:
    n = _now()
    return (n + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)


def set_global_pause(
    *,
    reason: str,
    until: datetime | None = None,
    source: str = "",
) -> dict:
    until = until or next_midnight_msk()
    if until.tzinfo is None:
        until = until.replace(tzinfo=MSK)
    data = {
        "paused_until": until.astimezone(MSK).isoformat(timespec="seconds"),
        "reason": reason[:500],
        "source": source,
        "updated_at": _now().isoformat(timespec="seconds"),
    }
    _save(GLOBAL_PAUSE, data)
    return data


def clear_global_pause() -> None:
    if GLOBAL_PAUSE.is_file():
        try:
            GLOBAL_PAUSE.unlink()
        except OSError:
            pass


def global_pause_until() -> datetime | None:
    data = _load(GLOBAL_PAUSE)
    raw = data.get("paused_until")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=MSK)
        return dt.astimezone(MSK)
    except Exception:
        return None


def pause_active() -> tuple[bool, dict]:
    data = _load(GLOBAL_PAUSE) if GLOBAL_PAUSE.is_file() else {}
    until = global_pause_until()
    if until is None:
        return False, data
    if _now() >= until:
        clear_global_pause()
        return False, {}
    return True, data


def seconds_until_unpause() -> float:
    active, _ = pause_active()
    if not active:
        return 0.0
    until = global_pause_until()
    if until is None:
        return 0.0
    return max(0.0, (until - _now()).total_seconds())


def pause_from_error(err: BaseException | str, *, source: str = "") -> dict:
    msg = str(err)
    until = parse_next_refresh(msg) or next_midnight_msk()
    # throttle: shorter pause (15 min) unless daily quota
    if "USER_REQUESTS_THROTTLED" in msg and "QUOTA" not in msg.upper():
        until = _now() + timedelta(minutes=15)
    elif "RATE_LIMIT 429" in msg and "QUOTA" not in msg.upper():
        until = _now() + timedelta(minutes=20)
    return set_global_pause(reason=msg, until=until, source=source)


def should_skip_new_work(cfg: dict, root: Path, channel: str) -> tuple[bool, str]:
    """Whether to skip starting a NEW package for this channel."""
    if str(cfg.get("image_provider") or "").lower() != "flow":
        return False, ""
    b = budget_cfg(cfg)
    if not b.get("enabled"):
        return False, ""
    active, pdata = pause_active()
    if active:
        return True, f"Flow paused until {pdata.get('paused_until')}: {pdata.get('reason', '')[:120]}"
    st = load_state(root, cfg)
    if channel_done(cfg, st, channel):
        rem = remaining(cfg, st, channel)
        return True, f"daily budget done for {channel} (long/short remaining {rem})"
    return False, ""


def summary(root: Path, cfg: dict) -> dict[str, Any]:
    st = load_state(root, cfg)
    b = budget_cfg(cfg)
    active, pdata = pause_active()
    return {
        "date": st.get("date"),
        "budget": b,
        "channels": st.get("channels") or {},
        "flow_paused": active,
        "pause": pdata if active else None,
    }
