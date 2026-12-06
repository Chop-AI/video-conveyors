# Konveir 6 — русские Reddit-истории (Апвоут / Тучный жаб) → TikTok / Reels

Вертикальные ролики 9:16 длительностью 60–90 сек (для монетизации TikTok).
История нарезается на части с сохранением смысла и интриги, голос из оригинала,
поверх — залипательное фоновое видео.

## Принцип

1. **Находим** интересные ролики на каналах (обход канала → эвристика → модель).
2. **Скачиваем** только аудио (минимальная нагрузка).
3. **Транскрибируем** через whisper.cpp (CPU).
4. **Анализируем** транскрибацию моделью через JetAPI → получаем инструкцию нарезки.
5. **Собираем** ролик: режем аудио, лёгкие эффекты, залипательный фон, рендер (libx264).
6. **Сохраняем** в `ready_videos/` с полными метаданными.

## Структура папок

```
raw_audio/       скачанное аудио историй (.wav + .json sidecar)
raw_backgrounds/ залипательные фоновые видео (.mp4)
transcripts/     транскрибации (.json + .srt)
instructions/    инструкции нарезки от модели (.json)
work/            промежуточные собранные части
ready_videos/    финальные ролики + metadata.json
archive/         отработанное
models/          модели whisper.cpp
bin/             бинарники (whisper-cli.exe)
sources_state/   состояние (уже виденные ID каналов/фонов)
modules/         код конвейра
logs/            логи
```

## Установка зависимостей

### 1. whisper.cpp (бинарник + модель)

> ✅ **Уже установлено** в этом проекте (bin/ и models/). Ниже — как это делалось,
> на случай переустановки.

Скачать бинарник `whisper-bin-x64.zip` (Windows x64, CPU-only) из релизов:
https://github.com/ggml-org/whisper.cpp/releases
(файлы лежат внутри папки `Release/` — нужно достать их содержимое в `bin/`).

Модель (small, ~466 МБ — баланс точности/скорости на CPU):
https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin
→ в `models\ggml-small.bin`

> ⚠️ Важно: `Expand-Archive` в PowerShell может «успешно» распаковать zip,
> но файлы не появятся (молчаливое удаление). Если это случилось — распаковывай
> через .NET:
> ```powershell
> Add-Type -AssemblyName System.IO.Compression.FileSystem
> [System.IO.Compression.ZipFile]::ExtractToDirectory("$env:TEMP\whisper-bin-x64.zip", "bin")
> # потом перенести содержимое подпапки Release\ на уровень выше
> ```

> Для лучшей точности русской речи можно взять `ggml-medium.bin` (~1.5 ГБ),
> но на i5-3470 это заметно медленнее. small — разумный старт.

### 2. JetAPI ключ

Способ A (рекомендую, надёжнее): положить ключ в файл `secrets.json`
(он уже добавлен в `.gitignore` — не попадёт в git):

```json
{
  "JETAPI_API_KEY": "sk-..."
}
```

Способ B: через переменную окружения:

```powershell
$env:JETAPI_API_KEY = "sk-..."
```

> Важно: переменная окружения видна только в том терминале, где её задали.
> Если запускаешь `run_all.py` из другого места — используй `secrets.json`.

### 3. requests (для module3)

```powershell
python -m pip install requests
```

## Запуск (строго последовательно, один модуль за раз)

```powershell
python modules\module1_sources.py
python modules\module2_transcribe.py
python modules\module3_analyze.py
python modules\module4_assemble.py
python modules\module5_ready.py
```

Можно запустить весь цикл одной командой:

```powershell
& "run_all.py"
```

## Идентификация роликов в профиле

Каждый ролик лежит в папке вида `История__partNN/` с `metadata.json`, где:
- `story_title` — название всей истории;
- `part` / `total` / `part_label` — какая это часть;
- `source_note` — из какого обсуждения/канала;
- `hook`, `summary`, `cliffhanger` — для публикации и порядка в профиле;
- `caption_for_post` — готовый текст для поста.

## Этот пример

Секреты, аудио, фоны, модель whisper и готовые ролики сюда не входили.
Ключ модели положи в `secrets.json` по образцу `secrets.json.example`.
ffmpeg и ffprobe должны быть в PATH. Whisper скачивается по инструкции выше, в `bin/` и `models/`.
Запуск всего цикла: `python run_all.py`.
