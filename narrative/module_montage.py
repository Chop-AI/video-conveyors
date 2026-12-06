#!/usr/bin/env python3
"""Watch input\\ → montage_work → Ready_Videos\\<CHANNEL>\\ (continuous).

Only FULL validated packages leave input. Failed renders stay in montage_work;
broken finals deleted. Nothing incomplete enters Ready.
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
except Exception:
    _ct = None


ROOT = Path(__file__).resolve().parent
INTERVAL = 10.0


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def ensure_dirs(cfg: dict) -> None:
    for key in ("input_dir", "montage_work_dir", "ready_dir", "archive_dir", "bgm_dir"):
        if cfg.get(key):
            Path(cfg[key]).mkdir(parents=True, exist_ok=True)
    # channel subdirs created on demand


def unique_dest(path: Path) -> Path:
    if not path.exists():
        return path
    n = 1
    while True:
        cand = path.parent / f"{path.name}_{n}"
        if not cand.exists():
            return cand
        n += 1


def run_batch(cfg: dict, title: str) -> int:
    """batch_editor with input=montage_work, ready=Ready_Videos."""
    tmp = ROOT / "_montage_config_tmp.json"
    data = dict(cfg)
    data["input_dir"] = cfg["montage_work_dir"]
    data["ready_dir"] = cfg["ready_dir"]
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    py = ROOT / "venv" / "Scripts" / "python.exe"
    cmd = [str(py), str(ROOT / "batch_editor.py"), "--config", str(tmp), "--only", title]
    print(">", " ".join(cmd))
    try:
        return subprocess.run(cmd, cwd=str(ROOT)).returncode
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def process_once(cfg: dict) -> int:
    inp = Path(cfg["input_dir"])
    work = Path(cfg["montage_work_dir"])
    ready_root = Path(cfg["ready_dir"])
    done = 0

    # Resume unfinished montage_work first
    queue: list[Path] = []
    if work.is_dir():
        queue.extend(sorted(p for p in work.iterdir() if p.is_dir()))
    if inp.is_dir():
        for p in sorted(inp.iterdir(), key=lambda x: x.name.lower()):
            if p.is_dir() and not (work / p.name).is_dir():
                queue.append(p)

    if _ct is not None and queue:
        channels = _ct.channels_from_voices(cfg)
        turn_path = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
        pref = _ct.preferred_channel(turn_path, channels)
        if pref:
            def _ch(p: Path) -> str:
                return vp.read_channel(p) or ""
            queue = _ct.sort_by_preferred(queue, _ch, pref)
            print(f"[turn] prefer channel={pref}")

    for src in queue:
        title = src.name
        # If still in input, validate then move to montage_work
        if src.parent.resolve() == inp.resolve():
            removed = vp.scrub_broken_media(src)
            if removed:
                print(f"[{title}] removed broken: {removed}")
            ok, errors = vp.validate_full_package(src)
            if not ok:
                print(f"[{title}] not ready for montage — left in input\\:")
                for e in errors:
                    print(f"  - {e}")
                continue
            dest = work / title
            if dest.exists():
                dest = unique_dest(dest)
            print(f"[{title}] input → montage_work")
            shutil.move(str(src), str(dest))
            src = dest

        removed = vp.scrub_broken_media(src)
        if removed:
            print(f"[{title}] removed broken: {removed}")
        ok, errors = vp.validate_full_package(src)
        if not ok:
            print(f"[{title}] montage_work incomplete: {errors}")
            continue

        channel = vp.read_channel(src) or "_unknown"
        expect_shorts = (src / "shorts_plan.json").is_file()
        ready_proj = ready_root / channel / title

        print(f"\n===== MONTAGE {title} → Ready_Videos\\{channel}\\ =====")
        rc = run_batch(cfg, title)
        # batch_editor may archive from montage_work — locate Ready
        if not ready_proj.is_dir():
            # try find by title under any channel
            found = None
            if ready_root.is_dir():
                for ch_dir in ready_root.iterdir():
                    cand = ch_dir / title
                    if cand.is_dir():
                        found = cand
                        break
            if found:
                ready_proj = found

        ok_out, out_err = vp.validate_ready_output(
            ready_proj, expect_shorts=expect_shorts
        )
        if rc == 0 and ok_out:
            print(f"[{title}] OK Ready_Videos\\{ready_proj.parent.name}\\{title}")
            # leftover montage_work folder
            if src.is_dir():
                arch = Path(cfg["archive_dir"])
                arch.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(src), str(unique_dest(arch / title)))
                except Exception:
                    shutil.rmtree(src, ignore_errors=True)
            done += 1
            if _ct is not None:
                _chs = _ct.channels_from_voices(cfg)
                _tp = Path(cfg.get("channel_turn_file") or (ROOT / "channel_turn.json"))
                _nxt = _ct.advance(_tp, _chs)
                print(f"[turn] next channel={_nxt}")

        else:
            print(f"[{title}] MONTAGE FAIL rc={rc} — not promoting to Ready")
            for e in out_err:
                print(f"  - {e}")
            # wipe broken final if any
            if ready_proj.is_dir():
                fin = ready_proj / "final.mp4"
                if fin.is_file() and fin.stat().st_size < 100_000:
                    fin.unlink(missing_ok=True)
                # if Ready incomplete, remove Ready folder so we don't keep junk
                still_ok, _ = vp.validate_ready_output(
                    ready_proj, expect_shorts=expect_shorts
                )
                if not still_ok:
                    shutil.rmtree(ready_proj, ignore_errors=True)
            print(f"[{title}] stays in montage_work for retry")
    return done


def main() -> int:
    cfg = load_cfg()
    for key in ("input_dir", "montage_work_dir", "ready_dir"):
        if not cfg.get(key):
            print(f"config missing {key}", file=sys.stderr)
            return 2
    ensure_dirs(cfg)
    print(
        f"MONTAGE watch | input={cfg['input_dir']} → "
        f"work={cfg['montage_work_dir']} → Ready_Videos\\<CHANNEL>\\"
    )
    print("  Ctrl+C to stop")
    try:
        while True:
            process_once(cfg)
            time.sleep(INTERVAL)
    except KeyboardInterrupt:
        print("\nStopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
