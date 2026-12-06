# Пример: мемный конвейер

Собирает вертикальные подборки из коротких клипов для двух каналов, MemeMotion и VoidMemes.
Между клипами ставится короткая заставка канала, сверху — полупрозрачный знак.

В архиве нет токенов Telegram и нет самих мемов.

## Как устроено

1. Положи клипы в `input_memes`, либо пусть их скачает бот `modules/module1_tg_bot.py`.
2. `modules/module2_editor.py` набирает пачку примерно на 40 секунд и собирает шорт.
3. Готовый файл появляется в `output_ready/MemeMotion` или `output_ready/VoidMemes`.
4. `modules/module3_tg_sender.py` отправляет его в личный чат.

Каналы чередуются. Рендер ограничен двумя потоками, чтобы не занимать весь процессор.

## Запуск

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

В `modules/module1_tg_bot.py` впиши токен бота, который принимает клипы.
В `modules/module3_tg_sender.py` впиши токен бота-отправителя и свой числовой chat id.

Проверка без бота: скопируй несколько mp4 в `input_memes` и запусти

```powershell
python modules\module2_editor.py
```

Нужны файлы заставок в `assets`. Они уже в архиве.
