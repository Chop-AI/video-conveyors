# Пример: нарративный конвейер

Готовый цикл, на котором собирались ролики ShadowMind и BrainForge.
Сценарий превращается в озвучку, кадры и смонтированный ролик 16:9 плюс шорт 9:16.

В архиве нет ключей, аккаунтов и готовых видео. Это код и один учебный сценарий.

## Как устроено

1. `module_prepare.py` берёт пакет из `scripts_inbox` и готовит проект в `input_work`.
2. `module_generate.py` рисует кадры через Google Flow (useapi.net) и переносит полный пакет в `input`.
3. `module_montage.py` собирает длинное видео и шорт в `Ready_Videos`.

Учебный пакет уже лежит в `scripts_inbox/example-package.txt`. Образец формата — `package.example.txt`.

## Запуск

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Открой `flow_accounts.json` и впиши свой токен useapi.net, почту Google Flow и id персонажей.
Картинки персонажей Julian и Marcus лежат в `characters/`.

Дальше из папки проекта:

```powershell
python module_prepare.py
python module_generate.py
python module_montage.py
```

Фоновую музыку положи в `bgm` (mp3). Без неё монтаж длинного ролика может остановиться.

`run_pipeline.py` — старый цельный запуск через отдельный хостинг. Для примера достаточно трёх модулей выше.
