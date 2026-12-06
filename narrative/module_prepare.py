#!/usr/bin/env python3
"""Watch scripts_inbox → build TTS/meta into input_work (continuous).

Only complete producer .txt files should be dropped into scripts_inbox.
Incomplete prepare results stay in input_work (not promoted to input).
"""

from __future__ import annotations

import json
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

def _pkg_channel(p: Path) -> str:
    try:
        t = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    import re as _re
    m = _re.search(r"(?im)^CHANNEL\s*:\s*(.+)\s*$", t)
    return m.group(1).strip() if m else ""


def _release_hold(cfg: dict) -> None:
    if _fb is None:
        return
    hold = Path(cfg.get("scripts_hold_daily") or (ROOT / "scripts_hold_daily"))
    inbox = Path(cfg["scripts_inbox"])
    if not hold.is_dir():
        return
    marker = hold / ".held_for_date"
    today = _fb.today_key()
    prev = marker.read_text(encoding="utf-8").strip() if marker.is_file() else ""
    if prev == today:
        return
    for p in list(hold.iterdir()):
        if p.name.startswith("."):
            continue
        if not p.is_file():
            continue
        dest = inbox / p.name
        if dest.exists():
            continue
        p.rename(dest)
        print(f"[budget] released hold -> inbox: {p.name}")
    marker.write_text(today + "\n", encoding="utf-8")


def _defer_pkg(pkg: Path, cfg: dict, reason: str) -> None:
    hold = Path(cfg.get("scripts_hold_daily") or (ROOT / "scripts_hold_daily"))
    hold.mkdir(parents=True, exist_ok=True)
    dest = hold / pkg.name
    if dest.exists():
        dest = hold / f"{pkg.stem}_{pkg.stat().st_mtime_ns}{pkg.suffix}"
    pkg.rename(dest)
    if _fb is not None:
        (hold / ".held_for_date").write_text(_fb.today_key() + "\n", encoding="utf-8")
    print(f"[budget] defer {pkg.name}: {reason} -> {dest}")

PACKAGE_EXTS = {".txt", ".json"}
INTERVAL = 8.0


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def ensure_dirs(cfg: dict) -> None:
    for key in (
        "scripts_inbox",
        "scripts_archive",
        "input_work_dir",
        "input_dir",
        "montage_work_dir",
        "ready_dir",
        "archive_dir",
    ):
        if cfg.get(key):
            Path(cfg[key]).mkdir(parents=True, exist_ok=True)


def list_packages(inbox: Path) -> list[Path]:
    if not inbox.is_dir():
        return []
    return sorted(
        p
        for p in inbox.iterdir()
        if p.is_file()
        and p.suffix.lower() in PACKAGE_EXTS
        and not p.name.lower().startswith("readme")
    )


def run_build(pkg: Path) -> int:
    py = ROOT / "venv" / "Scripts" / "python.exe"
    cmd = [str(py), str(ROOT / "build_project.py"), str(pkg)]
    print(">", " ".join(cmd))
    return subprocess.run(cmd, cwd=str(ROOT)).returncode


def process_once(cfg: dict) -> int:
    inbox = Path(cfg["scripts_inbox"])
    work = Path(cfg["input_work_dir"])
    n = 0
    if _fb is not None:
        _release_hold(cfg)
        active, pdata = _fb.pause_active()
        if active:
            wait = max(30.0, min(600.0, _fb.seconds_until_unpause() or 60.0))
            print(f"[budget] Flow paused — skip prepare, sleep {int(wait)}s ({pdata.get('paused_until')})")
            time.sleep(wait)
            return 0
    pkgs = list_packages(inbox)
    if _ct is not None and pkgs:
        channels = _ct.channels_from_voices(cfg)
        turn_path = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
        pref = _ct.preferred_channel(turn_path, channels)

        def _pkg_ch(p: Path) -> str:
            try:
                t = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""
            import re as _re
            m = _re.search(r"(?im)^CHANNEL\s*:\s*(.+)\s*$", t)
            return m.group(1).strip() if m else ""

        if pref:
            pkgs = _ct.sort_by_preferred(pkgs, _pkg_ch, pref)
            print(f"[turn] prefer channel={pref}")
    for pkg in pkgs:
        try:
            ch = _pkg_channel(pkg)
        except Exception:
            ch = ""
        if _fb is not None and str(cfg.get("image_provider") or "").lower() == "flow":
            skip, reason = _fb.should_skip_new_work(cfg, ROOT, ch)
            if skip:
                _defer_pkg(pkg, cfg, reason)
                continue
        print(f"\n===== PREPARE {pkg.name} =====")
        rc = run_build(pkg)
        if rc != 0:
            print(f"FAIL build rc={rc} — package left in scripts_inbox for retry")
            continue
        # build archives the scenario; find newest folder in input_work
        if not work.is_dir():
            print("FAIL: input_work missing after build")
            continue
        candidates = [p for p in work.iterdir() if p.is_dir()]
        if not candidates:
            print("FAIL: no folder in input_work after build")
            continue
        proj = max(candidates, key=lambda p: p.stat().st_mtime)
        removed = vp.scrub_broken_media(proj)
        if removed:
            print(f"removed broken: {removed}")
        ok, errors = vp.validate_after_prepare(proj)
        if ok:
            print(f"OK prepare stage -> input_work\\{proj.name}")
            if _ct is not None:
                _chs = _ct.channels_from_voices(cfg)
                _tp = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
                _nxt = _ct.advance(_tp, _chs)
                print(f"[turn] next channel={_nxt}")

            print("(generate module will add images, then promote to input\\)")
            n += 1
        else:
            print(f"INCOMPLETE prepare in input_work\\{proj.name}:")
            for e in errors:
                print(f"  - {e}")
            print("Will retry missing pieces on next relevant run / re-drop scenario")
    return n


def main() -> int:
    cfg = load_cfg()
    if not cfg.get("input_work_dir"):
        print("config.json missing input_work_dir", file=sys.stderr)
        return 2
    ensure_dirs(cfg)
    print(f"PREPARE watch | inbox={cfg['scripts_inbox']}")
    print(f"  work={cfg['input_work_dir']} | Ctrl+C to stop")
    try:
        while True:
            process_once(cfg)
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("\nStopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
