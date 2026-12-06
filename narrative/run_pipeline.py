#!/usr/bin/env python3
"""One-shot PC pipeline for Konveir 2.

Modules (in order):
  1) ensure shared hosting_server (+ optional collect --watch)
  2) build_project.py          scripts_inbox -> input/ + TTS
  3) remote_generate.py        Flow images for projects missing jpgs
  4) publish_job.py --all      input -> hosting inbox
  5) collect_ready.py once     outbox -> Ready_Videos

Notebook montage is async: keep notebook inbox-watcher running.
This script does NOT block forever waiting for mp4.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECTS = ROOT.parent
PY = ROOT / "venv" / "Scripts" / "python.exe"
CONFIG = ROOT / "config.json"
SHARED_HOSTING = PROJECTS / "hosting_server.py"


def load_cfg() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def run_mod(name: str, args: list[str], *, check: bool = True) -> int:
    cmd = [str(PY), str(ROOT / name), *args]
    print(f"\n===== MODULE: {name} {' '.join(args)} =====")
    print(">", " ".join(cmd))
    p = subprocess.run(cmd, cwd=str(ROOT))
    if check and p.returncode != 0:
        print(f"FAIL {name} exit={p.returncode}", file=sys.stderr)
        print("RESULT: FAIL")
        raise SystemExit(p.returncode)
    return p.returncode


def health_payload(url: str, timeout: float = 2.0) -> dict | None:
    try:
        with urllib.request.urlopen(url + "/health", timeout=timeout) as r:
            if r.status != 200:
                return None
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def shared_hosting_ok(url: str) -> bool:
    data = health_payload(url)
    if not data or not data.get("ok"):
        return False
    return isinstance(data.get("conveyors"), dict)


def ensure_hosting() -> None:
    cfg = load_cfg()
    h = cfg.get("hosting") or {}
    port = int(h.get("port", 8766))
    url = f"http://127.0.0.1:{port}"
    if shared_hosting_ok(url):
        print(f"Shared hosting already up: {url}")
        return
    data = health_payload(url)
    if data and data.get("ok") and "conveyors" not in data:
        print(
            f"WARNING: old single-conveyor hosting on :{port}. "
            "Close that window and restart the shared hosting server.",
            file=sys.stderr,
        )
    print("Starting shared hosting_server.py in background...")
    if not SHARED_HOSTING.is_file():
        raise SystemExit(f"Missing {SHARED_HOSTING}")
    subprocess.Popen(
        [sys.executable, str(SHARED_HOSTING)],
        cwd=str(PROJECTS),
        creationflags=subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0,
    )
    for _ in range(40):
        time.sleep(0.5)
        if shared_hosting_ok(url):
            print(f"Shared hosting OK: {url}")
            return
    raise SystemExit(f"Shared hosting failed to start on :{port}")


def ensure_collect_watch() -> None:
    print("Starting collect_ready --watch in background console...")
    subprocess.Popen(
        [str(PY), str(ROOT / "collect_ready.py"), "--watch", "--interval", "10"],
        cwd=str(ROOT),
        creationflags=subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0,
    )


def _has_thumbnail(proj: Path) -> bool:
    for name in ("thumbnail.jpg", "thumbnail.jpeg", "thumbnail.png", "thumb.jpg"):
        p = proj / name
        if p.is_file() and p.stat().st_size > 1000:
            return True
    for p in proj.iterdir():
        if (
            p.is_file()
            and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
            and p.stem.lower().startswith("thumbnail")
            and p.stat().st_size > 1000
        ):
            return True
    return False


def projects_needing_images() -> list[str]:
    cfg = load_cfg()
    input_dir = Path(cfg["input_dir"])
    need: list[str] = []
    if not input_dir.is_dir():
        return need
    for proj in sorted(p for p in input_dir.iterdir() if p.is_dir()):
        jpgs = list(proj.glob("*.jpg")) + list(proj.glob("*.jpeg")) + list(proj.glob("*.png"))
        mp3s = [p for p in proj.glob("*.mp3") if not p.name.startswith("shorts_")]
        missing_thumb = not _has_thumbnail(proj)
        if mp3s and not jpgs:
            need.append(proj.name)
        elif mp3s:
            ids = set()
            for a in mp3s:
                stem = a.stem
                if stem.isdigit():
                    ids.add(int(stem))
            missing = False
            for i in ids:
                if not any(
                    (proj / f"{i}{ext}").is_file()
                    for ext in (".jpg", ".jpeg", ".png", ".webp")
                ):
                    missing = True
                    break
            if missing or missing_thumb:
                need.append(proj.name)
        elif missing_thumb and jpgs:
            need.append(proj.name)
    return need


def inbox_has_packages() -> bool:
    cfg = load_cfg()
    inbox = Path(cfg.get("scripts_inbox") or (ROOT / "scripts_inbox"))
    if not inbox.is_dir():
        return False
    return any(
        p.is_file() and p.suffix.lower() in {".txt", ".json"} for p in inbox.iterdir()
    )


def input_has_projects() -> bool:
    cfg = load_cfg()
    input_dir = Path(cfg["input_dir"])
    if not input_dir.is_dir():
        return False
    return any(p.is_dir() for p in input_dir.iterdir())


def main() -> int:
    if not PY.is_file():
        print(f"Missing venv python: {PY}", file=sys.stderr)
        print("RESULT: FAIL")
        return 2

    print("Konveir 2 run_pipeline")
    ensure_hosting()
    ensure_collect_watch()

    had_work = inbox_has_packages() or input_has_projects()

    run_mod("build_project.py", [], check=False)

    need = projects_needing_images()
    if need:
        print("Projects needing images:", need)
        for title in need:
            run_mod("remote_generate.py", ["--only", title])
    else:
        print("No projects need image generation (or input empty).")

    # --archive is default: moves input/<title> -> archive/ after publish
    pub_rc = run_mod("publish_job.py", ["--all"], check=False)
    run_mod("collect_ready.py", [], check=False)

    if not had_work and not need:
        print("\nNothing new in scripts_inbox; input empty or already handled.")
        # still OK if publish ran on existing input
        if not input_has_projects():
            print("RESULT: SKIP")
            return 0

    print(
        "\nPC side done. If notebook inbox-watcher is running, "
        "Ready_Videos will fill when montage finishes.\n"
        "Keep hosting + collect windows open."
    )
    print("RESULT: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
