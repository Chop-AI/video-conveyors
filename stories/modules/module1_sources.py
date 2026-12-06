"""Module 1 — источники.

1. Обходит каналы (Апвоут / Тучный жаб) через yt-dlp (Python API): собирает
   список роликов (id, заголовок, длина, просмотры).
2. Двухступенчатый отбор: эвристика по метаданным сужает список →
   (опционально) модель JetAPI выбирает N кандидатов.
3. Скачивает аудио кандидатов в raw_audio/.
4. Пополняет пул залипательных фонов из YouTube (yt-dlp, дедуп по ID).

Минимальная нагрузка: скачиваем ТОЛЬКО аудио (не видео) кандидатов;
фоны качаем понемногу, с ограничением за прогон.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import common

CFG = common.load_config()
common.ensure_dirs(CFG)
log = common.setup_logger("module1_sources")

RAW_AUDIO = Path(CFG["raw_audio_dir"])
BG_DIR = Path(CFG["raw_backgrounds_dir"])
STATE_DIR = Path(CFG["sources_state_dir"])
CHANNELS_STATE = STATE_DIR / "channels_seen.json"
BG_STATE = STATE_DIR / "backgrounds_seen.json"

# Эвристика «интересности» ролика по метаданным (без API)
MIN_DURATION_SEC = 60 * 4          # история не короче 4 мин
MAX_DURATION_SEC = 60 * 60         # и не длиннее 1 часа
MIN_VIEWS = 5000                   # отсекаем совсем непопулярные


def _import_ytdlp():
    # yt-dlp ставим/берём из venv Konveir 3
    try:
        import yt_dlp
        return yt_dlp
    except ImportError:
        log.error("yt_dlp не найден. Установите: pip install yt-dlp")
        raise


def _load_json(path: Path, default):
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _base_opts() -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        # YouTube требует JS-рантайм; node есть в системе
        "js_runtimes": {"node": {"path": "node"}},
    }


def scan_channel(channel_url: str, max_videos: int) -> list[dict]:
    """Собрать список видео канала (идём в таб /videos)."""
    yt_dlp = _import_ytdlp()
    url = channel_url.rstrip("/")
    if not url.endswith("/videos"):
        url += "/videos"
    opts = _base_opts()
    opts.update({"extract_flat": True, "playlistend": max_videos})
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False)
    rows = []
    for e in (info.get("entries") or []):
        if not e:
            continue
        vid = e.get("id")
        if not vid:
            continue
        dur = e.get("duration")
        try:
            duration = int(float(dur)) if dur not in (None, "NA", "None") else None
        except Exception:
            duration = None
        views = e.get("view_count")
        try:
            views_n = int(float(views)) if views not in (None, "NA", "None") else 0
        except Exception:
            views_n = 0
        rows.append({
            "id": vid,
            "title": e.get("title") or "",
            "duration": duration,
            "views": views_n,
        })
    return rows


def heuristic_filter(videos: list[dict]) -> list[dict]:
    """Отбираем кандидатов по метаданным: длина в рамках + минимальные просмотры."""
    out = []
    for v in videos:
        dur = v.get("duration")
        if dur is None:
            continue
        if dur < MIN_DURATION_SEC or dur > MAX_DURATION_SEC:
            continue
        if (v.get("views") or 0) < MIN_VIEWS:
            continue
        out.append(v)
    # сортируем по просмотрам (популярность как прокси интереса), сверху лучшие
    out.sort(key=lambda v: -(v.get("views") or 0))
    return out


def dedupe_seen(candidates: list[dict], seen: set[str]) -> list[dict]:
    return [v for v in candidates if v["id"] not in seen]


# Вопрос к зрителям и подборка чужих мнений. Такое нельзя нарезать на части.
_THREAD_TITLE = re.compile(
    r"(what('?s| is| are) (the |your )?(wildest|subtle|best|worst)|"
    r"how do (you|adults|people)|how is your|what would you|would you rather|"
    r"напишите|как вы думаете|вопрос к вам|ваши истори|\bv\d+\s*$)",
    re.IGNORECASE,
)

_SELECT_PROMPT = """Ты отбираешь ролики для вертикальных нарезок.
Нужна одна длинная связная история: её потом режут на несколько частей,
и каждая часть — кусок того же сюжета, после которого хочется досмотреть.
Апдейты того же автора («три дня спустя») всё ещё одна история.

Не бери ролик, если:
- автор спрашивает мнение, и дальше чужие комментарии, советы и свои случаи;
- это подборка несвязанных коротких историй разных людей;
- историю нельзя поставить на паузу между частями, её надо слушать только целиком.

На входе кандидаты: [номер] длина | название | начало описания.
Верни JSON без пояснений:
{"items":[{"i":0,"fit":true,"why":"одна фраза"}]}
Укажи каждый номер из входа."""


def _obvious_thread(title: str) -> bool:
    return bool(_THREAD_TITLE.search(title or ""))


def _video_blurb(video: dict) -> str:
    """Короткое описание с YouTube, без скачивания ролика."""
    yt_dlp = _import_ytdlp()
    opts = _base_opts()
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(
                f"https://www.youtube.com/watch?v={video['id']}", download=False,
            )
    except Exception as exc:
        log.warning("[select] нет описания %s: %s", video.get("title"), exc)
        info = {}
    text = " ".join(((info or {}).get("description") or "").split())
    return text[:360]


def _decide_stories(rows: list[dict]) -> list[dict]:
    """Модель помечает, какие ролики — одна история. Пустой ответ = ничего не берём."""
    lines = []
    for i, video in enumerate(rows):
        dur = int(video.get("duration") or 0)
        lines.append(
            f"[{i}] {dur // 60}:{dur % 60:02d} | {video.get('title') or ''} | "
            f"{video.get('_blurb') or ''}"
        )
    raw = common.jet_chat(CFG, _SELECT_PROMPT, "\n".join(lines), max_tokens=900, temperature=0.1)
    data = common.parse_model_json(raw)
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise RuntimeError("модель не вернула список решений")
    decisions = {}
    for item in items:
        if not isinstance(item, dict) or "i" not in item:
            continue
        try:
            decisions[int(item["i"])] = item
        except (TypeError, ValueError):
            continue
    return [decisions.get(i, {}) for i in range(len(rows))]


def model_select(candidates: list[dict], limit: int) -> tuple[list[dict], list[str]]:
    """Оставляет одну длинную историю. Возвращает выбранные ролики и id, которые больше не смотреть."""
    rejected: list[str] = []
    pool = []
    for video in candidates:
        if _obvious_thread(video.get("title") or ""):
            rejected.append(video["id"])
            log.info("[select] не формат по заголовку: %s", (video.get("title") or "")[:90])
            continue
        pool.append(video)
    pool.sort(key=lambda video: -(video.get("views") or 0))
    pool = pool[:8]
    if not pool:
        log.info("[select] подходящих заголовков нет")
        return [], rejected
    for video in pool:
        video["_blurb"] = _video_blurb(video)
    try:
        decisions = _decide_stories(pool)
    except Exception as exc:
        log.error("[select] анализатор роликов не ответил, ничего не качаю: %s", exc)
        return [], rejected
    chosen = []
    for video, decision in zip(pool, decisions):
        fit = common.as_bool(decision.get("fit"))
        why = (decision.get("why") or "").strip()
        title = (video.get("title") or "")[:80]
        if fit and len(chosen) < limit:
            chosen.append(video)
            log.info("[select] беру: %s (%s)", title, why)
        elif fit:
            log.info("[select] подходит, оставлю на следующий заход: %s", title)
        else:
            rejected.append(video["id"])
            log.info("[select] мимо: %s (%s)", title, why or "не одна история")
    return chosen, rejected


def download_audio(video: dict, channel_name: str) -> Path | None:
    """Скачать только аудиодорожку ролика (в wav для whisper)."""
    yt_dlp = _import_ytdlp()
    vid = video["id"]
    slug = common.slugify(video["title"], 70)
    outtmpl = str(RAW_AUDIO / f"{channel_name}_{slug}_[{vid}].%(ext)s")
    opts = _base_opts()
    opts.update({
        "skip_download": False,
        "format": "bestaudio/best",
        "outtmpl": outtmpl,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "wav",
            "preferredquality": "0",
        }],
        "ffmpeg_location": str(Path(CFG["ffmpeg"]).parent),
    })
    log.info("[audio] качаю: %s", video["title"])
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([f"https://www.youtube.com/watch?v={vid}"])
    except Exception as e:
        log.error("[audio] ошибка %s: %s", video["title"], e)
        return None
    # постобработка даёт финальный .wav; ищем его по id (без wildcard-глоба)
    suffix = f"[{vid}].wav"
    for p in RAW_AUDIO.iterdir():
        if p.is_file() and p.name.endswith(suffix):
            return p
    # на случай, если slug порезал id — расширенный поиск по подстроке
    for p in RAW_AUDIO.iterdir():
        if p.is_file() and p.suffix == ".wav" and vid in p.name:
            return p
    return None


def _video_bitrate(path: Path) -> int:
    probe = CFG.get("ffprobe") or "ffprobe"
    p = __import__("subprocess").run(
        [probe, "-v", "error", "-show_entries", "format=bit_rate",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        return int(float((p.stdout or "0").strip().splitlines()[-1]))
    except (TypeError, ValueError):
        return 0


def _video_height(path: Path) -> int:
    probe = CFG.get("ffprobe") or "ffprobe"
    p = __import__("subprocess").run(
        [probe, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        return int((p.stdout or "0").strip().splitlines()[-1])
    except (TypeError, ValueError):
        return 0


def refill_backgrounds() -> int:
    """Пополнить пул фонов. Берём только 1440p и 4K, иначе картинка мылится."""
    yt_dlp = _import_ytdlp()
    seen = set(_load_json(BG_STATE, {"seen": []}).get("seen") or [])
    got = 0
    max_per_scan = CFG["sources"]["background_max_per_scan"]
    for query in CFG["sources"]["background_queries"]:
        if got >= max_per_scan:
            break
        opts = _base_opts()
        opts.update({"extract_flat": True, "playlistend": 8})
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                info = y.extract_info(query, download=False)
        except Exception as e:
            log.error("[bg] поиск не удался %s: %s", query, e)
            continue
        for e in (info.get("entries") or []):
            if got >= max_per_scan:
                break
            if not e:
                continue
            vid = e.get("id")
            title = e.get("title") or ""
            if not vid or vid in seen:
                continue
            dur = e.get("duration") or 0
            try:
                dur = float(dur)
            except (TypeError, ValueError):
                dur = 0
            # Длина любая в разумных пределах: под ролик фон всё равно обрежется.
            # Часовой 4K не качаем, иначе файл выходит на гигабайты.
            max_sec = float((CFG.get("sources") or {}).get("background_max_sec") or 720)
            filesize = e.get("filesize") or e.get("filesize_approx") or 0
            try:
                filesize = int(filesize)
            except (TypeError, ValueError):
                filesize = 0
            if not dur or dur < 8 or dur > max_sec or filesize > 800_000_000:
                continue
            slug = common.slugify(title, 60)
            outtmpl = str(BG_DIR / f"{slug}_[{vid}].%(ext)s")
            d_opts = _base_opts()
            d_opts.update({
                "skip_download": False,
                "format": (
                    "bestvideo[height>=2160][height<=2160]+bestaudio/"
                    "best[height>=2160][height<=2160]"
                ),
                "format_sort": ["br", "size"],
                "outtmpl": outtmpl,
                "merge_output_format": "mp4",
                "ffmpeg_location": str(Path(CFG["ffmpeg"]).parent),
            })
            try:
                with yt_dlp.YoutubeDL(d_opts) as y:
                    y.download([f"https://www.youtube.com/watch?v={vid}"])
                saved = next(
                    (p for p in BG_DIR.iterdir()
                     if p.is_file() and f"[{vid}]" in p.name),
                    None,
                )
                height = _video_height(saved) if saved else 0
                bitrate = _video_bitrate(saved) if saved else 0
                # 4K с битрейтом в пару мегабит после кропа в 9:16 выглядит мыльно.
                if height < 2160 or bitrate < 10_000_000:
                    if saved:
                        saved.unlink()
                    seen.add(vid)
                    log.info("[bg] пропуск %spx %skbps: %s", height, bitrate // 1000, title)
                    continue
                _trim_background(saved)
                seen.add(vid)
                got += 1
                log.info("[bg] + фон %sp %skbps: %s", height, bitrate // 1000, title)
            except Exception as e:
                log.error("[bg] ошибка %s: %s", title, e)
    _save_json(BG_STATE, {"seen": sorted(seen)})
    return got


def _trim_background(path: Path, keep_sec: float = 240) -> None:
    """Длинный исходник режем до куска, которого хватает на одну часть."""
    if path is None or not path.is_file():
        return
    probe = CFG.get("ffprobe") or "ffprobe"
    ffmpeg = CFG.get("ffmpeg") or "ffmpeg"
    info = subprocess.run(
        [probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=0x08000000,
    )
    try:
        dur = float((info.stdout or "0").strip())
    except ValueError:
        return
    if dur <= keep_sec + 1:
        return
    tmp = path.with_suffix(".trim.mp4")
    cut = subprocess.run(
        [ffmpeg, "-y", "-threads", "2", "-i", str(path), "-t", str(int(keep_sec)), "-c", "copy", str(tmp)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=0x08000000,
    )
    if cut.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 100_000:
        tmp.unlink(missing_ok=True)
        log.warning("[bg] не обрезал %s, оставляю как есть", path.name)
        return
    tmp.replace(path)
    log.info("[bg] обрезал фон до %ss: %s", int(keep_sec), path.name)


def main() -> int:
    src = CFG["sources"]
    seen = set(_load_json(CHANNELS_STATE, {"seen": []}).get("seen") or [])
    all_candidates: list[dict] = []

    for ch in src["channels"]:
        log.info("=== канал: %s (%s) ===", ch["name"], ch["id"])
        try:
            vids = scan_channel(ch["url"], src["max_videos_per_scan"])
        except Exception as e:
            log.error("[channel] ошибка скана %s: %s", ch["name"], e)
            continue
        log.info("[channel] %s: нашёл %d роликов", ch["name"], len(vids))
        cands = heuristic_filter(vids)
        cands = dedupe_seen(cands, seen)
        cands = cands[: src["candidate_limit"]]
        for c in cands:
            c["_channel"] = ch["name"]
        all_candidates.extend(cands)

    log.info("=== кандидатов после эвристики+дедупа: %d ===", len(all_candidates))
    selected, rejected_ids = model_select(all_candidates, src["select_count"])
    seen.update(vid for vid in rejected_ids if vid)

    downloaded = 0
    for v in selected:
        path = download_audio(v, v["_channel"])
        if path:
            seen.add(v["id"])
            downloaded += 1
            meta = RAW_AUDIO / (path.stem + ".json")
            _save_json(meta, {"id": v["id"], "title": v["title"],
                              "channel": v["_channel"], "duration": v["duration"],
                              "views": v["views"]})
    _save_json(CHANNELS_STATE, {"seen": sorted(seen)})

    bg = refill_backgrounds()
    log.info("=== итог: скачано аудио %d, фонов %d ===", downloaded, bg)
    if selected and downloaded == 0:
        log.error("[audio] выбранные ролики не скачались")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
