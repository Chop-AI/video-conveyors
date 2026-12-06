#!/usr/bin/env python3
"""Watch input_work -> generate images/thumbs -> promote FULL packages to input.

Resume-safe: unfinished / quota stops stay in input_work; next loop continues.
Broken tiny media deleted and regenerated. Only validated full packs enter input\\.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import validate_package as vp

try:
    import sys as _sys
    _TOOLS = Path(__file__).resolve().parent / "tools"
    if str(_TOOLS) not in _sys.path:
        _sys.path.insert(0, str(_TOOLS))
    import channel_turn as _ct
    import flow_budget as _fb
except Exception:
    _ct = None
    _fb = None


ROOT = Path(__file__).resolve().parent
INTERVAL = 10.0
STATE_FILE = ROOT / "generate_state.json"


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"pending": [], "last_title": None}


def save_state(st: dict) -> None:
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ensure_dirs(cfg: dict) -> None:
    for key in ("input_work_dir", "input_dir"):
        Path(cfg[key]).mkdir(parents=True, exist_ok=True)


def unique_dest(path: Path) -> Path:
    if not path.exists():
        return path
    n = 1
    while True:
        cand = path.parent / f"{path.name}_{n}"
        if not cand.exists():
            return cand
        n += 1


def promote_to_input(proj: Path, input_dir: Path) -> Path:
    dest = unique_dest(input_dir / proj.name)
    shutil.move(str(proj), str(dest))
    return dest


def run_generate(title: str) -> int:
    py = ROOT / "venv" / "Scripts" / "python.exe"
    # remote_generate reads from config input_dir — we point it at work via --only
    # and a temporary override: pass project path by putting work as cwd scan.
    # Easiest: call with config that has input_dir = input_work for this process.
    cmd = [
        str(py),
        str(ROOT / "remote_generate.py"),
        "--only",
        title,
    ]
    print(">", " ".join(cmd))
    # Monkey: remote_generate uses cfg input_dir. Patch env by writing sidecar? 
    # Better: pass --config with overridden paths via temp config.
    return subprocess.run(cmd, cwd=str(ROOT)).returncode


def run_generate_in_work(cfg: dict, title: str) -> int:
    """Run remote_generate against input_work_dir by temp config."""
    tmp = ROOT / "_generate_config_tmp.json"
    data = dict(cfg)
    data["input_dir"] = cfg["input_work_dir"]
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    py = ROOT / "venv" / "Scripts" / "python.exe"
    cmd = [
        str(py),
        str(ROOT / "remote_generate.py"),
        "--config",
        str(tmp),
        "--only",
        title,
    ]
    print(">", " ".join(cmd))
    try:
        return subprocess.run(cmd, cwd=str(ROOT)).returncode
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def process_once(cfg: dict, st: dict) -> int:
    work = Path(cfg["input_work_dir"])
    inp = Path(cfg["input_dir"])
    if not work.is_dir():
        return 0
    promoted = 0
    # Prefer last unfinished title first
    projects = [p for p in work.iterdir() if p.is_dir()]
    projects.sort(key=lambda p: p.name.lower())
    last = st.get("last_title")
    if last:
        projects.sort(key=lambda p: (0 if p.name == last else 1, p.name.lower()))
    if _ct is not None:
        channels = _ct.channels_from_voices(cfg)
        turn_path = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
        pref = _ct.preferred_channel(turn_path, channels)
        if pref:
            def _ch(p: Path) -> str:
                return vp.read_channel(p) or ""
            projects = _ct.sort_by_preferred(projects, _ch, pref)
            print(f"[turn] prefer channel={pref}")

    for proj in projects:
        title = proj.name
        removed = vp.scrub_broken_media(proj)
        if removed:
            print(f"[{title}] removed broken: {removed}")

        ok_full, _ = vp.validate_full_package(proj)
        if ok_full:
            dest = promote_to_input(proj, inp)
            print(f"[{title}] FULL -> input\\{dest.name}")
            if _fb is not None and str(cfg.get("image_provider") or "").lower() == "flow":
                _hl, _hs = _fb.package_flags(dest)
                _ch = vp.read_channel(dest) or vp.read_channel(proj)
                _fb.record_package(ROOT, cfg, _ch, has_long=_hl, has_short=_hs, title=title)
                print(f"[budget] recorded {_ch or '?'} long={_hl} short={_hs}")

            st["last_title"] = None
            if title in (st.get("pending") or []):
                st["pending"] = [t for t in st["pending"] if t != title]
            save_state(st)
            promoted += 1
            if _ct is not None:
                _chs = _ct.channels_from_voices(cfg)
                _tp = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
                _nxt = _ct.advance(_tp, _chs)
                print(f"[turn] next channel={_nxt}")

            continue

        ok_prep, prep_err = vp.validate_after_prepare(proj)
        if not ok_prep:
            print(f"[{title}] skip generate (prepare incomplete): {prep_err}")
            continue

        if _fb is not None and str(cfg.get("image_provider") or "").lower() == "flow":
            active, pdata = _fb.pause_active()
            if active:
                wait = max(30.0, min(900.0, _fb.seconds_until_unpause() or 60.0))
                print(f"[budget] Flow paused until {pdata.get('paused_until')} — sleep {int(wait)}s")
                time.sleep(wait)
                return promoted
            ch = vp.read_channel(proj)
            started = any(proj.glob("[0-9]*.jpg")) or (proj / "thumbnail.jpg").is_file()
            skip, reason = _fb.should_skip_new_work(cfg, ROOT, ch)
            if skip and not started:
                print(f"[{title}] skip generate: {reason}")
                continue

        print(f"\n===== GENERATE {title} =====")
        st["last_title"] = title
        if title not in (st.get("pending") or []):
            st.setdefault("pending", []).append(title)
        save_state(st)

        rc = run_generate_in_work(cfg, title)
        removed = vp.scrub_broken_media(proj)
        if removed:
            print(f"[{title}] removed broken after gen: {removed}")
        ok_full, errors = vp.validate_full_package(proj)
        if ok_full:
            dest = promote_to_input(proj, inp)
            print(f"[{title}] FULL -> input\\{dest.name}")
            if _fb is not None and str(cfg.get("image_provider") or "").lower() == "flow":
                _hl, _hs = _fb.package_flags(dest)
                _ch = vp.read_channel(dest) or vp.read_channel(proj)
                _fb.record_package(ROOT, cfg, _ch, has_long=_hl, has_short=_hs, title=title)
                print(f"[budget] recorded {_ch or '?'} long={_hl} short={_hs}")

            st["last_title"] = None
            st["pending"] = [t for t in (st.get("pending") or []) if t != title]
            save_state(st)
            promoted += 1
            if _ct is not None:
                _chs = _ct.channels_from_voices(cfg)
                _tp = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
                _nxt = _ct.advance(_tp, _chs)
                print(f"[turn] next channel={_nxt}")

        else:
            print(f"[{title}] still incomplete (rc={rc}) — stays in input_work:")
            for e in errors:
                print(f"  - {e}")
            print("  next loop will continue unfinished prompts first")
            save_state(st)
            # stop this round after a failure so quota / API cools; keep watching
            break
    return promoted


def main() -> int:
    cfg = load_cfg()
    if not cfg.get("input_work_dir"):
        print("config.json missing input_work_dir", file=sys.stderr)
        return 2
    ensure_dirs(cfg)
    st = load_state()
    print(f"GENERATE watch | work={cfg['input_work_dir']} -> input={cfg['input_dir']}")
    print("  Ctrl+C to stop")
    try:
        while True:
            process_once(cfg, st)
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("\nStopped — state saved", STATE_FILE.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
