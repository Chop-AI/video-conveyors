"""Module 3 — анализ транскрибации моделью (JetAPI).

Кидаем текст истории в модель, получаем чёткую инструкцию:
какие фрагменты вырезать, как поделить на части 60–90 сек так,
чтобы каждая часть была осмысленной и полной, но сохраняла интригу
(начало и конец части — цепляющие), и чтобы части шли по порядку истории.

Инструкция сохраняется в instructions/<stem>.json в машиночитаемом виде.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import common

CFG = common.load_config()
common.ensure_dirs(CFG)
log = common.setup_logger("module3_analyze")

TRANS = Path(CFG["transcripts_dir"])
INSTR = Path(CFG["instructions_dir"])
JET = CFG["jetapi"]

SYSTEM_PROMPT = """Ты монтируешь вертикальные ролики из одного Reddit-обсуждения.
На входе пронумерованные фразы: [индекс] длительность текст. Индекс — это номер фразы, не время.

Нужно от 3 до 6 частей. Если всего текста меньше чем на три части по 60 секунд — сколько выходит, но не дроби ниже 60 секунд.

ЖЁСТКИЕ ПРАВИЛА (соблюдай строго):

1. СКОЛЬКО ЧАСТЕЙ. Минимум 3, максимум 6. Каждая часть не короче 60 секунд.
   Верхней границы по секундам нет: длину решает смысл, лишь бы частей было 3–6.
   Длинный ролик не режь на 10 или 15 кусков.

2. КАК РЕЗАТЬ.
   Подборка (много разных фактов, как «какие тайны разгадали»): ветка —
   это комментарий про один факт и все ответы под ним. Короткую ветку
   склей со следующими соседними, пока часть не станет от 60 секунд
   и пока не наберётся 3–6 частей на весь ролик. Ветку не обрывай.
   Одна длинная история (или история апдейтами, плюс комментарии к ней,
   как часто бывает у «Тучного жаба»): это одна линия. Дели её на 3–6
   глав по повороту сюжета, каждую с законченной мыслью. Если историй
   две-три и они длинные — можно отдать каждой свою часть или склеить
   соседние, чтобы остаться в пределах 6 частей.
   Часть начинается с начала фразы и кончается концом фразы.

3. ПОРЯДОК. Только хронология исходного ролика. Не переставляй фразы,
   не вытаскивай сильную фразу из середины в начало. Хук — это первые
   фразы того комментария, с которого часть реально начинается.

4. КЛИФФХЭНГЕР БЕЗ ОБРЫВА. Часть заканчивается на последней фразе
   целого комментария. Выбирай границу так, чтобы эта фраза оставляла
   вопрос, недосказанность или поворот: зрителю должно захотеться открыть
   профиль и посмотреть следующую часть. Не пиши «смотрите дальше».
   Не обрывай мысль, чтобы сделать клиффхэнгер.

5. ЧТО ВЫРЕЗАТЬ (фильтр воды). Вырезай ВСЁ, что не несёт сюжетной или эмоциональной ценности:
   - тишина, паузы, вздохи, заполнители («эм», «ну», «как бы»);
   - приветствия, «всем привет», «подписывайтесь», рекламные вставки;
   - повторы одной и той же мысли другими словами;
   - скучные отступления, бытовые мелочи, не относящиеся к сюжету;
   - предсказуемые перечисления, «водянистые» рассуждения без фактов.
   НО НЕ ПЕРЕБОРЩИ: не вырезай ключевые сюжетные факты, причинно-следственные
   связи, эмоциональные кульминации, детали, без которых часть теряет смысл.
   Правило: если сомневаешься, нужен ли фрагмент — оставь, если он несёт смысл;
   удаляй смело, только если фрагмент на 100% пустой.

6. ГРАНИЦЫ. У части поля start_idx и end_idx — номера строк из входа,
   оба включительно. Один номер нельзя разрывать: строка уже целая.
   Если в строке есть «…», это короткий комментарий целиком, середина сокращена.
   Строка без «…» — одна фраза длинной истории, группируй такие подряд в главу.
   Части идут по порядку, без перекрытий. Рекламу и «подпишись» можно пропустить.
   Сюжетные строки не выкидывай.

7. НЕ ПРИДУМЫВАЙ индексы и не переписывай текст фраз.

9. АКЦЕНТНЫЙ ЦВЕТ. Подбери для истории один акцентный цвет, отражающий её
   тему и настроение. Допустимая палитра (имя → RGB hex):
   - blue "#4FA8E8" — бытовые истории, отношения, жизненные ситуации
   - teal "#3BC9A6" — лайфхаки, советы, саморазвитие
   - orange "#F59A3C" — месть, конфликты, справедливость
   - red "#E85D5D" — страшные, тревожные, трагические истории
   - purple "#A96FE8" — мистика, необъяснимое, странные случаи
   - gold "#E8B84B" — деньги, работа, успех, богатство
   - pink "#E86FA8" — романтика, любовь, измены
   - green "#7BC94F" — семейное, дети, воспитание, животные
   Верни его в поле "accent_color" как RGB hex строку из палитры выше.

Ответ верни СТРОГО как JSON-объект без markdown-разметки и без пояснений вокруг,
со структурой:
{
  "title": "тема обсуждения целиком, одним понятным вопросом (как заголовок треда, 8-18 слов). Зритель с первых секунд понимает, о чём речь. Не сокращай до 2-4 слов.",
  "source_note": "какое это обсуждение Reddit, одной фразой",
  "accent_color": "#RRGGBB (из палитры, по теме истории)",
  "parts": [
    {
      "part": 1,
      "start_idx": 0,
      "end_idx": 12,
      "summary": "о чём эта часть, одно предложение",
      "cliffhanger": "последняя мысль части, почему хочется следующую"
    }
  ]
}

Никакого текста кроме JSON."""


def _transcript_json_files() -> list[Path]:
    return sorted(TRANS.glob("*.json"))


def _has_instruction(stem: str) -> bool:
    return (INSTR / (stem + ".json")).is_file()


def _payload_for(transcript: dict) -> str:
    """Компактный текст с таймкодами для модели."""
    segs = transcript.get("segments") or []
    lines = []
    for i, s in enumerate(segs):
        lines.append(f"[{i}] {s['start']:.1f}-{s['end']:.1f}: {s['text']}")
    return "\n".join(lines)


def call_jetapi(system: str, user: str) -> str:
    """Один вызов chat.completions через JetAPI (совместим с OpenAI API)."""
    import requests  # ленивый импорт
    key = common.api_key(CFG)
    if not key:
        raise RuntimeError("JETAPI_API_KEY не задан в окружении")
    base = JET["base_url"].rstrip("/")
    url = base + "/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    body = {
        "model": JET["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": JET.get("temperature", 0.3),
        "max_tokens": int(JET.get("max_tokens", 20000)),
    }
    # MiniMax/M3.1-Flash: снижаем "размышления", иначе весь лимит уходит
    # в reasoning_content, а content остаётся пустым (обрезается).
    effort = JET.get("reasoning_effort")
    if effort:
        body["reasoning_effort"] = effort
    retries = int(JET.get("max_retries", 3))
    last_err = None
    for attempt in range(retries):
        try:
            r = requests.post(url, headers=headers, json=body,
                              timeout=int(JET.get("timeout_sec", 120)))
            if r.status_code == 200:
                data = r.json()
                choices = data.get("choices") or []
                if not choices:
                    last_err = f"нет choices в ответе: {r.text[:300]}"
                    log.warning("[jetapi] попытка %d: %s", attempt + 1, last_err)
                    time.sleep(2 * (attempt + 1))
                    continue
                msg = choices[0].get("message") or {}
                content = (msg.get("content") or "").strip()
                if not content:
                    reasoning = (msg.get("reasoning_content") or "")[:200]
                    last_err = (f"пустой content (finish={choices[0].get('finish_reason')}, "
                                f"reasoning={reasoning!r})")
                    log.warning("[jetapi] попытка %d: %s", attempt + 1, last_err)
                    time.sleep(2 * (attempt + 1))
                    continue
                return content
            last_err = f"HTTP {r.status_code}: {r.text[:300]}"
            log.warning("[jetapi] попытка %d: %s", attempt + 1, last_err)
        except Exception as e:
            last_err = str(e)
            log.warning("[jetapi] попытка %d: %s", attempt + 1, e)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"JetAPI failed: {last_err}")


def parse_json_from_text(text: str) -> dict:
    """Достать JSON из ответа модели (убираем ```json ... ``` если есть)."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]
        if t.endswith("```"):
            t = t[:-3]
        t = t.strip()
    idx = t.find("{")
    if idx > 0:
        t = t[idx:]
    if not t:
        raise ValueError("пустой ответ модели")
    try:
        return json.loads(t)
    except Exception:
        pass
    # fallback: найти JSON-объект по балансу скобок
    start = t.find("{")
    if start < 0:
        raise ValueError(f"в ответе модели нет JSON: {text[:300]!r}")
    depth = 0
    for i in range(start, len(t)):
        if t[i] == "{":
            depth += 1
        elif t[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(t[start:i + 1])
                except Exception:
                    break
    raise ValueError(f"не удалось распарсить JSON: {text[:300]!r}")


def _part_duration(part: dict) -> float:
    return sum(max(0.0, float(s["end"]) - float(s["start"]))
               for s in (part.get("segments_to_keep") or []))


def _phrase_rows(transcript_segments: list[dict] | None) -> list[dict]:
    rows = []
    for s in transcript_segments or []:
        text = (s.get("text") or "").strip()
        try:
            a, b = float(s["start"]), float(s["end"])
        except (TypeError, ValueError):
            continue
        if text and b > a + 0.05:
            rows.append({"start": a, "end": b, "text": text})
    rows.sort(key=lambda r: r["start"])
    return rows


def _main_span(part: dict) -> tuple[float, float] | None:
    """Один непрерывный кусок. Разрозненные прыжки по времени отбрасываются."""
    spans = []
    for s in part.get("segments_to_keep") or []:
        try:
            a, b = float(s["start"]), float(s["end"])
        except (TypeError, ValueError):
            continue
        if b > a:
            spans.append((a, b))
    if not spans:
        return None
    spans.sort()
    clusters: list[list[float]] = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= clusters[-1][1] + 3.0:
            clusters[-1][1] = max(clusters[-1][1], b)
        else:
            clusters.append([a, b])
    clusters.sort(key=lambda s: s[1] - s[0], reverse=True)
    return clusters[0][0], clusters[0][1]


def _snap_start(t: float, rows: list[dict]) -> float:
    for row in rows:
        if row["start"] - 0.2 <= t <= row["end"] + 0.15:
            return row["start"]
        if row["start"] > t:
            return row["start"]
    return rows[-1]["start"] if rows else t


def _snap_end(t: float, rows: list[dict]) -> float:
    prev = rows[0]["end"] if rows else t
    for row in rows:
        if row["start"] - 0.05 <= t <= row["end"] + 0.25:
            return row["end"]
        if row["start"] > t:
            return prev
        prev = row["end"]
    return prev


def _next_row(t: float, rows: list[dict]) -> dict | None:
    for row in rows:
        if row["start"] >= t - 0.05:
            return row
    return None


def _sentence_end(text: str) -> bool:
    return text.rstrip().endswith((".", "!", "?", "…"))


def _is_junk(text: str) -> bool:
    t = (text or "").lower().replace("ё", "е")
    return any(k in t for k in (
        "дурифип", "дури фип", "дуриф", "реферальн", "редактор субтитров",
        "корректор", "промокод", "бесплатных дня", "любимый сайт",
    ))


def _junk_intervals(rows: list[dict]) -> list[tuple[float, float]]:
    """Реклама идёт одним блоком: строки между срабатываниями тоже выкидываем."""
    hits = [i for i, row in enumerate(rows) if _is_junk(row["text"])]
    if not hits:
        return []
    groups: list[list[int]] = [[hits[0]]]
    for idx in hits[1:]:
        if rows[idx]["start"] - rows[groups[-1][-1]]["end"] < 30:
            groups[-1].append(idx)
        else:
            groups.append([idx])
    spans: list[tuple[float, float]] = []
    for group in groups:
        start = rows[group[0]]["start"]
        end = rows[group[-1]]["end"]
        # Договорить последнюю фразу рекламы до точки, но не захватывать
        # следующее предложение. Границу нельзя двигать вместе с каждой
        # фразой — иначе съедается весь ролик.
        limit = end + 8
        k = group[-1] + 1
        while k < len(rows) and rows[k]["start"] <= limit:
            if rows[k]["start"] - rows[k - 1]["end"] > 0.8:
                break
            if _sentence_end(rows[k - 1]["text"]):
                break
            end = rows[k]["end"]
            k += 1
            if _sentence_end(rows[k - 1]["text"]):
                break
        spans.append((start, end))
    return spans


def _row_junk(row: dict, rows: list[dict]) -> bool:
    if _is_junk(row["text"]):
        return True
    mid = (float(row["start"]) + float(row["end"])) / 2
    for a, b in _junk_intervals(rows):
        if a - 0.05 <= mid <= b + 0.05:
            return True
        # Короткий выкрик сразу после рекламы («Эй!») — это выход из ролика, не сюжет.
        if 0 <= float(row["start"]) - b <= 3 and len((row["text"] or "").split()) <= 3:
            return True
    return False


def _pack_range(a: float, b: float, rows: list[dict]) -> list[tuple[float, float, str]]:
    """Режет непокрытый кусок на части по границам предложений, около 70–90 секунд."""
    chunk = [r for r in rows if r["end"] > a + 0.2 and r["start"] < b - 0.2 and not _row_junk(r, rows)]
    if not chunk:
        return []
    packs: list[tuple[float, float, str]] = []
    start = max(a, chunk[0]["start"])
    last_sentence = None
    prev_end = start
    for row in chunk:
        if row["start"] >= b - 0.2:
            break
        prev_end = min(row["end"], b)
        if _sentence_end(row["text"]):
            last_sentence = prev_end
        length = prev_end - start
        if length >= 72 and last_sentence and last_sentence - start >= 60:
            packs.append((start, last_sentence, row["text"]))
            nxt = _next_row(last_sentence + 0.05, rows)
            if not nxt or nxt["start"] >= b - 1:
                start = b
                break
            start = nxt["start"]
            last_sentence = None
        elif length >= 100 and last_sentence:
            packs.append((start, last_sentence, row["text"]))
            nxt = _next_row(last_sentence + 0.05, rows)
            start = nxt["start"] if nxt else b
            last_sentence = None
    if b - start > 12:
        end = _snap_end(min(prev_end, b), rows)
        if end - start > 12:
            tail = next((r["text"] for r in reversed(chunk) if r["end"] <= end + 0.2), "")
            packs.append((start, end, tail))
    return packs


def _cover_gaps(parts: list[dict], rows: list[dict]) -> list[dict]:
    """Начало ролика и дыры между частями тоже собираются целыми фразами."""
    if not parts:
        spans = _pack_range(rows[0]["start"], rows[-1]["end"], rows)
        return [_blank_part(a, b, text) for a, b, text in spans]
    covered = sorted((p["_a"], p["_b"]) for p in parts)
    gaps: list[tuple[float, float]] = []
    cursor = rows[0]["start"]
    for a, b in covered:
        if a - cursor > 12:
            gaps.append((cursor, a))
        cursor = max(cursor, b)
    if rows[-1]["end"] - cursor > 12:
        gaps.append((cursor, rows[-1]["end"]))
    extra = []
    for a, b in gaps:
        for start, end, text in _pack_range(a, b, rows):
            extra.append(_blank_part(start, end, text))
    if not extra:
        return parts
    return sorted(parts + extra, key=lambda p: p["_a"])


def _excise_junk(parts: list[dict], rows: list[dict]) -> list[dict]:
    """Реклама и титры вырезаются из части, даже если стоят в середине интервала."""
    out: list[dict] = []
    for part in parts:
        a, b = part["_a"], part["_b"]
        junk = [
            r for r in rows
            if r["end"] > a + 0.3 and r["start"] < b - 0.2 and _row_junk(r, rows)
        ]
        if not junk:
            out.append(part)
            continue
        cut = junk[0]["start"]
        before = [
            r for r in rows
            if r["end"] <= cut + 0.05 and r["end"] > a + 5 and not _row_junk(r, rows)
        ]
        if before and before[-1]["end"] - a >= 12:
            piece = dict(part)
            piece["_b"] = before[-1]["end"]
            out.append(piece)
        after_rows = [
            r for r in rows
            if r["start"] >= junk[-1]["end"] - 0.2 and r["end"] <= b + 0.35 and not _row_junk(r, rows)
        ]
        if after_rows and after_rows[-1]["end"] - after_rows[0]["start"] >= 12:
            piece = dict(part)
            piece["_a"] = after_rows[0]["start"]
            piece["_b"] = after_rows[-1]["end"]
            out.append(piece)
    cleaned: list[dict] = []
    for part in out:
        if cleaned:
            prev = cleaned[-1]
            gap = part["_a"] - prev["_b"]
            short = part["_b"] - part["_a"] < 40
            if short and 0 <= gap < 8 and part["_b"] - prev["_a"] <= 110:
                prev["_b"] = part["_b"]
                if part.get("cliffhanger"):
                    prev["cliffhanger"] = part["cliffhanger"]
                continue
        cleaned.append(part)
    return cleaned


def _finish_open_cuts(parts: list[dict], rows: list[dict]) -> list[dict]:
    """Если фраза оборвана на границе, часть дотягивается до конца предложения."""
    i = 0
    while i < len(parts):
        part = parts[i]
        row = next((r for r in rows if abs(r["end"] - part["_b"]) < 0.45), None)
        if row and not _sentence_end(row["text"]):
            found = None
            for r in rows:
                if r["start"] < part["_b"] - 0.2:
                    continue
                if r["end"] > part["_b"] + 14 or r["end"] - part["_a"] > 120:
                    break
                if _sentence_end(r["text"]) and not _row_junk(r, rows):
                    found = r["end"]
                    break
            if found and found > part["_b"] + 0.2:
                part["_b"] = found
                if i + 1 < len(parts) and parts[i + 1]["_a"] < found - 0.2:
                    nxt = _next_row(found + 0.05, rows)
                    room = nxt and nxt["start"] < parts[i + 1]["_b"] - 15
                    if room:
                        parts[i + 1]["_a"] = nxt["start"]
                    else:
                        part["_b"] = max(part["_b"], parts[i + 1]["_b"])
                        parts.pop(i + 1)
                        continue
        i += 1
    return [p for p in parts if p["_b"] - p["_a"] >= 12]


def _blank_part(a: float, b: float, last_line: str) -> dict:
    return {
        "_a": a,
        "_b": b,
        "title": "",
        "hook": "",
        "summary": "",
        "cliffhanger": last_line,
        "segments_to_keep": [],
        "segments_to_cut": [],
    }


_AGE = re.compile(r"^(мне|нам)\s+\d{1,2}\b", re.IGNORECASE)
_SPEAKER = re.compile(
    r"^(я\s+(работаю|милиниал|миллиниал|поздний|представитель|чар\b|и\s+чар|занимаюсь|нанимал|нанимаю)|"
    r"если коротко)",
    re.IGNORECASE,
)
# Продолжение той же реплики, а не новый человек.
_CONT = re.compile(
    r"^(и|а|но|потому|поэтому|это|впрочем|при этом|кроме того|в итоге|так что|"
    r"к тому|однако|потом|тогда|например|то есть)\b",
    re.IGNORECASE,
)


def _continuation(text: str) -> bool:
    return bool(_CONT.match((text or "").strip()))


def _new_voice(text: str) -> bool:
    t = (text or "").strip()
    return bool(_AGE.match(t) or _SPEAKER.match(t))


def _weak_end(text: str) -> bool:
    return len((text or "").split()) < 6


def _comment_groups(rows: list[dict]) -> list[list[dict]]:
    """Реплики разных людей. Новый человек — возраст, «я работаю» или пауза после точки."""
    clean = [r for r in rows if not _row_junk(r, rows)]
    if not clean:
        return []
    groups: list[list[dict]] = [[clean[0]]]
    for prev, cur in zip(clean, clean[1:]):
        gap = cur["start"] - prev["end"]
        fresh = _new_voice(cur["text"])
        paused = gap >= 0.8 and _sentence_end(prev["text"]) and not _continuation(cur["text"])
        jumped = gap > 6
        if fresh or paused or jumped:
            groups.append([cur])
        else:
            groups[-1].append(cur)
    return groups


# Новая история, а не ответ под предыдущим комментарием.
# Ведущий часто читает чужие реплики без паузы, поэтому граница — смысл захода.
_BRANCH = re.compile(
    r"^(?:"
    r"а\s+еще\s+(?:истори|загадк|один|комментар)|"
    r"еще\s+одн[ау]\s+истори|"
    r"на\s+самом\s+деле\s+разгадка|"
    r"следующ|"
    r"если\s+под\s+словом|"
    r"для\s+меня\s+эта|"
    r"я\s+бы\s+привел|"
    r"я,?\s+пожалуй|"
    r"без\s+сомнения|"
    r"бессомнен|"
    r"недавно\s+(?:вышел|вышла|была|было)|"
    r"что\s+же\s+на\s+самом\s+деле|"
    r"что\s+\S+\s+была\s+разгадана|"
    r"лично\s+мне|"
    r"какая\s+величайшая|"
    r"тунгусск|"
    r"электричество\b|"
    r"загадка\b|"
    r"это\s+не\s+совсем\s+загадка|"
    r"до\s+сих\s+пор\s+не\s+укладывается"
    r")",
    re.IGNORECASE,
)
_TURN = re.compile(
    r"^(?:а\s+теперь|однако|но\s+затем|в\s+итоге|оказалось|и\s+вот|и\s+тут|"
    r"вдруг|спустя|потом|апдейт|обновлени|"
    r"на\s+следующ|"
    r"через\s+(?:неделю|месяц|пару|несколько))\b",
    re.IGNORECASE,
)
_OUTRO = re.compile(r"спасибо\s+за\s+просмотр|подписывай", re.IGNORECASE)


def _branch_start(text: str, branch_age: float = 999.0) -> bool:
    t = (text or "").strip().lower().replace("ё", "е")
    if _OUTRO.search(t):
        return False
    # «А ещё история…» — новая ветка, хотя и начинается с «а».
    if _BRANCH.match(t) or _new_voice(t):
        return True
    if _continuation(t):
        return False
    # «В 1964 году астроном…» часто начинает новую историю,
    # но та же формула внутри только что начатого рассказа — нет.
    if branch_age >= 40 and re.match(r"в\s+(?:1[6-9]\d{2}|20\d{2})\s+году\b", t):
        return True
    return False


def _sentence_units(chunk: list[dict]) -> list[list[dict]]:
    """Склеивает обрывки whisper до точки. «Что?» не становится границей."""
    units: list[list[dict]] = []
    buf: list[dict] = []
    for row in chunk:
        if buf and _branch_start(row["text"], 0) and (
            _sentence_end(buf[-1]["text"]) or len(" ".join(r["text"] for r in buf).split()) <= 3
        ):
            units.append(buf)
            buf = []
        buf.append(row)
        words = " ".join(r["text"] for r in buf).split()
        if _sentence_end(row["text"]) and len(words) >= 5:
            units.append(buf)
            buf = []
    if buf:
        if units and len(" ".join(r["text"] for r in buf).split()) <= 3:
            units[-1].extend(buf)
        else:
            units.append(buf)
    return units


def _split_branch(units: list[list[dict]]) -> list[tuple[float, float, str]]:
    """Ветку короче ~3,5 минут не трогаем. Длиннее — только по законченной фразе."""
    soft_max = float((CFG.get("video") or {}).get("part_max_sec") or 200)
    spans: list[tuple[float, float, str]] = []
    start = 0
    while start < len(units):
        t0 = units[start][0]["start"]
        t1 = units[-1][-1]["end"]
        if t1 - t0 <= soft_max + 40:
            spans.append((t0, t1, units[-1][-1]["text"]))
            break
        best: tuple[float, int] | None = None
        for i in range(start, len(units) - 1):
            rel = units[i][-1]["end"] - t0
            remain = t1 - units[i][-1]["end"]
            if rel < 110 or rel > soft_max or remain < 70:
                continue
            nxt = units[i + 1][0]["text"]
            if _continuation(nxt):
                continue
            score = -abs(rel - 160)
            if _TURN.match(nxt.strip().lower().replace("ё", "е")) or _branch_start(nxt):
                score += 40
            if best is None or score > best[0]:
                best = (score, i)
        if best is None:
            # Монолог без явного поворота всё равно режем по точке, ближе к 160 с.
            fallback: tuple[float, int] | None = None
            for i in range(start, len(units) - 1):
                rel = units[i][-1]["end"] - t0
                remain = t1 - units[i][-1]["end"]
                if rel < 100 or remain < 60:
                    continue
                if rel > soft_max:
                    break
                dist = abs(rel - 160)
                if fallback is None or dist < fallback[0]:
                    fallback = (dist, i)
            best = fallback
        if best is None:
            spans.append((t0, t1, units[-1][-1]["text"]))
            break
        cut = units[best[1]]
        spans.append((t0, cut[-1]["end"], cut[-1]["text"]))
        start = best[1] + 1
    return spans


def _is_water(text: str) -> bool:
    t = (text or "").strip().lower().replace("ё", "е")
    if _is_junk(text) or _OUTRO.search(t):
        return True
    if re.search(
        r"подписыв|поставьте лайк|поставь лайк|ставьте лайк|лайк этому|"
        r"ссылк\w* в описан|в комментариях под видео|не забудь посмотреть|"
        r"напиши,? какая|предыдущие ролики|на этом все",
        t,
    ):
        return True
    # Приветствие канала. «Всем привет, в комментариях меня просили…» — это уже история.
    if t.startswith("всем привет") and re.search(r"с вами|меня зовут|наш канал|это канал", t):
        return True
    if re.fullmatch(r"(пока|обнял|до завтра|всем пока)[.!?…]*", t):
        return True
    if re.fullmatch(r"(вот здесь[, ]*)?удачи[.!?…]*", t):
        return True
    return False


def _usable_units(rows: list[dict]) -> list[list[dict]]:
    clean = [
        r for r in rows
        if not _row_junk(r, rows)
        and not (r["text"] or "").strip().startswith("[")
        and not _is_water(r["text"])
    ]
    return _sentence_units(clean)


def _chunk_dur(chunk: list[list[dict]]) -> float:
    if not chunk:
        return 0.0
    return float(chunk[-1][-1]["end"]) - float(chunk[0][0]["start"])


def _atoms(units: list[list[dict]]) -> list[list[list[dict]]]:
    """Короткая ветка уходит в модель одной строкой. Длинная история — по фразам."""
    atoms: list[list[list[dict]]] = []
    for branch in _as_branches(units):
        if _chunk_dur(branch) >= 170 and len(branch) >= 6:
            atoms.extend([[unit] for unit in branch])
        else:
            atoms.append(branch)
    return atoms


def _as_branches(units: list[list[dict]]) -> list[list[list[dict]]]:
    if not units:
        return []
    branches: list[list[list[dict]]] = [[units[0]]]
    for unit in units[1:]:
        gap = unit[0]["start"] - branches[-1][-1][-1]["end"]
        age = unit[0]["start"] - branches[-1][0][0]["start"]
        if _branch_start(unit[0]["text"], age) or gap > 8:
            branches.append([unit])
        else:
            branches[-1].append(unit)
    return branches


def _target_count(total: float) -> int:
    """3–6 частей. Около четырёх минут на часть, но не короче минуты."""
    slots = int(total // 60)
    if slots <= 1:
        return 1
    if slots < 3:
        return slots
    return max(3, min(6, round(total / 250) or 3))


def _split_chunk(chunk: list[list[dict]]) -> tuple[list[list[dict]], list[list[dict]]] | None:
    """Длинную историю делит по фразе около середины. Обе стороны от 60 секунд."""
    if len(chunk) < 4 or _chunk_dur(chunk) < 130:
        return None
    t0 = float(chunk[0][0]["start"])
    t1 = float(chunk[-1][-1]["end"])
    mid = t0 + (t1 - t0) / 2
    best: tuple[float, int] | None = None
    for i in range(len(chunk) - 1):
        cut = float(chunk[i][-1]["end"])
        if cut - t0 < 60 or t1 - cut < 60:
            continue
        nxt = chunk[i + 1][0]["text"]
        score = -abs(cut - mid)
        low = nxt.strip().lower().replace("ё", "е")
        if _continuation(low):
            score -= 20
        elif _TURN.match(low) or _branch_start(nxt, 999):
            score += 30
        if best is None or score > best[0]:
            best = (score, i)
    if best is None:
        return None
    i = best[1]
    return chunk[: i + 1], chunk[i + 1 :]


def _merge_plan(chunks: list[list[list[dict]]], k: int) -> list[tuple[int, int]] | None:
    n = len(chunks)
    if k > n or k < 1:
        return None
    durs = [_chunk_dur(c) for c in chunks]
    prefix = [0.0]
    for d in durs:
        prefix.append(prefix[-1] + d)
    ideal = prefix[-1] / k
    inf = 1e18
    dp = [[inf] * (k + 1) for _ in range(n + 1)]
    prev = [[-1] * (k + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for i in range(1, n + 1):
        for p in range(1, min(k, i) + 1):
            for j in range(p - 1, i):
                if dp[j][p - 1] >= inf:
                    continue
                dur = prefix[i] - prefix[j]
                if dur < 60:
                    continue
                cost = dp[j][p - 1] + (dur - ideal) ** 2
                if cost < dp[i][p]:
                    dp[i][p] = cost
                    prev[i][p] = j
    if dp[n][k] >= inf:
        return None
    bounds = []
    i, p = n, k
    while p:
        j = prev[i][p]
        bounds.append(j)
        i, p = j, p - 1
    bounds.reverse()
    bounds.append(n)
    return [(bounds[i], bounds[i + 1]) for i in range(k)]


def _fill_to_count(chunks: list[list[list[dict]]], target: int) -> list[list[list[dict]]]:
    guard = 0
    while len(chunks) < target and guard < 8:
        guard += 1
        order = sorted(range(len(chunks)), key=lambda i: _chunk_dur(chunks[i]), reverse=True)
        done = None
        for i in order:
            parts = _split_chunk(chunks[i])
            if parts:
                done = (i, parts)
                break
        if not done:
            break
        i, (left, right) = done
        chunks = chunks[:i] + [left, right] + chunks[i + 1:]
    return chunks


def _constrain(chunks: list[list[list[dict]]]) -> list[list[list[dict]]]:
    chunks = [c for c in chunks if c]
    if not chunks:
        return []
    total = sum(_chunk_dur(c) for c in chunks)
    target = _target_count(total)
    chunks = _fill_to_count(chunks, target)
    if len(chunks) > target:
        grouped = None
        for k in range(target, 0, -1):
            grouped = _merge_plan(chunks, k)
            if grouped:
                break
        if grouped:
            chunks = [sum((chunks[a:b]), []) for a, b in grouped]
    changed = True
    while changed and len(chunks) > 1:
        changed = False
        for i, chunk in enumerate(chunks):
            if _chunk_dur(chunk) >= 60:
                continue
            if i == 0:
                j = 1
            elif i == len(chunks) - 1:
                j = i - 1
            else:
                j = i - 1 if _chunk_dur(chunks[i - 1]) <= _chunk_dur(chunks[i + 1]) else i + 1
            a, b = sorted((i, j))
            chunks = chunks[:a] + [chunks[a] + chunks[b]] + chunks[b + 1:]
            changed = True
            break
    while len(chunks) > 6:
        durs = [_chunk_dur(c) for c in chunks]
        i = min(range(len(chunks) - 1), key=lambda k: durs[k] + durs[k + 1])
        chunks = chunks[:i] + [chunks[i] + chunks[i + 1]] + chunks[i + 2:]
    # Слишком длинная ветка, если частей ещё меньше шести, делится на главы.
    guard = 0
    while len(chunks) < 6 and guard < 4:
        guard += 1
        long = [i for i, c in enumerate(chunks) if _chunk_dur(c) > 340]
        if not long:
            break
        i = max(long, key=lambda n: _chunk_dur(chunks[n]))
        parts = _split_chunk(chunks[i])
        if not parts:
            break
        left, right = parts
        chunks = chunks[:i] + [left, right] + chunks[i + 1:]
    slots = int(total // 60)
    want = 3 if slots >= 3 else slots
    guard = 0
    while len(chunks) < want and guard < 4:
        guard += 1
        grown = _fill_to_count(chunks, len(chunks) + 1)
        if len(grown) == len(chunks):
            break
        chunks = grown
    return _unmash(chunks)


def _split_mash(chunk: list[list[dict]]) -> tuple[list[list[dict]], list[list[dict]]] | None:
    """Подборку из нескольких веток режет по границе ветки, обе стороны от 60 секунд."""
    subs = _as_branches(chunk)
    if len(subs) < 2:
        return None
    t0 = float(chunk[0][0]["start"])
    t1 = float(chunk[-1][-1]["end"])
    mid = t0 + (t1 - t0) / 2
    best: tuple[float, int] | None = None
    used = 0
    for sub in subs[:-1]:
        used += len(sub)
        cut = float(sub[-1][-1]["end"])
        if cut - t0 < 60 or t1 - cut < 60:
            continue
        score = -abs(cut - mid)
        if best is None or score > best[0]:
            best = (score, used)
    if best is None:
        return None
    i = best[1]
    return chunk[:i], chunk[i:]


def _unmash(chunks: list[list[list[dict]]]) -> list[list[list[dict]]]:
    """Часть дольше семи минут из нескольких веток делится, чтобы не склеивать полролика."""
    guard = 0
    while guard < 5:
        guard += 1
        if not chunks:
            break
        i = max(range(len(chunks)), key=lambda n: _chunk_dur(chunks[n]))
        if len(_as_branches(chunks[i])) < 2 or _chunk_dur(chunks[i]) < 420:
            break
        if len(chunks) >= 6:
            pairs = [
                (k, _chunk_dur(chunks[k]) + _chunk_dur(chunks[k + 1]))
                for k in range(len(chunks) - 1)
                if k != i and k + 1 != i
            ]
            if not pairs:
                break
            k = min(pairs, key=lambda p: p[1])[0]
            chunks = chunks[:k] + [chunks[k] + chunks[k + 1]] + chunks[k + 2:]
            if k < i:
                i -= 1
        parts = _split_mash(chunks[i])
        if not parts:
            break
        left, right = parts
        chunks = chunks[:i] + [left, right] + chunks[i + 1:]
    return chunks


def _spans_of(chunk: list[list[dict]]) -> list[tuple[float, float]]:
    """Дырка внутри фразы (вырезанная реклама) не проигрывается."""
    rows = [row for unit in chunk for row in unit]
    if not rows:
        return []
    spans: list[tuple[float, float]] = []
    a = float(rows[0]["start"])
    b = float(rows[0]["end"])
    for row in rows[1:]:
        if float(row["start"]) - b > 3.0:
            spans.append((a, b))
            a = float(row["start"])
        b = float(row["end"])
    spans.append((a, b))
    return spans


def _chunks_from_model(atoms: list[list[list[dict]]], instr: dict | None) -> list[list[list[dict]]] | None:
    """Индексы модели — подсказка границ. Дыры и каша отбрасываются."""
    cuts = []
    for part in (instr or {}).get("parts") or []:
        if "start_idx" not in part or "end_idx" not in part:
            continue
        try:
            cuts.append((int(part["start_idx"]), int(part["end_idx"])))
        except (TypeError, ValueError):
            return None
    if not cuts or not atoms:
        return None
    cuts.sort()
    chunks: list[list[list[dict]]] = []
    covered = 0
    last = -1
    for a, b in cuts:
        a = max(0, min(len(atoms) - 1, a))
        b = max(a, min(len(atoms) - 1, b))
        if a <= last:
            return None
        chunk: list[list[dict]] = []
        for atom in atoms[a:b + 1]:
            chunk.extend(atom)
        chunks.append(chunk)
        covered += b - a + 1
        last = b
    if covered < len(atoms) * 0.55:
        return None
    return chunks


def _plan_parts(rows: list[dict], instr: dict | None = None) -> list[dict]:
    """3–6 частей от 60 секунд. Границы — ветки или главы одной истории."""
    units = _usable_units(rows)
    if not units:
        return []
    branches = _as_branches(units)
    # Подборка из многих веток режется локально: модель на длинном ролике
    # склеивает половину в одну часть и тратит лимит на хвост.
    # Одна-две длинные истории — наоборот, границы берём у модели.
    if len(branches) >= 8:
        chunks = _constrain(branches)
    else:
        hinted = _chunks_from_model(_atoms(units), instr)
        chunks = _constrain(hinted if hinted else branches)
    parts = []
    for chunk in chunks:
        spans = _spans_of(chunk)
        if not spans or sum(b - a for a, b in spans) < 12:
            continue
        parts.append({"spans": spans, "text": chunk[-1][-1]["text"]})
    return parts


def _ensure_topic(instr: dict, rows: list[dict]) -> None:
    title = (instr.get("title") or "").strip()
    if len(title.split()) >= 8:
        return
    chunk = []
    for row in rows[:4]:
        chunk.append(row["text"])
        if _sentence_end(row["text"]) and len(" ".join(chunk).split()) >= 8:
            break
    topic = " ".join(chunk).strip()
    if len(topic.split()) >= 8:
        instr["title"] = topic


def normalize_parts(instr: dict, transcript_segments: list[dict] | None = None) -> dict:
    """Сводит части к целым фразам: без обрыва посередине и без прыжков по времени.

    Короткое добирается целыми следующими фразами. Слишком длинное режется
    только на границе предложения. Середина чужого комментария не отрезается
    ради ровной минуты.
    """
    rows = _phrase_rows(transcript_segments)
    _ensure_topic(instr, rows)
    planned = _plan_parts(rows, instr) if rows else []
    if planned:
        merged = []
        for item in planned:
            spans = item["spans"]
            part = _blank_part(spans[0][0], spans[-1][1], item["text"])
            part["segments_to_keep"] = [
                {"start": round(a, 2), "end": round(b, 2)} for a, b in spans
            ]
            part["segments_to_cut"] = []
            part.pop("_a", None)
            part.pop("_b", None)
            merged.append(part)
        for i, part in enumerate(merged, 1):
            part["part"] = i
        total = len(merged)
        for part in merged:
            part["total"] = total
        instr["parts"] = merged
        durs = [round(_part_duration(p), 1) for p in merged]
        log.info("[analyze] части 3–6 по веткам: %s", durs)
        return instr
    parts = []
    for src in instr.get("parts") or []:
        span = _main_span(src)
        if not span:
            continue
        part = dict(src)
        part["_a"], part["_b"] = span
        parts.append(part)
    parts.sort(key=lambda p: p["_a"])

    shaped: list[dict] = []
    for part in parts:
        a = _snap_start(part["_a"], rows) if rows else part["_a"]
        b = _snap_end(part["_b"], rows) if rows else part["_b"]
        if shaped and a < shaped[-1]["_b"] - 0.3:
            nxt = _next_row(shaped[-1]["_b"] + 0.05, rows)
            if not nxt:
                continue
            a = nxt["start"]
            b = max(b, a)
        if b - a < 8:
            continue
        part["_a"], part["_b"] = a, b
        shaped.append(part)

    # Короткие части добирают следующие целые фразы, не залезая в следующую часть.
    for i, part in enumerate(shaped):
        limit = shaped[i + 1]["_a"] if i + 1 < len(shaped) else 1e9
        guard = 0
        while part["_b"] - part["_a"] < 60 and guard < 12:
            guard += 1
            nxt = _next_row(part["_b"] + 0.05, rows)
            if not nxt or nxt["start"] >= limit - 0.2:
                break
            if nxt["end"] - part["_a"] > 110 and part["_b"] - part["_a"] >= 45:
                break
            part["_b"] = nxt["end"]

    # Длиннее ~110 секунд — только на конце предложения, ближе к 80 секундам.
    final: list[dict] = []
    for part in shaped:
        a, b = part["_a"], part["_b"]
        if b - a <= 110 or not rows:
            final.append(part)
            continue
        inside = [r for r in rows if r["start"] >= a - 0.05 and r["end"] <= b + 0.05]
        cut = None
        for row in inside:
            rel = row["end"] - a
            if 68 <= rel <= 92 and _sentence_end(row["text"]):
                cut = row["end"]
        if cut is None:
            final.append(part)
            continue
        head = dict(part)
        head["_b"] = cut
        tail = dict(part)
        tail_row = _next_row(cut + 0.05, rows)
        if not tail_row or tail_row["start"] >= b - 8:
            final.append(part)
            continue
        tail["_a"] = tail_row["start"]
        tail["_b"] = b
        tail["hook"] = tail_row["text"]
        final.append(head)
        final.append(tail)

    merged: list[dict] = []
    for part in final:
        if merged:
            prev = merged[-1]
            gap = part["_a"] - prev["_b"]
            prev_len = prev["_b"] - prev["_a"]
            part_len = part["_b"] - part["_a"]
            combined = part["_b"] - prev["_a"]
            short_prev = prev_len < 55 and gap < 5 and combined <= 100
            short_tail = part_len < 42 and gap < 5 and combined <= 120
            if short_prev or short_tail:
                prev["_b"] = part["_b"]
                if part.get("cliffhanger"):
                    prev["cliffhanger"] = part["cliffhanger"]
                continue
        merged.append(part)

    if rows:
        merged = _cover_gaps(merged, rows)
        merged = _excise_junk(merged, rows)
        merged = _finish_open_cuts(merged, rows)

    for i, part in enumerate(merged, 1):
        part["segments_to_keep"] = [{
            "start": round(part["_a"], 2),
            "end": round(part["_b"], 2),
        }]
        part["segments_to_cut"] = []
        part["part"] = i
        part.pop("_a", None)
        part.pop("_b", None)
    total = len(merged)
    for part in merged:
        part["total"] = total
    instr["parts"] = merged

    durs = [round(_part_duration(p), 1) for p in merged]
    log.info("[analyze] части после сборки границ: %s", durs)
    return instr


def _compact_payload(atoms: list[list[list[dict]]]) -> str:
    """Короткий список для модели: ветка целиком или фраза длинной истории."""
    lines = []
    for i, atom in enumerate(atoms):
        text = " ".join(row["text"] for unit in atom for row in unit)
        words = text.split()
        if len(atom) > 1 and len(words) > 28:
            text = " ".join(words[:18]) + " … " + " ".join(words[-12:])
        dur = _chunk_dur(atom)
        lines.append(f"[{i}] {dur:.0f}s {text}")
    return "\n".join(lines)


def analyze(transcript_path: Path) -> dict | None:
    data = json.loads(transcript_path.read_text(encoding="utf-8"))
    rows = _phrase_rows(data.get("segments") or [])
    atoms = _atoms(_usable_units(rows))
    user_text = _compact_payload(atoms)
    if not user_text.strip():
        log.warning("[analyze] пустая транскрибация: %s", transcript_path.name)
        return None
    log.info("[analyze] отправляю в модель: %s (%d строк, %d символов)",
             transcript_path.name, len(atoms), len(user_text))
    resp = call_jetapi(SYSTEM_PROMPT, user_text)
    instr = parse_json_from_text(resp)
    instr = normalize_parts(instr, data.get("segments") or [])
    return instr


def main() -> int:
    key = common.api_key(CFG)
    if not key:
        log.error("JETAPI_API_KEY не задан. Экспортируйте ключ и повторите.")
        return 2
    files = _transcript_json_files()
    log.info("вход: %d транскрипций", len(files))
    done = 0
    failed = 0
    for tf in files:
        if _has_instruction(tf.stem):
            continue
        try:
            instr = analyze(tf)
        except Exception as e:
            failed += 1
            log.error("[analyze] ошибка %s: %s", tf.name, e)
            continue
        if instr is None:
            failed += 1
            continue
        instr["_source"] = tf.stem
        (INSTR / (tf.stem + ".json")).write_text(
            json.dumps(instr, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        done += 1
        log.info("[analyze] инструкция готова: %s (%d частей)", tf.stem,
                 len(instr.get("parts") or []))
    log.info("=== итог: инструкций %d ===", done)
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
