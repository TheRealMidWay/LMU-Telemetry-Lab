"""Сегментация телеметрии по кругам (Phase 4a).

Делит запись TelemetryData на круги по событию 'Lap': каждая строка
таблицы 'Lap' в .duckdb ({ts, value}, value = номер круга) — это
пересечение линии старта/финиша, то есть граница круга. Метки времени
события лежат на той же шкале, что и ось времени ('GPS Time' / 'Time'),
поэтому длительность круга — разность соседних меток границ.

Соглашения (docs/REAL_SCHEMA.md, эталон Algarve GT3):
- number 0 = выездной/formation круг: исключается из отбора best_lap
  (его длительность включает фрагмент записи до старта сессии);
- последний круг записи незавершён: completed=False, lap_time=None,
  конец круга — конец оси времени;
- длительность = ts_{i+1} - ts_i (разности меток события 'Lap'), а НЕ
  из события 'Lap Time': у выездного круга 'Lap Time' расходится с
  фактической длительностью (запись началась посреди formation).

Функции ЧИСТЫЕ: не мутируют входной TelemetryData. Только stdlib
(bisect) + модели.
"""

from __future__ import annotations

from bisect import bisect_left
from typing import Optional

from lmultra.models import Lap, TelemetryData

# Имена оси времени в порядке приоритета: каноническое 'Time' первым,
# затем реальное имя LMU 'GPS Time' (до canonicalize_telemetry).
_TIME_NAMES = ("Time", "GPS Time")

# Имя event-канала с границами кругов (таблица 'Lap' в .duckdb).
_LAP_CHANNEL = "Lap"


def segment_laps(td: TelemetryData) -> list[Lap]:
    """Разбить телеметрию на круги по событию 'Lap'.

    Алгоритм:
      1. найти ось времени: td.channel(name) по очереди _TIME_NAMES
         ('Time' затем 'GPS Time'); если оси нет — [];
      2. найти event-канал 'Lap'; если его нет или его timestamps/data
         пусты — [];
      3. собрать границы (ts_i, number_i) из пар timestamps[i]/data[i]
         (строки события уже упорядочены по ts — адаптер делает
         ORDER BY ts); дедуплицировать подряд идущие одинаковые номера
         (защита от дублей события);
      4. для каждой границы i (кроме последней): завершённый круг
         number_i с start=ts_i, end=ts_{i+1},
         lap_time=ts_{i+1}-ts_i; индексы выборок — bisect_left по оси
         времени (начало включительно, конец исключительно);
      5. последняя граница: незавершённый круг (completed=False,
         lap_time=None), конец — конец оси времени.

    Функция ЧИСТАЯ: не мутирует td.
    """
    time_ch = None
    for name in _TIME_NAMES:
        time_ch = td.channel(name)
        if time_ch is not None:
            break
    if time_ch is None:
        return []

    lap_ch = td.channel(_LAP_CHANNEL)
    if lap_ch is None or not lap_ch.timestamps or not lap_ch.data:
        return []

    time_data = time_ch.data
    # Границы кругов: пары (метка времени, номер круга) из
    # timestamps[i]/data[i]; дедупликация подряд идущих одинаковых
    # номеров (защита от дублей события 'Lap').
    bounds: list[tuple[float, int]] = []
    for ts, value in zip(lap_ch.timestamps, lap_ch.data):
        number = int(round(float(value)))
        if not bounds or bounds[-1][1] != number:
            bounds.append((float(ts), number))

    laps: list[Lap] = []
    n = len(time_data)
    for i, (ts, number) in enumerate(bounds):
        if i + 1 < len(bounds):
            # Завершённый круг: от ts_i до следующей границы ts_{i+1}.
            end_ts = bounds[i + 1][0]
            laps.append(
                Lap(
                    number=number,
                    start_sample=bisect_left(time_data, ts),
                    end_sample=bisect_left(time_data, end_ts),
                    start_time=ts,
                    end_time=end_ts,
                    lap_time=end_ts - ts,
                    completed=True,
                )
            )
        else:
            # Последняя граница — незавершённый круг (конец записи):
            # конец круга — конец оси времени, длительность неизвестна.
            laps.append(
                Lap(
                    number=number,
                    start_sample=bisect_left(time_data, ts),
                    end_sample=n,
                    start_time=ts,
                    end_time=time_data[-1] if time_data else ts,
                    lap_time=None,
                    completed=False,
                )
            )
    return laps


def best_lap(laps: list[Lap]) -> Optional[Lap]:
    """Вернуть самый быстрый завершённый боевой круг или None.

    Кандидаты: completed == True И number >= 1 И lap_time is not None
    (выездной круг number=0 из отбора исключается). Пустой список /
    только выездные круги / только незавершённые круги — None.
    """
    best: Optional[Lap] = None
    best_time: Optional[float] = None
    for lap in laps:
        if not lap.completed or lap.number < 1 or lap.lap_time is None:
            continue
        if best_time is None or lap.lap_time < best_time:
            best = lap
            best_time = lap.lap_time
    return best