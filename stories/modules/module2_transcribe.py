"""Module 2 — транскрибация через whisper.cpp (CPU, минимальная нагрузка).

Каждый .wav в raw_audio/ → whisper-cli → текст + таймкоды по словам.
Результат: transcripts/<stem>.json и transcripts/<stem>.srt
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import common

CFG = common.load_config()
common.ensure_dirs(CFG)
log = common.setup_logger("module2_transcribe")

WHISPER = CFG.get("whisper_exe")
MODEL = CFG.get("whisper_model")
RAW_AUDIO = Path(CFG["raw_audio_dir"])
TRANS = Path(CFG["transcripts_dir"])
REJECTED = TRANS.parent / "transcripts_rejected"
W = CFG["whisper"]

_PUNCT_PROMPT = """Ты правишь расшифровку устной истории. Реплики идут подряд, одна фраза часто разорвана на несколько строк.
Для каждой строки:
- ставь . ? ! только там, где фраза правда закончилась, а не в конце каждой строки;
- если следующая строка продолжает фразу, оставь запятую или ничего, точку не ставь;
- вопросительную интонацию отмечай знаком вопроса;
- бессмысленное слово замени на то, которое явно сказано: «обдей» или «абды» перед «спустя» — это «апдейт»;
- не меняй нормальные слова, их падеж и порядок, ничего не дописывай от себя и не ставь многоточие.
Верни JSON-массив строк той же длины и в том же порядке. Никакого другого текста."""

_FIT_PROMPT = """Ты решаешь, годится ли ролик для нарезки на несколько коротких частей.
ПОДХОДИТ: одна длинная история одного автора. Часть можно досмотреть и захотеть открыть следующую.
Апдейты того же автора («три дня спустя», «что было дальше») — это всё ещё одна история, такой ролик подходит.
НЕ ПОДХОДИТ: автор спросил мнение, и заметная часть ролика — чужие комментарии, советы и свои случаи.
Такое нужно слушать целиком, на части делить нельзя.
НЕ ПОДХОДИТ и подборка несвязанных историй разных людей.
Верни JSON без пояснений: {"fit": true, "why": "одна фраза"}"""


def _wav_files() -> list[Path]:
    return sorted(RAW_AUDIO.glob("*.wav"))


def _has_transcript(wav: Path) -> bool:
    name = wav.stem + ".json"
    return (TRANS / name).is_file() or (REJECTED / name).is_file()


def parse_whisper_json_output(text: str) -> list[dict]:
    """whisper-cli с --output-json пишет JSON на stdout (или в файл).
    Возвращаем список сегментов с таймкодами (секунды) и текстом."""
    idx = text.find("{")
    if idx < 0:
        return []
    try:
        data = json.loads(text[idx:])
    except Exception:
        return []
    segs = data.get("transcription") or data.get("segments") or []
    out = []
    for seg in segs:
        t0, t1 = _segment_offsets(seg)
        out.append({"start": t0, "end": t1,
                    "text": (seg.get("text") or "").strip()})
    return out


def _to_srt(segments: list[dict]) -> str:
    def ts(sec: float) -> str:
        ms = int(round(sec * 1000))
        h, rem = divmod(ms, 3600000)
        m, rem = divmod(rem, 60000)
        s, ms = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(str(i))
        lines.append(f"{ts(seg['start'])} --> {ts(seg['end'])}")
        lines.append(seg["text"])
        lines.append("")
    return "\n".join(lines)


def _whisper_wav(wav: Path) -> tuple[str, Path | None]:
    """whisper-cli открывает файл в кодировке Windows и теряет символы вроде é."""
    try:
        str(wav).encode("mbcs")
        return str(wav), None
    except UnicodeEncodeError:
        alias = Path(CFG["work_dir"]) / "whisper_raw" / "_in.wav"
        alias.parent.mkdir(parents=True, exist_ok=True)
        if alias.exists():
            alias.unlink()
        os.link(wav, alias)
        return str(alias), alias


def transcribe(wav: Path) -> list[dict]:
    """Запустить whisper-cli для одного файла. Вернуть сегменты.
    Сырой вывод whisper пишем в work/whisper_raw/, чтобы не конфликтовать
    с финальным transcripts/<stem>.json."""
    raw_dir = Path(CFG["work_dir"]) / "whisper_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    threads = str(W.get("threads", 4))
    lang = W.get("language", "ru")
    beam = str(W.get("beam_size", 1))
    raw_prefix = raw_dir / "_out"
    src, alias = _whisper_wav(wav)
    cmd = [
        WHISPER, "-m", MODEL,
        "-f", src,
        "-l", lang,
        "-t", threads,
        "-bs", beam,  # beam size 1 = greedy, заметно быстрее
        "-oj",   # output JSON
        "-of", str(raw_prefix),  # префикс сырого выходного файла
    ]
    prompt = (W.get("prompt") or "").strip()
    if prompt:
        cmd.extend(["--prompt", prompt])
    if W.get("no_prints", True):
        cmd.append("-np")
    log.info("[whisper] транскрибирую: %s (модель=%s, beam=%s)", wav.name, Path(MODEL).name, beam)
    raw_json = raw_dir / "_out.json"
    raw_json.unlink(missing_ok=True)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=7200,
                           encoding="utf-8", errors="replace", creationflags=0x08000000)
    finally:
        if alias is not None:
            alias.unlink(missing_ok=True)
    # whisper.cpp пишет <prefix>.json с полем transcription
    segments = []
    if raw_json.is_file():
        try:
            data = json.loads(raw_json.read_text(encoding="utf-8"))
        except Exception as e:
            log.error("[whisper] не смог прочитать %s: %s", raw_json.name, e)
            return segments
        segs = data.get("transcription") or data.get("segments") or []
        for seg in segs:
            t0, t1 = _segment_offsets(seg)
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            segments.append({"start": t0, "end": t1, "text": text})
    if not segments:
        tail = (p.stderr or p.stdout or "").strip().splitlines()
        log.error("[whisper] пустой вывод, код %s: %s", p.returncode, tail[-1] if tail else "нет текста")
    return segments


def _segment_offsets(seg: dict) -> tuple[float, float]:
    """Достать start/end сегмента. whisper.cpp -oj пишет offsets.from/to в
    МИЛЛИСЕКУНДАХ (целые, 0..N). Надёжно приводим к секундам."""
    off = seg.get("offsets") or {}
    if isinstance(off, dict) and "from" in off and "to" in off:
        raw_from = off["from"]
        raw_to = off["to"]
    else:
        raw_from = seg.get("start", 0)
        raw_to = seg.get("end", 0)

    def to_sec(v):
        if v is None:
            return 0.0
        if isinstance(v, str):
            # формат "00:00:03,000" или "00:00:03.000" -> секунды
            try:
                s = v.strip().replace(",", ".")
                parts = s.split(":")
                if len(parts) == 3:
                    return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
                return float(s)
            except Exception:
                return 0.0
        v = float(v)
        # миллисекунды -> секунды (whisper.cpp пишет мс)
        return v / 1000.0 if v > 100 else v

    return to_sec(raw_from), to_sec(raw_to)


def _words(text: str) -> list[str]:
    return re.findall(r"[0-9a-zа-яё]+", (text or "").lower().replace("ё", "е"))


def _same_words(before: str, after: str) -> bool:
    """Правка годится, если это пунктуация, а не пересказ."""
    old, new = _words(before), _words(after)
    if not old:
        return not new
    if not (0.65 * len(old) <= len(new) <= 1.45 * len(old)):
        return False
    shared = 0
    pool = list(new)
    for word in old:
        if word in pool:
            pool.remove(word)
            shared += 1
    return shared / len(old) >= 0.6


def _punctuate(segments: list[dict]) -> list[dict]:
    """Знаки препинания и явные оговорки. Таймкоды не двигаются."""
    if not W.get("punctuate", True) or not segments:
        return segments
    batch = 40
    out = [dict(seg) for seg in segments]
    for start in range(0, len(out), batch):
        chunk = out[start:start + batch]
        lines = [f"[{i}] {seg['text']}" for i, seg in enumerate(chunk)]
        try:
            raw = common.jet_chat(
                CFG, _PUNCT_PROMPT, "\n".join(lines), max_tokens=2500, temperature=0.1,
            )
            fixed = common.parse_model_json(raw)
        except Exception as exc:
            log.warning("[whisper] пунктуация не применилась, оставляю как есть: %s", exc)
            continue
        if not isinstance(fixed, list) or len(fixed) != len(chunk):
            log.warning("[whisper] пунктуация вернула %s строк вместо %d", type(fixed).__name__, len(chunk))
            continue
        changed = 0
        for seg, text in zip(chunk, fixed):
            if not isinstance(text, str):
                continue
            text = " ".join(text.split())
            if text and seg["text"][:1].isupper() and text[:1].islower():
                text = text[:1].upper() + text[1:]
            if text and _same_words(seg["text"], text):
                if text != seg["text"]:
                    changed += 1
                seg["text"] = text
        log.info("[whisper] пунктуация %d–%d: поправлено %d", start + 1, start + len(chunk), changed)
    return out


def _outline(segments: list[dict]) -> str:
    """Короткий конспект для отбора: не весь текст, а начало каждой реплики."""
    picked = []
    comment = re.compile(
        r"комментар|не виноват|напишите|что думаете|по-моему|а я бы|у меня так",
        re.IGNORECASE,
    )
    for i, seg in enumerate(segments):
        words = (seg.get("text") or "").split()
        interesting = bool(comment.search(seg.get("text") or ""))
        if i < 25 or i >= len(segments) - 12 or interesting or i % 4 == 0:
            dur = max(0.0, float(seg["end"]) - float(seg["start"]))
            picked.append(f"[{i}] {dur:.0f}s {' '.join(words[:16])}")
        if len(picked) >= 90:
            break
    return "\n".join(picked)


def _title_of(wav: Path) -> str:
    meta = wav.with_suffix(".json")
    if meta.is_file():
        try:
            return json.loads(meta.read_text(encoding="utf-8")).get("title") or wav.stem
        except Exception:
            pass
    return wav.stem


def story_fits(segments: list[dict], title: str) -> tuple[bool, str]:
    """False, если это обсуждение с чужими комментариями, а не одна история."""
    user = f"Название: {title}\nРеплик: {len(segments)}\n{_outline(segments)}"
    raw = common.jet_chat(CFG, _FIT_PROMPT, user, max_tokens=250, temperature=0.1)
    data = common.parse_model_json(raw)
    if not isinstance(data, dict) or "fit" not in data:
        raise RuntimeError("модель не сказала, подходит ли ролик")
    return common.as_bool(data.get("fit")), str(data.get("why") or "").strip()


def _write_transcript(folder: Path, wav: Path, segments: list[dict], extra: dict | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    full_text = " ".join(seg["text"] for seg in segments)
    payload = {"source": wav.name, "segments": segments, "text": full_text}
    if extra:
        payload.update(extra)
    (folder / (wav.stem + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (folder / (wav.stem + ".srt")).write_text(_to_srt(segments), encoding="utf-8")


def main() -> int:
    if not Path(WHISPER).is_file():
        log.error("whisper-cli не найден: %s — см. README как поставить", WHISPER)
        return 2
    if not Path(MODEL).is_file():
        log.error("модель whisper не найдена: %s — см. README", MODEL)
        return 2
    wavs = _wav_files()
    log.info("вход: %d wav-файлов", len(wavs))
    done = 0
    failed = 0
    for wav in wavs:
        if _has_transcript(wav):
            continue
        try:
            segs = transcribe(wav)
        except Exception as e:
            failed += 1
            log.error("[whisper] ошибка %s: %s", wav.name, e)
            continue
        if not segs:
            failed += 1
            log.warning("[whisper] пустой результат: %s", wav.name)
            continue
        segs = _punctuate(segs)
        title = _title_of(wav)
        try:
            fits, why = story_fits(segs, title)
        except Exception as exc:
            fits, why = True, ""
            log.warning("[whisper] не смог проверить формат, ролик оставляю: %s", exc)
        if not fits:
            _write_transcript(REJECTED, wav, segs, {"rejected": True, "reason": why})
            log.info("[whisper] не формат нарезки, в работу не беру: %s (%s)", wav.name, why)
            continue
        _write_transcript(TRANS, wav, segs)
        done += 1
        log.info("[whisper] готово: %s (%d сегментов)", wav.name, len(segs))
    log.info("=== итог: транскрибировано %d ===", done)
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
