# LMUltra: калибровка, пороги и особенности LMU

Справочник технических фактов, накопленных при разработке движка **LMUltra**
(пакет `backend/lmultra`). Дополняет [`LMULTRA_FORK.md`](../LMULTRA_FORK.md).

---

## 1. Вендоринг зависимостей и тесты

- **`pyRfactor2SharedMemory`** (MIT © 2021 Tony Whitley) — отсутствует на PyPI,
  вендорен в `backend/lmultra/vendor/pyRfactor2SharedMemory/` (`License.txt` включён).
- **`ldparser`** (gotzl/ldparser) — отсутствует на PyPI; опциональный шов в
  `adapters/motec.py`: `pip install git+https://github.com/gotzl/ldparser`.
- Тесты (**339**) работают на **mock/синтетике**, живой shared memory не нужен:
  `MockLiveTelemetryReader`, `synthetic/generator.py`, фикстуры `.svm`
  (`backend/fixtures/setup_1.2.svm`, `setup_1.4.svm`).
- Запуск: `cd backend && python -m pytest tests_lmultra -q`
  (`tests_lmultra/conftest.py` добавляет `backend/` в `sys.path`, `pip install` не нужен).

## 2. Эталон калибровки

- Запись LMU: **`Algarve International Circuit_R_2026-11-29T21_00_59Z.duckdb`**
  (Algarve / Portimao), класс **LMGT3 (`CarClass=GT3`)**, 152 канала, таблица `Lap` = 10.
- Лучший круг — №3: **1:45.680** (105.680 с): S1 22.431 / S2 37.854 / S3 45.395;
  `worst_sector = 3`.

## 3. Знак «G Force Lat»

- Знак канала `G Force Lat` **варьируется по записям** (не по машине/классу) →
  глобальная инверсия недопустима.
- Авто-детект: `channel_mapping._detect_lat_sign` — знаковая корреляция
  `sign(steering) ~ sign(lat)` на устойчивых поворотах (|lat| > `_SIGN_LAT_MIN_G = 0.8` G,
  |steering| > `_SIGN_STEER_MIN`), с yaw-прокси; см. `channel_mapping.py`.

## 4. Калиброванные пороги (`telemetry_analyzer.py`)

- `COUNTER_STEER_MIN_YAW = 15.0` (deg/s) — порог yaw для counter-steer (физичный занос GT3).
- `THROTTLE_RATE_WINDOW_S = 0.2` с — окно для rate дросселя (~5/с).
- Детекция поворотов (закрыто): гистерезис `STEER_ENTRY_THRESHOLD = 40°` /
  `STEER_EXIT_THRESHOLD = 20°` + `CORNER_MIN_DURATION_MS = 300` мс →
  ~14 поворотов/круг Portimao (было 248 при пороге 30° без гистерезиса).

## 5. Шины: знак `avg_spread`

- `avg_spread` = среднее по 4 колёсам (T outer − T inner), °C.
- Отрицательный знак = **внутренняя кромка горячее внешней** — не баг, физически корректен.
- Используется в `setup_advisor.py` (секция E) и `report.py`.

## 6. Особенности shared memory LMU (структуры rF2)

- **`mLastSector1` / `mLastSector2` во время круга пусты (None)** → `current_sector_time`
  из них не построить; секторное время считает `live_splits.LiveSplitsTracker`
  по переходам `scoring.sector` и `TelemetrySample.time` (`mElapsedTime`).
- **`mTimeIntoLap` (`current_lap_time`) — не часы, а дистанционная оценка**:
  растёт пропорционально дистанции (за круг 118.6 с набрал 105.39; при остановке
  машины v=0 стоит; шаг ~0.2 с; максимум ~105.4 с совпадает с лучшим кругом эталона).
  Таймер круга считаем сами: `session_time − lap_start_time` по `mElapsedTime`.
- Сентинелы: `mBestLapTime` / `mBestSector1` / `mBestSector2` / `mLastLapTime`
  бывают `-1.0` (или `0.0`); `mTimeIntoLap` в гараже бывает < 0 →
  санитизация `live_timing._sanitize` (`<=0 → None`, для current `0.0` допустим).
- `mSector` (raw → канон): `{0: 3, 1: 1, 2: 2}` (поправка маппинга).
- `lap_number` (`mLapNumber`) растёт на ~0.2 с **раньше**, чем `sector` становится 1 →
  граница круга — по переходу `sector 3→1`, а не по `lap_number`.
- Маппинг: `last_lap_time←mLastLapTime`, `best_lap_time←mBestLapTime`,
  `last_sector2←mLastSector2−mLastSector1`, `best_sector2←mBestSector2−mBestSector1`,
  `in_pits←mInPits`, `on_track←SimInfoAPI.isOnTrack()`.

## 7. Live-стек и хинты

- Цепочка: `adapters/shared_memory.LiveTelemetryReader` → `live_buffer` (кольцо 1500)
  → `live_timing.compute_live_timing` → `live_splits.LiveSplitsTracker`
  → `live_overlay.build_overlay_state` → `overlay_render` (HTML).
- Сплиты: S1 = S1_замер − `best_sector1` (видна весь S2);
  S2 = (S1+S2) − (best_s1+best_s2) (видна весь S3);
  в S1 нового круга — дельта круга (`last − best`); сброс в пит/гараж.
- Пороги хинтов: `HINT_GOOD_DELTA = −0.05`, `HINT_WARN_DELTA = 0.30` с
  (`live_overlay.py`).
- Тикер 20 Гц, meta-refresh 0.5 с, JSONL-лог (`live_log.LiveSessionLogger`) — всегда;
  фактический шаг `sample.time` 0.06–0.08 с (≈16.4 Гц). Пример из боевого лога:
  S1 = 24.20 при best 24.13 → «S1: +0.07 с»; таймер круга 118.47 против scoring 118.44.

## 8. История: от отдельного LMUltra к форку

- Фазы 1–10 (**339 тестов**): адаптеры (duckdb/motec/svm/shared-memory), аналитика
  стиля, сегментация кругов, секторные потери, setup_advisor, отчёты,
  live-стек (shm, буфер, timing, сплиты, HTTP, тикер+JSONL, Edge-окно).
- Исходный проект: `C:\LLM_stuff\work\lmultra` (пакет `lmultra`; `PROJECT_STATE.md`,
  `ARCHITECTURE.md`, `PROJECT_LOG.md`).
- 16.12.2026: решено отказаться от безрамочного Edge-окна (`--window` +
  `overlay_window.py`: Edge `--app` + Win32 TOPMOST/LAYERED/TRANSPARENT/NOACTIVATE) —
  окно показывало first-run приветствие Edge и рамку с кнопками — и встраиваться
  в UI **LMU-Telemetry-Lab** (FastAPI + TS/Vite + Electron).
- 17.12.2026: форк **`TheRealMidWay/LMU-Telemetry-Lab`** (от rabbit20031225/LMU-Telemetry-Lab,
  upstream v1.5.3 = `8dd3302`), релиз **`v1.0.0-lmultra`** (коммит `4cd2699`):
  `backend/lmultra/`, `backend/tests_lmultra/` (339 тестов),
  `backend/requirements-lmultra.txt`, `backend/fixtures/`, `LMULTRA_FORK.md`.
- Статус: **ждём ТЗ пользователя по HUD** (технологии + подразделы телеметрии);
  UI-интеграция (FastAPI-роуты и вкладки) — следующий этап.
