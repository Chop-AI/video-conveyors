"""Тик Konveir 6. Сам чинит сайт, туннель и конвейер. Агента зовёт только повторно.

Запускается скрыто раз в 15 минут. Модель не вызывает, пока локальная починка
не провалилась дважды подряд.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "modules"))
import common

CFG = common.load_config()
PY = Path(CFG["python"])
PYW = PY.with_name("pythonw.exe")
PYTHON = PYW if PYW.is_file() else PY
READY = Path(CFG["ready_dir"])
RAW = Path(CFG["raw_audio_dir"])
TRANS = Path(CFG["transcripts_dir"])
REJECTED = TRANS.parent / "transcripts_rejected"
INSTR = Path(CFG["instructions_dir"])
WORK = Path(CFG["work_dir"])
DONE = WORK / "done"
LOGS = Path(CFG["logs_dir"])
STATE_DIR = Path(CFG["sources_state_dir"])
MARKS_PATH = STATE_DIR / "phone_marks.json"
STATUS_PATH = STATE_DIR / "supervisor_status.json"
STATE_PATH = STATE_DIR / "supervisor_state.json"
LOCK_PATH = STATE_DIR / "supervisor.lock"
URL_CANDIDATE = ""
CLOUDFLARED = Path(__file__).resolve().parent / "bin" / "cloudflared.exe"
AGENT_PS1 = Path(os.environ.get("LOCALAPPDATA", "")) / "cursor-agent" / "cursor-agent.ps1"
STOCK_NEED = 2
KEEP_MARKED_MINUTES = 60
FULL_SCAN_WAIT = timedelta(minutes=30)
AGENT_COOLDOWN = timedelta(hours=6)
CREATE_NO_WINDOW = 0x08000000
NEW_GROUP = 0x00000200
BREAKAWAY = 0x01000000
HIDDEN = CREATE_NO_WINDOW | NEW_GROUP
HIDDEN_BREAKAWAY = HIDDEN | BREAKAWAY
MODULES = [
    "module1_sources.py",
    "module2_transcribe.py",
    "module3_analyze.py",
    "module4_assemble.py",
    "module5_ready.py",
]


def now() -> datetime:
    return datetime.now().astimezone()


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def log(line: str) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / "supervisor.log"
    if path.is_file() and path.stat().st_size > 200_000:
        path.write_bytes(path.read_bytes()[-80_000:])
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{now_iso()} {line}\n")


def scrub(text: str) -> str:
    text = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-…", text or "")
    text = re.sub(r"(api[_-]?key['\"]?\s*[:=]\s*)\S+", r"\1…", text, flags=re.I)
    return text.replace("\n", " ")[:240]


def hidden_popen(cmd: list[str], log_path: Path, cwd: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = log_path.open("a", encoding="utf-8", buffering=1)
    handle.write(f"\n===== {now_iso()} =====\n")
    handle.flush()
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for flags in (HIDDEN_BREAKAWAY, HIDDEN):
        try:
            subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=handle,
                stderr=subprocess.STDOUT,
                startupinfo=startup,
                creationflags=flags,
                env=env,
                close_fds=True,
            )
            return
        except OSError:
            continue
    log("не смог запустить скрытый процесс")


def processes() -> list[tuple[int, str, str]] | None:
    script = (
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
        "($_.CommandLine -like '*Konveir 6*' -or $_.CommandLine -like '*8806*' "
        "-or $_.CommandLine -like '*K6SUP*') } | ForEach-Object { "
        "$_.ProcessId.ToString() + \"`t\" + $_.Name + \"`t\" + $_.CommandLine }"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=25, creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        log(f"процессы не прочитались: {exc}")
        return None
    rows = []
    for line in (proc.stdout or "").splitlines():
        pid, _, rest = line.partition("\t")
        name, _, command = rest.partition("\t")
        if pid.isdigit() and command:
            rows.append((int(pid), name, command))
    return rows


def command_has(rows: list[tuple[int, str, str]], *needles: str) -> list[int]:
    found = []
    for pid, _name, command in rows:
        low = command.lower()
        if all(needle.lower() in low for needle in needles):
            found.append(pid)
    return found


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def site_ok() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8806/", timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def story_parts(ready: Path) -> list[dict]:
    """Полный пакет — папка, где уже лежат минимум две готовые части."""
    stories = []
    if not ready.is_dir():
        return stories
    for folder in ready.iterdir():
        if not folder.is_dir():
            continue
        parts = []
        title = ""
        source = ""
        for part in sorted(path for path in folder.iterdir() if path.is_dir()):
            video = part / "final.mp4"
            if not video.is_file() or video.stat().st_size < 1000:
                continue
            meta = read_json(part / "metadata.json")
            title = title or str(meta.get("story_title") or "")
            source = source or str(meta.get("source_transcript") or "")
            parts.append(part.name)
        if len(parts) < 2:
            continue
        stories.append({
            "id": folder.name,
            "title": title or folder.name.replace("_", " "),
            "source": source,
            "keys": [f"{folder.name}/{name}" for name in parts],
        })
    return stories


def mark_state(path: Path) -> tuple[set[str], dict[str, str]]:
    data = read_json(path)
    marked = {str(item) for item in (data.get("marked") or [])}
    since = {str(key): str(value) for key, value in (data.get("since") or {}).items()}
    return marked, since


def save_marks(path: Path, marked: set[str], since: dict[str, str]) -> None:
    since = {key: value for key, value in since.items() if key in marked}
    write_json(path, {"marked": sorted(marked), "since": since})


def unpublished_count(stories: list[dict], marked: set[str]) -> int:
    return sum(1 for story in stories if any(key not in marked for key in story["keys"]))


def packages_ready_to_delete(stories: list[dict], marked: set[str], since: dict[str, str], moment: datetime) -> list[dict]:
    doomed = []
    for story in stories:
        if any(key not in marked for key in story["keys"]):
            continue
        times = [parse_time(since.get(key, "")) for key in story["keys"]]
        if any(item is None for item in times):
            continue
        latest = max(times)
        if moment - latest >= timedelta(minutes=KEEP_MARKED_MINUTES):
            doomed.append(story)
    return doomed


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return path.resolve() != root.resolve()


def delete_package(story: dict, ready: Path, work: Path, raw: Path) -> bool:
    ok = True
    folder = ready / story["id"]
    if folder.exists() and not _inside(folder, ready):
        return False
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError:
            ok = False
    source = story.get("source") or ""
    if source and "/" not in source and "\\" not in source:
        if work.is_dir():
            for part in work.iterdir():
                if part.is_dir() and part.name.startswith(source + "_part"):
                    try:
                        shutil.rmtree(part)
                    except OSError:
                        ok = False
        for suffix in (".wav", ".json"):
            side = raw / f"{source}{suffix}"
            if side.is_file():
                try:
                    side.unlink()
                except OSError:
                    ok = False
    return ok


def stamp_missing(stories: list[dict], marked: set[str], since: dict[str, str]) -> bool:
    changed = False
    for story in stories:
        for key in story["keys"]:
            if key in marked and key not in since:
                since[key] = now_iso()
                changed = True
    return changed


def done_count(stem: str) -> int:
    if not DONE.is_dir():
        return 0
    prefix = f"{stem}_part"
    return sum(1 for path in DONE.iterdir() if path.name.startswith(prefix) and path.suffix == ".done")


def ready_count(stem: str) -> int:
    count = 0
    if not READY.is_dir():
        return 0
    for meta_path in READY.glob("*/*/metadata.json"):
        if not (meta_path.parent / "final.mp4").is_file():
            continue
        if str(read_json(meta_path).get("source_transcript") or "") == stem:
            count += 1
    return count


def pending_stage() -> str:
    """Куда продолжить уже скачанное, не начиная новый поиск."""
    wavs = list(RAW.glob("*.wav")) if RAW.is_dir() else []
    for wav in wavs:
        if (TRANS / f"{wav.stem}.json").is_file() or (REJECTED / f"{wav.stem}.json").is_file():
            continue
        return "module2_transcribe.py"
    if not TRANS.is_dir():
        return ""
    for transcript in TRANS.glob("*.json"):
        if not (INSTR / transcript.name).is_file():
            return "module3_analyze.py"
    if not INSTR.is_dir():
        return ""
    for instruction in INSTR.glob("*.json"):
        planned = len(read_json(instruction).get("parts") or [])
        if planned and done_count(instruction.stem) < planned and ready_count(instruction.stem) < planned:
            return "module4_assemble.py"
    return ""


def pipeline_busy(rows: list[tuple[int, str, str]]) -> bool:
    needles = (
        "module1_sources.py", "module2_transcribe.py", "module3_analyze.py",
        "module4_assemble.py", "module5_ready.py", "--pipeline", "whisper-cli",
    )
    for _pid, _name, command in rows:
        if "Konveir 6" not in command and "whisper-cli" not in command:
            continue
        if any(needle in command for needle in needles):
            return True
    return False


def decided_ids() -> set[str]:
    found: set[str] = set()
    for folder in (TRANS, REJECTED):
        if not folder.is_dir():
            continue
        for path in folder.glob("*.json"):
            match = re.search(r"\[([A-Za-z0-9_-]{6,})\]", path.name)
            if match:
                found.add(match.group(1))
    return found


def release_finished_whisper(rows: list[tuple[int, str, str]]) -> bool:
    """Расшифровка уже решённого ролика не должна держать конвейер."""
    known = decided_ids()
    running = []
    for _pid, _name, command in rows:
        if "whisper-cli" not in command:
            continue
        running.extend(re.findall(r"\[([A-Za-z0-9_-]{6,})\]", command))
    if not running or any(item not in known for item in running):
        return False
    roots = [
        pid for pid, _name, command in rows
        if "--pipeline" in command and "Konveir 6" in command
    ]
    if not roots:
        roots = [pid for pid, _name, command in rows if "whisper-cli" in command]
    for pid in roots:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, creationflags=CREATE_NO_WINDOW,
        )
    log("остановил расшифровку уже решённого ролика")
    return True


def agent_busy(rows: list[tuple[int, str, str]]) -> bool:
    return any("K6SUP" in command for _pid, _name, command in rows)


def key_present() -> bool:
    try:
        return bool(common.secret("JETAPI_API_KEY"))
    except Exception:
        return False


def tools_problem() -> str:
    if not PY.is_file():
        return "Не найден Python конвейера."
    if not Path(CFG["ffmpeg"]).is_file():
        return "Не найден ffmpeg."
    if not Path(CFG["whisper_exe"]).is_file() or not Path(CFG["whisper_model"]).is_file():
        return "Не найден whisper или его модель."
    return ""


def start_site() -> None:
    hidden_popen(
        [str(PYTHON), "-u", str(ROOT / "serve_phone.py")],
        LOGS / "site.log",
        ROOT,
    )


def start_tunnel() -> None:
    hidden_popen(
        [
            str(CLOUDFLARED), "tunnel", "--no-autoupdate", "--protocol", "http2",
            "--retries", "1000", "--metrics", "127.0.0.1:20245",
            "--url", "http://127.0.0.1:8806",
        ],
        LOGS / "cloudflared_phone.log",
        ROOT,
    )


def tunnel_url(state: dict) -> str:
    log_path = LOGS / "cloudflared_phone.log"
    if log_path.is_file():
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-8000:]
        found = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", tail)
        if found:
            state["tunnel_url"] = found[-1]
            return found[-1]
    saved = str(state.get("tunnel_url") or "")
    if saved:
        return saved
    if port_open(20245):
        try:
            with urllib.request.urlopen(URL_CANDIDATE, timeout=8) as resp:
                if resp.status == 200:
                    state["tunnel_url"] = URL_CANDIDATE
                    return URL_CANDIDATE
        except Exception:
            pass
    return ""


def start_pipeline(stage: str) -> None:
    start = MODULES.index(stage) if stage in MODULES else 0
    hidden_popen(
        [str(PYTHON), "-u", str(ROOT / "supervisor.py"), "--pipeline", *MODULES[start:]],
        LOGS / "pipeline.log",
        ROOT,
    )


def call_agent(problem: str) -> str:
    if not AGENT_PS1.is_file():
        return "Сам не починил, а программа агента не найдена. Напиши мне."
    prompt = (
        "Почини только этот проект, папку с supervisor.py. "
        f"Супервизор уже пробовал поднять процесс сам, повторно не вышло. Сбой: {scrub(problem)} "
        "Не печатай secrets.json и ключи. "
        "Не пересобирай ролики с готовыми done-флагами. Не коммить. "
        "Сайт serve_phone.py на 127.0.0.1:8806. Живой cloudflared к порту 8806 не перезапускай."
    )
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    hidden_popen(
        [
            str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(AGENT_PS1), "-p", "-f", "--model", "composer-2.5", prompt,
        ],
        LOGS / "agent.log",
        ROOT,
    )
    log("позвал агента")
    return ""


def killed(rc: object) -> bool:
    """Процесс закрыли вместе с окном или задачей, это не ошибка кода."""
    try:
        code = int(rc)
    except (TypeError, ValueError):
        return False
    return code < 0 or code > 255


def run_module(name: str) -> subprocess.CompletedProcess:
    cmd = [str(PY), "-u", str(ROOT / "modules" / name)]
    for flags in (HIDDEN_BREAKAWAY, HIDDEN):
        try:
            return subprocess.run(
                cmd, cwd=str(ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", creationflags=flags,
            )
        except OSError:
            continue
    return subprocess.run(
        cmd, cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
    )


def run_pipeline(names: list[str]) -> int:
    write_json(STATE_DIR / "pipeline_result.json", {"phase": "running", "started_at": now_iso(), "modules": names})
    for name in names:
        log(f"модуль {name}")
        proc = run_module(name)
        if killed(proc.returncode):
            log(f"модуль {name} прервали (rc={proc.returncode}), запускаю ещё раз")
            time.sleep(3)
            proc = run_module(name)
        tail = scrub((proc.stdout or "") + "\n" + (proc.stderr or ""))
        if proc.returncode != 0:
            write_json(STATE_DIR / "pipeline_result.json", {
                "phase": "done", "ok": False, "module": name, "rc": proc.returncode,
                "killed": killed(proc.returncode), "tail": tail, "at": now_iso(),
            })
            log(f"модуль {name} rc={proc.returncode}")
            return proc.returncode
    write_json(STATE_DIR / "pipeline_result.json", {"phase": "done", "ok": True, "at": now_iso(), "modules": names})
    log("конвейер дошёл до конца")
    return 0


def remember_problem(state: dict, sig: str) -> int:
    if state.get("last_fail_sig") == sig:
        count = int(state.get("fail_count") or 0) + 1
    else:
        count = 1
        state["last_fail_sig"] = sig
    state["fail_count"] = count
    return count


def clear_problem(state: dict) -> None:
    state["fail_count"] = 0
    state["last_fail_sig"] = ""


def tick() -> int:
    if LOCK_PATH.is_file() and time.time() - LOCK_PATH.stat().st_mtime < 600:
        log("тик уже идёт")
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    try:
        return _tick()
    finally:
        LOCK_PATH.unlink(missing_ok=True)


def _tick() -> int:
    state = read_json(STATE_PATH)
    rows = processes()
    if rows is None:
        stories = story_parts(READY)
        marked, _since = mark_state(MARKS_PATH)
        stock = unpublished_count(stories, marked)
        write_json(STATUS_PATH, {
            "at": now_iso(),
            "stable": False,
            "needs_you": "",
            "headline": "Не вижу процессы",
            "detail": f"Невыложенных пакетов: {stock}. Список процессов не прочитался, конвейер не трогаю.",
            "stock": stock,
            "pipeline": "не проверил",
            "site": "работает" if site_ok() else "не работает",
            "tunnel": "не проверил",
            "agent": "",
        })
        write_json(STATE_PATH, state)
        return 0
    stories = story_parts(READY)
    marked, since = mark_state(MARKS_PATH)
    if stamp_missing(stories, marked, since):
        save_marks(MARKS_PATH, marked, since)
    deleted = []
    if not pipeline_busy(rows):
        for story in packages_ready_to_delete(stories, marked, since, now()):
            if delete_package(story, READY, WORK, RAW):
                for key in story["keys"]:
                    marked.discard(key)
                    since.pop(key, None)
                deleted.append(story["title"])
                log(f"удалил пакет {story['id']}")
            else:
                log(f"не удалил пакет {story['id']}")
        if deleted:
            save_marks(MARKS_PATH, marked, since)
            stories = story_parts(READY)
    stock = unpublished_count(stories, marked)
    released = release_finished_whisper(rows)
    if released:
        time.sleep(1)
        fresh_rows = processes()
        if fresh_rows is not None:
            rows = fresh_rows

    actions = []
    if released:
        actions.append("остановил застрявшую расшифровку")
    needs = ""
    site = "работает" if site_ok() else ""
    if not site:
        for pid in command_has(rows, "serve_phone.py"):
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        start_site()
        time.sleep(2)
        site = "поднял" if site_ok() else ""
        if site:
            actions.append("поднял сайт")
        else:
            needs = needs or "Сайт не открывается."
    tunnel_pids = [pid for pid, _name, command in rows if "cloudflared" in command.lower() and "8806" in command]
    tunnel = "работает" if tunnel_pids else ""
    if not tunnel and (not rows or port_open(20245)):
        tunnel = "работает" if port_open(20245) else "не проверил"
    elif not tunnel:
        if CLOUDFLARED.is_file():
            start_tunnel()
            time.sleep(3)
            fresh_rows = processes()
            if fresh_rows is None:
                tunnel = "не проверил"
            else:
                rows = fresh_rows
                tunnel_pids = [pid for pid, _name, command in rows if "cloudflared" in command.lower() and "8806" in command]
                tunnel = "поднял" if tunnel_pids else ""
            if tunnel:
                actions.append("поднял ссылку для телефона")
            else:
                needs = needs or "Ссылка для телефона не поднялась."
        else:
            needs = needs or "Не найден cloudflared."
    url = tunnel_url(state) if tunnel else str(state.get("tunnel_url") or "")

    tool_gap = tools_problem()
    stage = pending_stage()
    busy = pipeline_busy(rows)
    pipeline = "работает" if busy else "не запущен"
    result = read_json(STATE_DIR / "pipeline_result.json")
    result_id = str(result.get("at") or result.get("started_at") or "")
    fresh = bool(result_id) and result_id != state.get("handled_result_at")
    stop_pipeline = False
    if fresh and not busy:
        state["handled_result_at"] = result_id
        failed = result.get("phase") == "running" or (result.get("phase") == "done" and not result.get("ok"))
        interrupted = result.get("phase") == "running" or result.get("killed") or killed(result.get("rc"))
        if failed and interrupted:
            actions.append("конвейер прервался, продолжаю")
        elif failed:
            tail = scrub(str(result.get("tail") or "конвейер остановился"))
            if any(word in tail.lower() for word in ("jetapi", "api_key", "secrets")):
                needs = needs or "Для нового ролика нужен ключ модели. Напиши мне."
            else:
                needs = needs or f"Конвейер остановился: {tail}"
                sig = f"{result.get('module') or 'pipeline'}:{'killed' if killed(result.get('rc')) else result.get('rc')}"
                if remember_problem(state, sig) >= 2:
                    stop_pipeline = True
        elif result.get("ok"):
            clear_problem(state)
    if busy:
        actions.append("конвейер уже считает")
    elif stock < STOCK_NEED and not stop_pipeline:
        if tool_gap:
            needs = needs or tool_gap
        else:
            want_full = not stage
            if want_full and not key_present():
                needs = needs or "Для нового ролика нужен ключ модели. Напиши мне."
            else:
                wait = parse_time(str(state.get("next_full_scan_at") or ""))
                if want_full and wait and now() < wait:
                    pipeline = "жду перед новым поиском"
                else:
                    start_pipeline(stage or "module1_sources.py")
                    pipeline = "пополняю запас"
                    actions.append("запустил конвейер" if want_full else "продолжил сборку")
                    if want_full:
                        state["next_full_scan_at"] = (now() + FULL_SCAN_WAIT).isoformat(timespec="seconds")

    repair = ""
    if site not in ("работает", "поднял"):
        repair = "Сайт не открывается."
    elif tunnel not in ("работает", "поднял", "не проверил"):
        repair = "Ссылка для телефона не поднялась."
    elif stop_pipeline:
        repair = needs
    elif tool_gap and stock < STOCK_NEED:
        repair = tool_gap
    agent = ""
    if repair:
        count = int(state.get("fail_count") or 0)
        if not stop_pipeline:
            count = remember_problem(state, repair)
        if count >= 2:
            cooling = parse_time(str(state.get("agent_cooldown_until") or ""))
            if agent_busy(rows):
                agent = "уже смотрит"
            elif cooling and now() < cooling:
                agent = "уже звал недавно"
            elif "Напиши мне" in repair:
                agent = ""
            else:
                user_note = call_agent(repair)
                if user_note:
                    needs = user_note
                else:
                    agent = "позвал"
                    state["agent_cooldown_until"] = (now() + AGENT_COOLDOWN).isoformat(timespec="seconds")
                    actions.append("позвал агента")
        needs = needs or repair
    elif not needs:
        clear_problem(state)

    tunnel_ok = tunnel in ("работает", "поднял", "не проверил")
    stable = not needs and site in ("работает", "поднял") and tunnel_ok
    if agent:
        headline = "Зову агента"
        stable = False
    elif pipeline in ("пополняю запас", "работает") and stock < STOCK_NEED:
        headline = "Пополняю запас"
        stable = site in ("работает", "поднял") and tunnel_ok
    elif stock < STOCK_NEED:
        headline = "Запас пуст"
        stable = False
    elif needs:
        headline = "Нужно твоё действие" if "Напиши мне" in needs or "не найдена" in needs else "Нестабильно"
    else:
        headline = "Всё стабильно"
    bits = [f"Невыложенных пакетов: {stock}."]
    if url:
        bits.append(f"Ссылка: {url}")
    if deleted:
        bits.append("Удалил опубликованное: " + ", ".join(deleted) + ".")
    if actions:
        bits.append("Сейчас: " + ", ".join(actions) + ".")
    bits.append("Целиком отмеченный пакет удаляю через час.")
    if needs:
        bits.insert(0, needs)
    status = {
        "at": now_iso(),
        "stable": stable,
        "needs_you": needs,
        "headline": headline,
        "detail": " ".join(bits),
        "stock": stock,
        "pipeline": pipeline,
        "site": site or "не работает",
        "tunnel": tunnel or "не работает",
        "agent": agent,
    }
    write_json(STATUS_PATH, status)
    write_json(STATE_PATH, state)
    log(headline + " | " + status["detail"])
    return 0


def self_test() -> int:
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="k6sup_"))
    try:
        ready = root / "ready"
        work = root / "work"
        raw = root / "raw"
        old = ready / "Старый"
        fresh = ready / "Новый"
        half = ready / "Частично"
        for folder, parts in ((old, 2), (fresh, 2), (half, 2)):
            for index in range(1, parts + 1):
                part = folder / f"part0{index}"
                part.mkdir(parents=True)
                (part / "final.mp4").write_bytes(b"x" * 1000)
                (part / "metadata.json").write_text(json.dumps({
                    "story_title": folder.name, "source_transcript": f"src_{folder.name}",
                }), encoding="utf-8")
        (raw).mkdir()
        (raw / "src_Старый.wav").write_bytes(b"wav")
        (work / "src_Старый_part1").mkdir(parents=True)
        (work / "src_Старый_part1" / "final.mp4").write_bytes(b"x" * 1000)
        stories = story_parts(ready)
        assert len(stories) == 3, stories
        marked = {key for story in stories if story["id"] != "Новый" for key in story["keys"]}
        marked.discard("Частично/part02")
        past = (now() - timedelta(hours=2)).isoformat(timespec="seconds")
        recent = now_iso()
        since = {key: past for key in marked}
        since["Частично/part01"] = recent
        doomed = packages_ready_to_delete(stories, marked, since, now())
        assert [item["id"] for item in doomed] == ["Старый"], doomed
        assert delete_package(doomed[0], ready, work, raw)
        assert not (ready / "Старый").exists()
        assert not (raw / "src_Старый.wav").exists()
        assert not (work / "src_Старый_part1").exists()
        left = {item["id"] for item in story_parts(ready)}
        assert left == {"Новый", "Частично"}, left
        marked = {key for key in marked if not key.startswith("Старый/")}
        assert unpublished_count(story_parts(ready), marked) == 2
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("self-test ok")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pipeline", nargs="*", default=None)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.pipeline is not None:
        return run_pipeline(args.pipeline or MODULES)
    return tick()


if __name__ == "__main__":
    raise SystemExit(main())
