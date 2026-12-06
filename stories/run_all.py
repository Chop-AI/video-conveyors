"""Запустить весь цикл Konveir 6 последовательно (минимальная нагрузка).

Модули выполняются строго один за другим; тяжёлых параллельных процессов нет.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG_PY = ROOT / "config.json"
PY = None

import json
_cfg = json.loads(CFG_PY.read_text(encoding="utf-8"))
PY = _cfg.get("python") or sys.executable

MODULES = [
    "module1_sources.py",
    "module2_transcribe.py",
    "module3_analyze.py",
    "module4_assemble.py",
    "module5_ready.py",
    "module6_telegram.py",
]


def main() -> int:
    for mod in MODULES:
        script = ROOT / "modules" / mod
        print(f"\n===== {mod} =====", flush=True)
        rc = subprocess.call([PY, str(script)], cwd=str(ROOT))
        print(f"----- {mod} rc={rc} -----", flush=True)
        if rc != 0:
            print(f"Остановлено на {mod} (rc={rc}). Чините и перезапустите.", flush=True)
            return rc
    print("\nВсе модули выполнены.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
