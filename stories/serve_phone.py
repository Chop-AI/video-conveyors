"""Сайт готовых роликов: карточки, скачивание оригиналов, отметки, состояние конвейера."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent / "modules"))
import common

CFG = common.load_config()
READY = Path(CFG["ready_dir"])
RAW = Path(CFG["raw_audio_dir"])
TRANS = Path(CFG["transcripts_dir"])
REJECTED = TRANS.parent / "transcripts_rejected"
INSTR = Path(CFG["instructions_dir"])
LOGS = Path(CFG["logs_dir"])
MARKS_PATH = Path(CFG["sources_state_dir"]) / "phone_marks.json"
STATUS_PATH = Path(CFG["sources_state_dir"]) / "supervisor_status.json"
DONE = Path(__file__).resolve().parent / "work" / "done"
HOST = "127.0.0.1"
PORT = 8806
LOCK = threading.Lock()

PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ролики</title>
<style>
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; background: #101114; color: #f3f4f6; font: 17px/1.4 "Segoe UI", sans-serif; }
main { max-width: 720px; margin: 0 auto; padding: 18px 14px 92px; }
h1 { font-size: 22px; margin: 0 0 4px; }
.lead { color: #a1a6b0; margin: 0 0 16px; }
.sup { border-radius: 14px; padding: 12px 14px; margin: 0 0 14px; background: #1a241c; }
.sup.warn { background: #3a2a1c; }
.sup.bad { background: #3a2428; }
.sup b { display: block; }
.sup p { margin: 4px 0 0; color: #d7dbe3; }
.card { background: #181b22; border: 1px solid #2a2e38; border-radius: 16px; margin: 0 0 12px; overflow: hidden; }
.head { display: flex; align-items: stretch; gap: 4px; }
.open { flex: 1; text-align: left; background: transparent; color: inherit; border: 0; padding: 14px 12px 14px 4px; }
.open strong { display: block; font-size: 17px; }
.open span { color: #9aa1ad; font-size: 14px; }
.parts { display: none; border-top: 1px solid #2a2e38; padding: 8px; }
.card.on .parts { display: block; }
.part { padding: 12px; border-radius: 12px; }
.part + .part { margin-top: 6px; background: #12141a; }
.part-top { display: flex; align-items: center; gap: 8px; }
.part-top .label { flex: 1; font-weight: 650; }
.dl { background: #e8eefc; color: #111; text-decoration: none; border-radius: 10px; padding: 8px 12px; font-weight: 650; white-space: nowrap; }
.title { margin: 8px 0 0 40px; color: #d5d8e0; }
.tags { margin: 4px 0 0 40px; color: #8e96a3; font-size: 14px; }
.copy { margin: 8px 0 0 40px; background: transparent; color: #c9d4ee; border: 1px solid #3a4150; border-radius: 9px; padding: 6px 10px; }
.check { width: 44px; display: grid; place-items: center; }
.check input { width: 22px; height: 22px; accent-color: #3dd68c; }
.nav { position: fixed; left: 0; right: 0; bottom: 0; display: flex; gap: 8px; padding: 10px 14px calc(10px + env(safe-area-inset-bottom)); background: #101114ee; border-top: 1px solid #2a2e38; }
.nav button { flex: 1; border: 0; border-radius: 12px; padding: 12px; background: #1c2028; color: #d7dbe3; font-weight: 650; }
.nav button.active { background: #e8eefc; color: #111; }
.view { display: none; }
.view.active { display: block; }
.job { background: #243024; color: #d7f5df; border-radius: 12px; padding: 12px 14px; margin: 0 0 12px; }
.row { background: #181b22; border-radius: 14px; padding: 12px 14px; margin: 0 0 10px; }
.row b { display: block; }
.row p { margin: 6px 0 0; color: #b7bec8; }
.pill { display: inline-block; margin: 8px 6px 0 0; padding: 3px 8px; border-radius: 999px; background: #262b36; color: #d5dbe6; font-size: 13px; }
.pill.bad { background: #3a2428; color: #ffc1c8; }
.pill.good { background: #1d3328; color: #b6f0cc; }
.logs { margin-top: 18px; }
.logs p { color: #9aa1ad; font-size: 14px; margin: 0 0 8px; }
.refresh { margin-top: 8px; background: transparent; color: #c9d4ee; border: 1px solid #3a4150; border-radius: 10px; padding: 8px 12px; }
</style>
</head>
<body>
<main>
<div id="sup"></div>
<section id="library" class="view active">
  <h1>Ролики</h1>
  <p class="lead">Один ролик — одна карточка. Скачивается оригинал, без сжатия.</p>
  <div id="cards"></div>
</section>
<section id="status" class="view">
  <h1>Конвейер</h1>
  <p class="lead">Где сейчас каждый ролик.</p>
  <div id="state"></div>
  <button class="refresh" id="reload" type="button">Обновить</button>
</section>
</main>
<nav class="nav">
  <button type="button" data-view="library" class="active">Ролики</button>
  <button type="button" data-view="status">Конвейер</button>
</nav>
<script>
const cards = document.getElementById("cards");
const state = document.getElementById("state");

function esc(text) {
  return String(text || "").replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
}

function renderLibrary(data) {
  cards.innerHTML = data.stories.map(story => {
    const done = story.parts.filter(part => part.marked).length;
    const parts = story.parts.map(part => `
      <div class="part">
        <div class="part-top">
          <label class="check"><input type="checkbox" data-scope="part" data-story="${esc(story.id)}" data-part="${esc(part.id)}" ${part.marked ? "checked" : ""}></label>
          <div class="label">${esc(part.label)} · ${part.mb} МБ</div>
          <a class="dl" href="${esc(part.href)}">Скачать</a>
        </div>
        <div class="title">${esc(part.publish_title)}</div>
        <div class="tags">${esc(part.tags)}</div>
        <button class="copy" type="button" data-copy="${encodeURIComponent(part.publish_text)}">Копировать название</button>
      </div>`).join("");
    return `
      <article class="card" data-story="${esc(story.id)}">
        <div class="head">
          <label class="check"><input type="checkbox" data-scope="story" data-story="${esc(story.id)}" ${done === story.parts.length && done ? "checked" : ""}></label>
          <button class="open" type="button">
            <strong>${esc(story.title)}</strong>
            <span>${story.parts.length} частей · отмечено ${done}</span>
          </button>
        </div>
        <div class="parts">${parts}</div>
      </article>`;
  }).join("") || "<p>Готовых роликов пока нет.</p>";
  cards.querySelectorAll('input[data-scope="story"]').forEach(box => {
    const story = data.stories.find(item => item.id === box.dataset.story);
    const done = story.parts.filter(part => part.marked).length;
    box.indeterminate = done > 0 && done < story.parts.length;
  });
}

async function loadLibrary() {
  const open = new Set([...cards.querySelectorAll(".card.on")].map(card => card.dataset.story));
  const response = await fetch("/api/library");
  renderLibrary(await response.json());
  cards.querySelectorAll(".card").forEach(card => {
    if (open.has(card.dataset.story)) card.classList.add("on");
  });
}

async function loadStatus() {
  state.innerHTML = "<p>Смотрю файлы…</p>";
  const data = await fetch("/api/status").then(response => response.json());
  const jobs = data.jobs.length
    ? `<div class="job">Сейчас работает: ${esc(data.jobs.join(", "))}</div>`
    : `<div class="job">Сейчас конвейер ничего не считает.</div>`;
  const rows = data.items.map(item => `
    <article class="row">
      <b>${esc(item.title)}</b>
      <div>${item.stages.map(stage => `<span class="pill ${stage.kind}">${esc(stage.text)}</span>`).join("")}</div>
      ${item.note ? `<p>${esc(item.note)}</p>` : ""}
    </article>`).join("");
  const logs = data.logs.map(line => `<p>${esc(line)}</p>`).join("");
  state.innerHTML = jobs + rows + `<div class="logs"><h2>Последние записи</h2>${logs}</div>`;
}

cards.addEventListener("click", async event => {
  const open = event.target.closest(".open");
  if (open) {
    open.closest(".card").classList.toggle("on");
    return;
  }
  const copy = event.target.closest("[data-copy]");
  if (copy) {
    const text = decodeURIComponent(copy.getAttribute("data-copy"));
    try { await navigator.clipboard.writeText(text); }
    catch (error) {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    copy.textContent = "Скопировано";
    setTimeout(() => { copy.textContent = "Копировать название"; }, 1200);
  }
});

cards.addEventListener("change", async event => {
  const box = event.target.closest("input[type=checkbox]");
  if (!box) return;
  const body = { scope: box.dataset.scope, story: box.dataset.story, part: box.dataset.part || "", on: box.checked };
  await fetch("/api/mark", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  await loadLibrary();
});

document.querySelectorAll(".nav button").forEach(button => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".nav button").forEach(item => item.classList.remove("active"));
    document.querySelectorAll(".view").forEach(item => item.classList.remove("active"));
    button.classList.add("active");
    document.getElementById(button.dataset.view).classList.add("active");
    if (button.dataset.view === "status") loadStatus();
    loadSupervisor();
  });
});
function renderSupervisor(data) {
  const box = document.getElementById("sup");
  const kind = data.needs_you ? "bad" : (data.stable ? "ok" : "warn");
  box.className = "sup " + kind;
  box.innerHTML = `<b>${esc(data.headline)}</b><p>${esc(data.detail)}</p>`;
}

async function loadSupervisor() {
  const response = await fetch("/api/supervisor");
  renderSupervisor(await response.json());
}

document.getElementById("reload").addEventListener("click", () => { loadStatus(); loadSupervisor(); });
loadLibrary();
loadSupervisor();
setInterval(loadSupervisor, 60000);
</script>
</body>
</html>
"""


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _mark_state() -> tuple[set[str], dict[str, str]]:
    data = _read_json(MARKS_PATH)
    marked = {str(item) for item in (data.get("marked") or [])}
    since = {str(key): str(value) for key, value in (data.get("since") or {}).items()}
    return marked, since


def _marks() -> set[str]:
    return _mark_state()[0]


def _save_marks(marked: set[str], since: dict[str, str] | None = None) -> None:
    if since is None:
        since = _mark_state()[1]
    since = {key: value for key, value in since.items() if key in marked}
    MARKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    MARKS_PATH.write_text(
        json.dumps({"marked": sorted(marked), "since": since}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _supervisor_public() -> dict:
    data = _read_json(STATUS_PATH)
    stale = True
    try:
        moment = datetime.fromisoformat(str(data.get("at") or ""))
        if moment.tzinfo is None:
            moment = moment.astimezone()
        stale = datetime.now().astimezone() - moment > timedelta(minutes=40)
    except Exception:
        stale = True
    if not data or stale:
        return {
            "headline": "Супервизор молчит",
            "detail": "Проверка не приходила больше 40 минут. Если компьютер спал, она придёт сама.",
            "stable": False,
            "needs_you": "Супервизор давно не проверял конвейер.",
            "stock": data.get("stock", 0),
        }
    return data


def _library() -> dict:
    marked = _marks()
    stories = []
    if not READY.is_dir():
        return {"stories": stories}
    folders = [p for p in READY.iterdir() if p.is_dir()]
    folders.sort(key=lambda folder: max((item.stat().st_mtime for item in folder.rglob("final.mp4")), default=0), reverse=True)
    for story_dir in folders:
        parts = []
        title = ""
        newest = 0.0
        for part_dir in sorted(p for p in story_dir.iterdir() if p.is_dir()):
            video = part_dir / "final.mp4"
            if not video.is_file():
                continue
            meta = _read_json(part_dir / "metadata.json")
            title = title or (meta.get("story_title") or "").strip()
            label = (meta.get("part_label") or part_dir.name).strip()
            tags = " ".join(tag for tag in (meta.get("hashtags") or []) if tag)
            base_title = (meta.get("story_title") or title or story_dir.name).strip()
            publish_title = f"{base_title}. {label}" if label and label not in base_title else base_title
            publish_lines = [publish_title]
            if tags:
                publish_lines += ["", tags]
            publish_text = "\n".join(publish_lines).strip()
            key = f"{story_dir.name}/{part_dir.name}"
            newest = max(newest, video.stat().st_mtime)
            parts.append({
                "id": part_dir.name,
                "label": label,
                "mb": round(video.stat().st_size / 1024 / 1024),
                "href": "/dl/" + quote(story_dir.name) + "/" + quote(part_dir.name),
                "publish_title": publish_title,
                "tags": tags,
                "publish_text": publish_text,
                "marked": key in marked,
            })
        if not parts:
            continue
        stories.append({
            "id": story_dir.name,
            "title": title or story_dir.name.replace("_", " "),
            "parts": parts,
        })
    return {"stories": stories}


def _video(story: str, part: str) -> Path | None:
    if "/" in story or "\\" in story or "/" in part or "\\" in part:
        return None
    path = (READY / story / part / "final.mp4").resolve()
    try:
        path.relative_to(READY.resolve())
    except ValueError:
        return None
    return path if path.is_file() else None


def _reason(path: Path) -> str:
    try:
        tail = path.read_bytes()[-4000:].decode("utf-8", errors="replace")
    except Exception:
        return ""
    match = re.search(r'"reason":\s*"((?:\\.|[^"\\])*)"', tail)
    if not match:
        return ""
    try:
        return json.loads('"' + match.group(1) + '"')
    except Exception:
        return match.group(1)


def _done_count(stem: str) -> int:
    if not DONE.is_dir():
        return 0
    prefix = f"{stem}_part"
    return sum(1 for path in DONE.iterdir() if path.name.startswith(prefix) and path.suffix == ".done")


def _ready_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    if not READY.is_dir():
        return counts
    for meta_path in READY.glob("*/*/metadata.json"):
        video = meta_path.parent / "final.mp4"
        if not video.is_file():
            continue
        source = str(_read_json(meta_path).get("source_transcript") or "")
        if source:
            counts[source] = counts.get(source, 0) + 1
    return counts


def _running() -> list[str]:
    command = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -like '*Konveir 6*' -and $_.Name -match 'python|ffmpeg|whisper' } | "
        "Select-Object -ExpandProperty CommandLine"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
    except Exception:
        return []
    labels = []
    for line in (proc.stdout or "").splitlines():
        low = line.lower()
        if "serve_phone.py" in low:
            continue
        if "whisper-cli" in low or "module2_transcribe" in low:
            labels.append("расшифровка")
        elif "ffmpeg" in low or "module4_assemble" in low:
            labels.append("сборка")
        elif "module1_sources" in low:
            labels.append("поиск роликов")
        elif "module3_analyze" in low:
            labels.append("нарезка на части")
        elif "module5_ready" in low:
            labels.append("раскладка готовых")
        elif "module6_telegram" in low:
            labels.append("отправка")
    return list(dict.fromkeys(labels))


def _last_logs() -> list[str]:
    rows = []
    for name in (
        "module1_sources", "module2_transcribe", "module3_analyze",
        "module4_assemble", "module5_ready",
    ):
        path = LOGS / f"{name}.log"
        if not path.is_file():
            continue
        lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        if lines:
            rows.append(lines[-1][:220])
    return rows


def _status() -> dict:
    ready = _ready_counts()
    items = []
    wavs = sorted(RAW.glob("*.wav"), key=lambda path: path.stat().st_mtime, reverse=True) if RAW.is_dir() else []
    for wav in wavs:
        stem = wav.stem
        side = _read_json(wav.with_suffix(".json"))
        title = (side.get("title") or stem).strip()
        stages = [{"text": "скачан", "kind": "good"}]
        note = ""
        rejected = REJECTED / f"{stem}.json"
        transcript = TRANS / f"{stem}.json"
        if rejected.is_file():
            stages.append({"text": "не подходит для нарезки", "kind": "bad"})
            note = _reason(rejected)
        elif transcript.is_file():
            stages.append({"text": "расшифрован", "kind": "good"})
        else:
            stages.append({"text": "ждёт расшифровку", "kind": ""})
        instruction = INSTR / f"{stem}.json"
        planned = 0
        if instruction.is_file():
            planned = len(_read_json(instruction).get("parts") or [])
            instr_title = (_read_json(instruction).get("title") or "").strip()
            if instr_title:
                title = instr_title
            stages.append({"text": f"план {planned} частей", "kind": ""})
        got = ready.get(stem, 0)
        done_n = _done_count(stem)
        if got:
            text = f"в библиотеке {got}" + (f" из {planned}" if planned and got != planned else "")
            stages.append({"text": text, "kind": "good"})
        elif done_n and (not planned or done_n >= planned):
            stages.append({"text": "собран, в библиотеке нет", "kind": ""})
        elif done_n:
            stages.append({"text": f"собрано {done_n} из {planned or done_n}", "kind": ""})
        elif transcript.is_file() and not rejected.is_file():
            stages.append({"text": "ещё не собран", "kind": ""})
        items.append({"title": title, "stages": stages, "note": note})
    return {"jobs": _running(), "items": items, "logs": _last_logs(), "at": datetime.now().strftime("%H:%M")}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path in ("", "/"):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/library":
            self._json(_library())
            return
        if path == "/api/status":
            self._json(_status())
            return
        if path == "/api/supervisor":
            self._json(_supervisor_public())
            return
        parts = [item for item in path.split("/") if item]
        if len(parts) == 3 and parts[0] == "dl":
            video = _video(parts[1], parts[2])
            if video is not None:
                self._send_file(video)
                return
        self.send_error(404)

    def do_POST(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path != "/api/mark":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._json({"ok": False}, 400)
            return
        story = str(data.get("story") or "")
        part = str(data.get("part") or "")
        turn_on = bool(data.get("on"))
        if not story or "/" in story or "\\" in story:
            self._json({"ok": False}, 400)
            return
        with LOCK:
            marked, since = _mark_state()
            if data.get("scope") == "story":
                keys = [
                    f"{story}/{item['id']}"
                    for item in next((row["parts"] for row in _library()["stories"] if row["id"] == story), [])
                ]
            else:
                if not part or "/" in part or "\\" in part:
                    self._json({"ok": False}, 400)
                    return
                keys = [f"{story}/{part}"]
            stamped = datetime.now().astimezone().isoformat(timespec="seconds")
            for key in keys:
                if turn_on:
                    marked.add(key)
                    since.setdefault(key, stamped)
                else:
                    marked.discard(key)
                    since.pop(key, None)
            _save_marks(marked, since)
        self._json({"ok": True})

    def _send_file(self, path: Path) -> None:
        size = path.stat().st_size
        start, end = 0, size - 1
        status = 200
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            chunk = range_header.split("=", 1)[1].split(",", 1)[0].strip()
            if "-" in chunk:
                left, right = chunk.split("-", 1)
                if left == "" and right:
                    start = max(0, size - int(right))
                elif left:
                    start = int(left)
                    if right:
                        end = int(right)
                if 0 <= start <= end < size:
                    status = 206
                else:
                    start, end, status = 0, size - 1, 200
        length = end - start + 1
        name = quote(f"{path.parent.name}.mp4")
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{name}")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as handle:
            handle.seek(start)
            left = length
            while left:
                block = handle.read(min(1024 * 1024, left))
                if not block:
                    break
                try:
                    self.wfile.write(block)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
                left -= len(block)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[site] {self.address_string()} {fmt % args}", flush=True)


def main() -> None:
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"site on http://{HOST}:{PORT}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
