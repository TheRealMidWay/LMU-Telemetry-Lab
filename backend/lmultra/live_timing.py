"""Live-тайминг: текущий сектор/круг + gap к лучшему (Phase 5b).

``compute_live_timing`` — ЧИСТАЯ функция (только чтение аргумента,
никаких побочных эффектов на внешний мир): преобразует ``LiveScoring``
(Phase 5a, live shared memory) в ``LiveTiming`` — полный набор
текущих/последних/лучших времён с дельтами (gap) к лучшим.

СЕМАНТИКА секторов (по комментариям rF2data.py к rF2VehicleScoring):
  - mLastSector1 / mLastSector2 — времена ПОСЛЕДНИХ ЗАВЕРШЁННЫХ
    секторов; mLastSector2 в struct kумулятивно ("plus sector 1").
  - ФАКТ живого лога LMU (logs/live_20261216_013419.jsonl, Phase 10):
    scoring ВО ВРЕМЯ КРУГА НЕ заполняет mLastSector1/mLastSector2
    (они None весь круг), поэтому fallback-логика current_sector_time
    для LMU вырождается в current_lap_time. Реальные времена секторов
    считает движок — трекер сплитов (lmultra/live_splits.py),
    наблюдающий переходы sector (1→2→3→1) и точное sample.time.
  - В фазе 2 круга last_sector1 = S1 ЭТОГО круга; в фазе 3
    last_sector1 + last_sector2 = сумма завершённых секторов ЭТОГО
    круга. То есть "last" в rF2/LMU live-struct относится к ТЕКУЩЕМУ
    незавершённому кругу (завершённые его сектора), а не к предыдущему.
  - LiveScoring (Phase 5a) уже хранит ЧИСТЫЕ сектора:
    last_sector2 = mLastSector2 - mLastSector1,
    best_sector2 = mBestSector2 - mBestSector1.
    Допущение: compute_live_timing опирается на это (не пересчитывает
    кумулятивные значения из struct) — зафиксировано здесь и в
    PROJECT_STATE.md Phase 5b.

Правила вычисления (Phase 5b, санитизация Phase 9):
  - САНИТИЗАЦИЯ ВХОДА (Phase 9): rF2/LMU по умолчанию отдаёт «нет
    данных» как -1.0/0.0 (и даже отрицательный mTimeIntoLap в
    гараже, например -0.02). Поэтому best_lap_time, best_sector1/2,
    last_lap_time, last_sector1/2: <= 0 -> None; current_lap_time:
    < 0 -> None. Всё, что уже None, остаётся None. Все вычисления
    ниже идут ТОЛЬКО по санитизированным значениям.
  - sector: из scoring.sector; если None или не 1..3 -> 0 (деградация:
    сектор неизвестен — например, struct ещё не заполнен).
  - best_sector3 = best_lap_time - best_sector1 - best_sector2, если
    все три not None И результат > 0; иначе None.
  - last_sector3 = last_lap_time - last_sector1 - last_sector2, если
    все три not None И результат > 0 (Phase 9: <= 0 -> None);
    иначе None.
  - current_sector_time (текущий сектор НЕ завершён, время отсчитывается
    от начала круга):
      sector 1 -> current_lap_time;
      sector 2 -> current_lap_time - last_sector1 (если last_sector1
                  not None; иначе деградация: current_lap_time);
      sector 3 -> current_lap_time - (last_sector1 + last_sector2)
                  (если оба not None; иначе деградация: вычитать только
                  что есть — например, только last_sector1).
    sector 0 -> None (сектор неизвестен).
    Phase 10: в движке это значение ПЕРЕКРЫВАЕТ трекер сплитов
    (lmultra/live_splits.py: реальное время сектора по переходам
    sector и точному sample.time); здесь — fallback-логика для
    прямого вызова compute_live_timing.
  - gap_current_sector (Phase 10): compute_live_timing ВСЕГДА ставит
    None — поле заполняет движок из трекера сплитов
    (lmultra/live_splits.py: дельта к лучшему на последнем сплите).
    Старая формула (current_sector_time - best_sector_N) убрана: она
    сравнивает частичный незавершённый сектор с полным лучшим и даёт
    бред (например, «-24.13 с» в начале сектора).
  - gap_last_lap = last_lap_time - best_lap_time (если оба not None).
  - in_pits / on_track — прокидываются из scoring как есть.
  - lap_number — прокидывается из scoring как есть.

Только stdlib; dataclass с дефолтами во всех полях — обратная
совместимость конструктора LiveTiming() сохранена (модель ЖИВЁТ здесь,
а не в models.py, как live-специфичная).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from lmultra.models import LiveScoring


@dataclass
class LiveTiming:
    """Полный live-тайминг сессии для отображения/рекомендаций.

    Все поля с дефолтами (любой конструктор LiveTiming() обратно
    совместим). None означает «данных нет» (не выдумываем значения).

    Поля:
      lap_number          — текущий круг (из scoring, как есть);
      sector              — 1/2/3 текущего сектора; 0 = неизвестен;
      current_lap_time    — время текущего круга (м/с live-struct;
                            Phase 10: в движке перекрывается трекером
                            live_splits — реальный таймер круга
                            session_time − lap_start, а НЕ
                            mTimeIntoLap);
      current_sector_time — время ТЕКУЩЕГО (незавершённого) сектора:
                            от current_lap_time минус завершённые
                            сектора текущего круга (см. модульный
                            docstring); None при неизвестном секторе;
                            Phase 10: в движке перекрывается трекером
                            live_splits (реальное время сектора);
      last_sector1/2/3    — завершённые сектора последнего круга
                            (S3 вычисляется: last_lap - S1 - S2);
      last_lap_time       — время последнего завершённого круга;
      best_lap_time       — лучший круг;
      best_sector1/2/3    — лучшие сектора (S3 вычисляется:
                            best_lap - S1 - S2, если > 0);
      gap_last_lap        — дельта последнего круга к лучшему
                            (last_lap_time - best_lap_time);
      gap_current_sector  — дельта к лучшему на последнем сплите
                            (Phase 10: compute_live_timing ВСЕГДА
                            ставит None — поле заполняет движок из
                            трекера live_splits);
      in_pits / on_track  — статусы из scoring (прокидываются).
    """

    lap_number: Optional[int] = None
    sector: int = 0
    current_lap_time: Optional[float] = None
    current_sector_time: Optional[float] = None
    last_sector1: Optional[float] = None
    last_sector2: Optional[float] = None
    last_sector3: Optional[float] = None
    last_lap_time: Optional[float] = None
    best_lap_time: Optional[float] = None
    best_sector1: Optional[float] = None
    best_sector2: Optional[float] = None
    best_sector3: Optional[float] = None
    gap_last_lap: Optional[float] = None
    gap_current_sector: Optional[float] = None
    in_pits: bool = False
    on_track: bool = False


def _sector3(lap: Optional[float], s1: Optional[float],
             s2: Optional[float]) -> Optional[float]:
    """S3 = круг - S1 - S2, если все три значения есть (иначе None).

    Знак результата НЕ проверяется (общий helper для last/best S3;
    для best_sector3 дополнительная проверка > 0 выполняется вызывающей
    стороной — см. compute_live_timing).
    """
    if lap is None or s1 is None or s2 is None:
        return None
    return lap - s1 - s2


def _sanitize(value: Optional[float], *, allow_zero: bool) -> Optional[float]:
    """Санитизация дефолтного сентинела rF2/LMU «нет данных» (Phase 9).

    rF2/LMU scoring по умолчанию отдаёт незаполненные времена как
    -1.0 или 0.0 (mTimeIntoLap в гараже бывает и отрицательным,
    например -0.02). Правило: value <= 0 -> None; > 0 — как есть;
    None остаётся None. allow_zero=False строгий порог (> 0);
    allow_zero=True — для времён, где 0 допустим (>= 0): текущий
    круг может стартовать ровно с 0.0.
    """
    if value is None:
        return None
    if allow_zero:
        return value if value >= 0 else None
    return value if value > 0 else None


def compute_live_timing(scoring: LiveScoring) -> LiveTiming:
    """LiveScoring -> LiveTiming. ЧИСТАЯ функция (только чтение arg).

    Правила (детали — в модульном docstring):
      - санитизация входа (Phase 9): сентинелы «нет данных» rF2/LMU
        (-1.0/0.0, отрицательный mTimeIntoLap) -> None; вычисления
        идут только по санитизированным значениям;
      - sector None/не 1..3 -> 0;
      - current_sector_time считается от current_lap_time минус
        ЗАВЕРШЁННЫЕ сектора текущего круга (last_sector1/2 — чистые,
        Phase 5a): S1 -> всё время круга; S2 -> минус last_sector1
        (деградация без него); S3 -> минус сумма (деградация: вычитать
        только доступные слагаемые); отрицательный результат -> None;
      - best_sector3 вычисляется только если все три best-значения есть
        И результат > 0; last_sector3 — если все три есть И > 0;
      - gap_current_sector (Phase 10) — ВСЕГДА None: поле заполняет
        движок из трекера сплитов (live_splits: дельта к лучшему на
        последнем сплите); gap_last_lap — при наличии обоих времён
        круга;
      - lap_number / in_pits / on_track прокидываются как есть.
    """
    # (0) Санитизация входа (Phase 9): «нет данных» rF2/LMU
    #     (-1.0/0.0/-0.02) -> None; уже None остаётся None.
    best_lap_time = _sanitize(scoring.best_lap_time, allow_zero=False)
    best_sector1 = _sanitize(scoring.best_sector1, allow_zero=False)
    best_sector2 = _sanitize(scoring.best_sector2, allow_zero=False)
    last_lap_time = _sanitize(scoring.last_lap_time, allow_zero=False)
    last_sector1 = _sanitize(scoring.last_sector1, allow_zero=False)
    last_sector2 = _sanitize(scoring.last_sector2, allow_zero=False)
    # Текущий круг может стартовать ровно с 0.0 — порог >= 0.
    current_lap_time = _sanitize(scoring.current_lap_time, allow_zero=True)

    # (1) Сектор: нормализация rF2/LMU номенклатуры уже сделана в
    #     адаптере Phase 5a ({0:3, 1:1, 2:2}); здесь — только валидация
    #     диапазона 1..3 с деградацией в 0.
    sector = scoring.sector
    if sector is None or not (1 <= sector <= 3):
        sector = 0

    # (2) Время текущего незавершённого сектора (по санитизированным
    #     значениям).
    current_sector_time: Optional[float] = None
    if sector == 1:
        current_sector_time = current_lap_time
    elif sector == 2:
        if current_lap_time is not None:
            if last_sector1 is not None:
                current_sector_time = current_lap_time - last_sector1
            else:
                # Деградация: S1 текущего круга неизвестен — считаем,
                # что всё время круга ещё приходится на S2.
                current_sector_time = current_lap_time
    elif sector == 3:
        if current_lap_time is not None:
            elapsed = 0.0
            if last_sector1 is not None:
                elapsed += last_sector1
            if last_sector2 is not None:
                elapsed += last_sector2
            # Деградация: вычитаем только те слагаемые, что есть.
            current_sector_time = current_lap_time - elapsed
    # Отрицательное время сектора — артефакт (несостыковка данных) -> None.
    if current_sector_time is not None and current_sector_time < 0:
        current_sector_time = None

    # (3) Вычисленные S3 (по санитизированным значениям).
    best_sector3 = _sector3(best_lap_time, best_sector1, best_sector2)
    if best_sector3 is not None and best_sector3 <= 0:
        # Неформатный best-круг (S1+S2 >= круга) — S3 не выводим.
        best_sector3 = None
    last_sector3 = _sector3(last_lap_time, last_sector1, last_sector2)
    if last_sector3 is not None and last_sector3 <= 0:
        # Неформатный last-круг (S1+S2 >= круга) — S3 не выводим
        # (Phase 9: <= 0 -> None, раньше знак не проверялся).
        last_sector3 = None

    # (4) Gap к лучшему на сплите (Phase 10): compute_live_timing
    #     ВСЕГДА ставит None — поле заполняет движок из трекера
    #     сплитов (lmultra/live_splits.py: дельта к лучшему на
    #     последнем сплите текущего круга). Старая формула
    #     (current_sector_time - best_sector_N) убрана: частичный
    #     незавершённый сектор vs полный лучший сектор даёт бред
    #     (например, «-24.13 с» в начале сектора); к тому же
    #     mLastSector1/2 в LMU во время круга пусты (живой лог
    #     logs/live_20261216_013419.jsonl).
    gap_current_sector: Optional[float] = None

    # (5) Gap последнего круга к лучшему.
    gap_last_lap: Optional[float] = None
    if last_lap_time is not None and best_lap_time is not None:
        gap_last_lap = last_lap_time - best_lap_time

    return LiveTiming(
        lap_number=scoring.lap_number,
        sector=sector,
        current_lap_time=current_lap_time,
        current_sector_time=current_sector_time,
        last_sector1=last_sector1,
        last_sector2=last_sector2,
        last_sector3=last_sector3,
        last_lap_time=last_lap_time,
        best_lap_time=best_lap_time,
        best_sector1=best_sector1,
        best_sector2=best_sector2,
        best_sector3=best_sector3,
        gap_last_lap=gap_last_lap,
        gap_current_sector=gap_current_sector,
        in_pits=scoring.in_pits,
        on_track=scoring.on_track,
    )


__all__ = ["LiveTiming", "compute_live_timing"]
