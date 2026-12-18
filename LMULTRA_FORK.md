# LMUltra в форке LMU-Telemetry-Lab (Phase 11)

Добавлен библиотечный слой проекта **LMUltra** — перенос без изменения
существующих файлов upstream.

## Что добавлено

- `backend/lmultra/` — движок LMUltra:
  - **Адаптеры**: `adapters/duckdb.py`, `adapters/motec.py`, `adapters/svm.py`,
    `adapters/shared_memory.py` (плюс `MockLiveTelemetryReader` для тестов).
  - **Аналитика**: стиль пилота (`telemetry_analyzer.py`), сегментация кругов
    (`lap_segmentation.py`), `sector_analysis.py`, `setup_advisor.py`,
    отчёты (`report.py` — JSON/Markdown), `channel_mapping.py`, `models.py`,
    `cli.py`, синтетический генератор (`synthetic/generator.py`).
  - **Live-стек**: `live_buffer.py`, `live_timing.py`, `live_splits.py`,
    `live_engine.py`, `live_log.py`, `live_overlay.py`, `overlay_render.py`,
    `overlay_window.py`, `live_runner.py`.
  - **Vendor**: `vendor/pyRfactor2SharedMemory/` (MIT, © 2021 Tony Whitley,
    файл `License.txt` включён).
- `backend/tests_lmultra/` — тесты пакета (21 файл, 339 тестов).
- `backend/requirements-lmultra.txt` — реальные не-stdlib зависимости:
  `duckdb`, `psutil` (опционально); `ldparser` — опциональный шов
  (gotzl/ldparser, ставится через `pip install git+https://github.com/gotzl/ldparser`).

## Как запустить тесты

```bash
cd backend
C:/LLM_stuff/python/3.15.3/python.exe -m pytest tests_lmultra -q
```

Ожидание: **339 passed**. `conftest.py` в `tests_lmultra/` добавляет каталог
`backend` в `sys.path`, поэтому пакет `lmultra` виден без установки
(никакого `pip install` не требуется).

## Лицензия

Проект распространяется под **MIT**.

- Оригинал upstream: [rabbit20031225/LMU-Telemetry-Lab](https://github.com/rabbit20031225/LMU-Telemetry-Lab)
- Наш код (форк): [TheRealMidWay/LMU-Telemetry-Lab](https://github.com/TheRealMidWay/LMU-Telemetry-Lab)
- Vendor-компонент `pyRfactor2SharedMemory` — MIT © 2021 Tony Whitley (см.
  `backend/lmultra/vendor/pyRfactor2SharedMemory/License.txt`).

## Статус интеграции

- Калибровка, пороги и особенности shared memory LMU — в
  [`docs/lmultra_calibration_and_quirks.md`](docs/lmultra_calibration_and_quirks.md).
- **UI-интеграция — следующий этап** (FastAPI-роуты, вкладки фронтенда).
  На этом этапе `backend/app`, `backend/main.py`, `frontend/` и `desktop/`
  не изменялись.
- Существующие файлы upstream не правились; добавлены только новые файлы
  (`backend/lmultra/`, `backend/tests_lmultra/`, `backend/requirements-lmultra.txt`,
  этот файл).