"""Общие утилиты Konveir 6: конфиг, пути, логирование, вызов ffmpeg/yt-dlp.

Минимальная нагрузка: ничего тяжёлого не импортируем, всё лениво.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config.json"

# Позволяет другим модулям импортировать config.py из этой папки
if str(ROOT / "modules") not in sys.path:
    sys.path.insert(0, str(ROOT / "modules"))


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def ensure_dirs(cfg: dict) -> None:
    for key in (
        "raw_audio_dir", "raw_backgrounds_dir", "transcripts_dir",
        "instructions_dir", "work_dir", "ready_dir", "archive_dir",
        "logs_dir", "sources_state_dir", "models_dir", "bin_dir",
    ):
        p = cfg.get(key)
        if p:
            Path(p).mkdir(parents=True, exist_ok=True)


def setup_logger(name: str, cfg: dict | None = None) -> logging.Logger:
    cfg = cfg or load_config()
    log_dir = Path(cfg.get("logs_dir") or (ROOT / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    fh = logging.FileHandler(log_dir / f"{name}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def ffmpeg_path(cfg: dict) -> str:
    return cfg.get("ffmpeg") or "ffmpeg"


def ffprobe_path(cfg: dict) -> str:
    return cfg.get("ffprobe") or "ffprobe"


def run(cmd: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    """Запустить процесс без окна, вернуть CompletedProcess с текстовым выводом."""
    flags = 0x08000000 if sys.platform == "win32" else 0
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace", creationflags=flags,
    )


def api_key(cfg: dict) -> str | None:
    """JetAPI ключ: secrets.json → прямой api_key в config.json → переменная окружения."""
    env_name = (cfg.get("jetapi") or {}).get("api_key_env", "JETAPI_API_KEY")
    # 1) прямой ключ в config.json (если кто-то положил)
    direct = (cfg.get("jetapi") or {}).get("api_key")
    if direct:
        return direct
    # 2) secrets.json
    secrets_path = ROOT / "secrets.json"
    if secrets_path.is_file():
        try:
            data = json.loads(secrets_path.read_text(encoding="utf-8"))
            key = data.get(env_name) or data.get("api_key") or data.get("jetapi_api_key")
            if key:
                return key
        except Exception:
            pass
    # 3) переменная окружения
    return os.environ.get(env_name) or None


def _secrets() -> dict:
    path = ROOT / "secrets.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def secret(name: str) -> str:
    """Значение из secrets.json. Само значение не логировать."""
    value = _secrets().get(name)
    return str(value).strip() if value else ""


def save_secret(name: str, value: str) -> None:
    """Дописать одно поле в secrets.json, не затирая остальные ключи."""
    path = ROOT / "secrets.json"
    data = _secrets()
    data[name] = value
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def jet_chat(
    cfg: dict,
    system: str,
    user: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> str:
    """Один вызов JetAPI. Ключ не логируется."""
    import time
    import requests

    key = api_key(cfg)
    if not key:
        raise RuntimeError("JETAPI_API_KEY не задан")
    jet = cfg["jetapi"]
    url = jet["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    body = {
        "model": jet["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": jet.get("temperature", 0.2) if temperature is None else temperature,
        "max_tokens": int(max_tokens or jet.get("max_tokens") or 2000),
    }
    effort = jet.get("reasoning_effort")
    if effort:
        body["reasoning_effort"] = effort
    retries = int(jet.get("max_retries", 3))
    timeout = int(jet.get("timeout_sec", 120))
    last_err = "нет ответа"
    for attempt in range(retries):
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=timeout)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}: {resp.text[:180]}"
            else:
                data = resp.json()
                choices = data.get("choices") or []
                msg = (choices[0].get("message") if choices else {}) or {}
                content = (msg.get("content") or "").strip()
                if content:
                    return content
                last_err = "пустой content"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"JetAPI: {last_err}")


def as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "да"}
    return bool(value)


def parse_model_json(text: str):
    """Достать JSON-объект или массив из ответа модели."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]
        if t.endswith("```"):
            t = t[:-3]
        t = t.strip()
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("в ответе модели нет JSON")
    opener = t[start]
    closer = "}" if opener == "{" else "]"
    depth = 0
    for i in range(start, len(t)):
        if t[i] == opener:
            depth += 1
        elif t[i] == closer:
            depth -= 1
            if depth == 0:
                return json.loads(t[start:i + 1])
    raise ValueError("не удалось распарсить JSON модели")


def slugify(text: str, maxlen: int = 80) -> str:
    """Безопасное имя файла/папки из заголовка."""
    import re
    s = re.sub(r"[^\w\- ]+", "", text, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.replace(" ", "_")
    return s[:maxlen] or "untitled"
