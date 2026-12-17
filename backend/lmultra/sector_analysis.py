"""Анализ потерь времени по секторам (Phase 4b).

Считает времена секторов и дельты против лучшего круга по секторным
событиям LMU (таблицы .duckdb {ts, value}, единицы — секунды;
docs/REAL_SCHEMA.md, FORMAT_MAP.md §2.2):

- 'Last Sector1'  — время сектора 1 последнего круга;
- 'Last Sector2'  — НАКОПИТЕЛЬНОЕ время (S1+S2): s2 = Last2 − Last1
  (гипотеза накопительности проверена на эталонной записи Algarve:
  s1+s2+s3 ≈ 'Lap Time' для всех завершённых кругов);
- 'Lap Time'      — длительность завершённого круга (value > 0);
- 'Best Sector1/2' — эталонные лучшие времена секторов (референс);
- 'In Pits'       — value > 0.5 означает пит-лейн.

Границы кругов НЕ дублируются: используется segment_laps из
lmultra.lap_segmentation (событие 'Lap'), референс лучшего
круга — best_lap из того же модуля.

Fallback (явное допущение): если секторных событий ('Last Sector1/2')
нет, завершённый круг делится на N_SECTORS (=3) равных сектора по
длительности круга (lap_time из segment_laps), total = lap_time.

Функции ЧИСТЫЕ: не мутируют входной TelemetryData. Только stdlib
(bisect, dataclasses) + модели/сегментация lmultra.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from typing import Optional

from lmultra.lap_segmentation import best_lap, segment_laps
from lmultra.models import TelemetryData

# Число секторов для fallback-режима (равное деление круга).
N_SECTORS = 3

# Имена event-каналов (таблицы .duckdb, FORMAT_MAP.md §2.2).
_CH_LAP_TIME = "Lap Time"
_CH_LAST_S1 = "Last Sector1"
_CH_LAST_S2 = "Last Sector2"
_CH_BEST_S1 = "Best Sector1"
_CH_BEST_S2 = "Best Sector2"
_CH_IN_PITS = "In Pits"

# Порог 'In Pits': value > 0.5 — машина на пит-лейне.
_PIT_THRESHOLD = 0.5


@dataclass
class SectorTimes:
    """Времена секторов одного круга (секунды).

    Незавершённый круг: completed=False, все времена — None.
    Все поля с дефолтами — обратная совместимость конструкторов.
    """

    lap_number: int = 0
    s1: Optional[float] = None
    s2: Optional[float] = None
    s3: Optional[float] = None
    total: Optional[float] = None
    in_pits: bool = False
    completed: bool = True


@dataclass
class SectorLoss:
    """Дельты одного круга против референса (секунды).

    Положительное значение = медленнее референса. None — дельта не
    вычислена (нет данных сектора/референса). Все поля с дефолтами.
    """

    lap_number: int = 0
    s1_delta: Optional[float] = None
    s2_delta: Optional[float] = None
    s3_delta: Optional[float] = None
    total_delta: Optional[float] = None


@dataclass
class SectorLossReport:
    """Итоговый отчёт потерь по секторам.

    worst_sector = 0 — сектор не определён (нет данных для сравнения);
    per_lap пуст в том числе для пустой/безкруговой телеметрии.
    Все поля с дефолтами — обратная совместимость конструкторов.
    """

    best_lap_number: int = 0
    best_total: Optional[float] = None
    best_s1: Optional[float] = None
    best_s2: Optional[float] = None
    best_s3: Optional[float] = None
    per_lap: list[SectorLoss] = field(default_factory=list)
    worst_sector: int = 0
    worst_sector_avg_delta: Optional[float] = None
    summary: str = ""


def _last_event_value(
    ch,
    start: float,
    end: float,
    positive_only: bool = False,
) -> Optional[float]:
    """Значение ПОСЛЕДНЕГО события канала в окне [start, end].

    ch — ChannelSeries с отсортированными timestamps (адаптер .duckdb
    читает ORDER BY ts) или None; None/пусто -> None. При
    positive_only учитываются только события со значением > 0
    (например, 'Lap Time' с value=0.0 на старте записи пропускается).
    """
    if ch is None or not ch.timestamps or not ch.data:
        return None
    ts = ch.timestamps
    i = bisect_right(ts, end) - 1
    while i >= 0:
        if ts[i] < start:
            return None
        value = ch.data[i]
        if not positive_only or value > 0:
            return float(value)
        i -= 1
    return None


def _has_pit_event(ch, start: float, end: float) -> bool:
    """Есть ли в окне [start, end] событие 'In Pits' со значением > 0.5."""
    if ch is None or not ch.timestamps or not ch.data:
        return False
    i = bisect_left(ch.timestamps, start)
    while i < len(ch.timestamps) and ch.timestamps[i] <= end:
        if ch.data[i] > _PIT_THRESHOLD:
            return True
        i += 1
    return False


def extract_sector_times(td: TelemetryData) -> list[SectorTimes]:
    """Разложить круги телеметрии на времена секторов (Phase 4b).

    Круги берутся из segment_laps(td) (границы — событие 'Lap'); для
    каждого ЗАВЕРШЁННОГО круга:
      s1 = 'Last Sector1';
      s2 = 'Last Sector2' − 'Last Sector1' (Last2 накопительный, S1+S2);
      s3 = 'Lap Time' − 'Last Sector2';
      total = 'Lap Time' (если события нет — длительность из кругов).
    События ищутся в окне круга [start_time, end_time] (секторные
    события LMU приходятся на конец круга), берётся ПОСЛЕДНЕЕ событие
    окна. Незавершённый круг: completed=False, времена — None.
    Пит-круг помечается in_pits=True (любого события 'In Pits' > 0.5 в
    окне круга достаточно), но НЕ выбрасывается.

    Fallback (явное допущение): если секторных событий ('Last
    Sector1'/'Last Sector2') в телеметрии нет вовсе, завершённый круг
    делится на N_SECTORS (=3) равных сектора по lap_time, total =
    lap_time.

    Функция ЧИСТАЯ: не мутирует td. Пустая телеметрия / нет события
    'Lap' / нет оси времени -> [].
    """
    laps = segment_laps(td)
    if not laps:
        return []

    s1_ch = td.channel(_CH_LAST_S1)
    s2_ch = td.channel(_CH_LAST_S2)
    lt_ch = td.channel(_CH_LAP_TIME)
    pit_ch = td.channel(_CH_IN_PITS)
    has_sector_events = bool(
        (s1_ch and s1_ch.timestamps and s1_ch.data)
        or (s2_ch and s2_ch.timestamps and s2_ch.data)
    )

    result: list[SectorTimes] = []
    for lap in laps:
        in_pits = _has_pit_event(pit_ch, lap.start_time, lap.end_time)
        if not lap.completed:
            # Незавершённый круг (конец записи): времена неизвестны.
            result.append(
                SectorTimes(
                    lap_number=lap.number,
                    in_pits=in_pits,
                    completed=False,
                )
            )
            continue
        if has_sector_events:
            s1 = _last_event_value(s1_ch, lap.start_time, lap.end_time)
            s2_cum = _last_event_value(s2_ch, lap.start_time, lap.end_time)
            lap_time_ev = _last_event_value(
                lt_ch, lap.start_time, lap.end_time, positive_only=True
            )
            s2 = (
                (s2_cum - s1)
                if (s1 is not None and s2_cum is not None)
                else None
            )
            if lap_time_ev is not None:
                total = lap_time_ev
                s3 = (
                    (lap_time_ev - s2_cum) if s2_cum is not None else None
                )
            else:
                # Событие 'Lap Time' отсутствует: длительность круга
                # берём из границ (segment_laps), s3 — неизвестно.
                total = lap.lap_time
                s3 = None
            result.append(
                SectorTimes(
                    lap_number=lap.number,
                    s1=s1,
                    s2=s2,
                    s3=s3,
                    total=total,
                    in_pits=in_pits,
                    completed=True,
                )
            )
        else:
            # Fallback: равное деление круга на N_SECTORS секторов.
            total = lap.lap_time
            third = (total / N_SECTORS) if total is not None else None
            result.append(
                SectorTimes(
                    lap_number=lap.number,
                    s1=third,
                    s2=third,
                    s3=third,
                    total=total,
                    in_pits=in_pits,
                    completed=True,
                )
            )
    return result


def sector_losses(td: TelemetryData) -> SectorLossReport:
    """Потери времени по секторам против лучшего круга (Phase 4b).

    Референс:
      - лучший круг — best_lap(segment_laps(td)) (боевой, завершённый);
      - лучшие времена секторов — ПОСЛЕДНИЕ значения событий
        'Best Sector1'/'Best Sector2' (сессия настраивает рекорд, т.е.
        последнее событие = лучший результат), если они есть; иначе
        времена секторов самого лучшего круга из extract_sector_times.

    Для каждого боевого круга (number >= 1, завершённый, НЕ пит-лейн)
    считаются дельты s1/s2/s3/total против референса (положительное =
    медленнее). Пит-круги помечаются в extract_sector_times, но в
    per_lap не попадают; выездной круг number=0 тоже исключается
    (соглашение best_lap).

    worst_sector — сектор с максимальной СРЕДНЕЙ дельтой по per_lap
    (0, если данных нет); summary — человекочитаемая строка вида
    'S3 теряет в среднем +0.85с; S1 +0.31с; S2 -0.02с'.

    Пустая телеметрия / нет кругов / нет лучшего круга -> пустой
    SectorLossReport (per_lap=[], worst_sector=0, summary='').
    Функция ЧИСТАЯ: не мутирует td.
    """
    laps = segment_laps(td)
    if not laps:
        return SectorLossReport()
    best = best_lap(laps)
    if best is None:
        return SectorLossReport()

    best_total = best.lap_time

    # Референс лучших времён секторов: события Best Sector1/2 (если
    # есть), иначе — самый быстрый круг сам с собой.
    b1 = _last_event_value(td.channel(_CH_BEST_S1), float("-inf"), float("inf"))
    b2 = _last_event_value(td.channel(_CH_BEST_S2), float("-inf"), float("inf"))
    if b1 is not None and b2 is not None:
        best_s1 = b1
        best_s2 = b2 - b1  # Last/Best Sector2 накопительные (S1+S2)
        best_s3 = (
            (best_total - b2) if best_total is not None else None
        )
    else:
        best_st = next(
            (s for s in extract_sector_times(td) if s.lap_number == best.number),
            None,
        )
        best_s1 = best_st.s1 if best_st else None
        best_s2 = best_st.s2 if best_st else None
        best_s3 = best_st.s3 if best_st else None

    per_lap: list[SectorLoss] = []
    for lap, st in zip(laps, extract_sector_times(td)):
        if not lap.completed or lap.number < 1 or st.in_pits:
            continue
        per_lap.append(
            SectorLoss(
                lap_number=lap.number,
                s1_delta=(
                    (st.s1 - best_s1)
                    if (st.s1 is not None and best_s1 is not None)
                    else None
                ),
                s2_delta=(
                    (st.s2 - best_s2)
                    if (st.s2 is not None and best_s2 is not None)
                    else None
                ),
                s3_delta=(
                    (st.s3 - best_s3)
                    if (st.s3 is not None and best_s3 is not None)
                    else None
                ),
                total_delta=(
                    (st.total - best_total)
                    if (st.total is not None and best_total is not None)
                    else None
                ),
            )
        )

    # Средние дельты по секторам и худший сектор.
    avgs: dict[int, float] = {}
    for num in (1, 2, 3):
        values = [
            v
            for v in (getattr(loss, f"s{num}_delta") for loss in per_lap)
            if v is not None
        ]
        if values:
            avgs[num] = sum(values) / len(values)

    worst_sector = 0
    worst_avg: Optional[float] = None
    if avgs:
        worst_num = max(avgs, key=lambda num: avgs[num])
        worst_sector = worst_num
        worst_avg = avgs[worst_num]

    summary = ""
    if avgs:
        order = sorted(avgs.items(), key=lambda kv: kv[1], reverse=True)
        parts: list[str] = []
        for idx, (num, avg) in enumerate(order):
            if idx == 0:
                parts.append(f"S{num} теряет в среднем {avg:+.2f}с")
            else:
                parts.append(f"S{num} {avg:+.2f}с")
        summary = "; ".join(parts)

    return SectorLossReport(
        best_lap_number=best.number,
        best_total=best_total,
        best_s1=best_s1,
        best_s2=best_s2,
        best_s3=best_s3,
        per_lap=per_lap,
        worst_sector=worst_sector,
        worst_sector_avg_delta=worst_avg,
        summary=summary,
    )