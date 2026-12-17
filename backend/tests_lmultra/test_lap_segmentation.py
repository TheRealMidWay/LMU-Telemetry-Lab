"""Тесты сегментации телеметрии по кругам (Phase 4a).

Детерминированные: TelemetryData собирается вручную (models.py), БЕЗ
реальных .duckdb-файлов из C:\\LLM_stuff\\work\\Telemetry; единственная
работа с файлами — временный .duckdb, который создаёт pytest-фикстура
tmp_path (удаляется автоматически).
"""

from __future__ import annotations

import pytest

from lmultra.adapters.duckdb import DuckDBReader
from lmultra.channel_mapping import canonicalize_telemetry
from lmultra.lap_segmentation import best_lap, segment_laps
from lmultra.models import ChannelSeries, Lap, TelemetryData

# Стандартное событие 'Lap': метки времени (сек) и номера кругов.
# 0 = выездной/formation круг.
_LAP_TS = [0.0, 3.0, 5.5, 7.5]
_LAP_NUMBERS = [0.0, 1.0, 2.0, 3.0]

# Ось времени: 100 Гц, 0.0 .. 10.0 сек, шаг 0.01 (1001 отсчёт).
_TIME_DATA = [round(i * 0.01, 4) for i in range(1001)]


def _make_td(time_name: str = "Time") -> TelemetryData:
    """Стандартный датасет: ось времени + событие 'Lap' + 2 непрерывных канала."""
    return TelemetryData(
        channels=[
            ChannelSeries(
                name=time_name, unit="s", data=list(_TIME_DATA),
                frequency_hz=100.0,
            ),
            ChannelSeries(
                name="Lap", unit="", data=list(_LAP_NUMBERS),
                frequency_hz=0.0, timestamps=list(_LAP_TS),
            ),
            ChannelSeries(
                name="Speed", unit="km/h", data=[100.0] * len(_TIME_DATA),
                frequency_hz=100.0,
            ),
            ChannelSeries(
                name="Throttle", unit="ratio",
                data=[0.5] * len(_TIME_DATA), frequency_hz=100.0,
            ),
        ],
        metadata={"TrackName": "Algarve"},
    )


def test_segment_laps_four_laps():
    """4 круга: 0/1/2 завершены (3.0/2.5/2.0 с), круг 3 незавершён."""
    laps = segment_laps(_make_td())
    assert [lap.number for lap in laps] == [0, 1, 2, 3]
    assert [lap.completed for lap in laps] == [True, True, True, False]
    assert [lap.lap_time for lap in laps] == [3.0, 2.5, 2.0, None]
    # Границы по времени: 0->3, 3->5.5, 5.5->7.5, 7.5->конец оси (10.0).
    assert [(lap.start_time, lap.end_time) for lap in laps] == [
        (0.0, 3.0), (3.0, 5.5), (5.5, 7.5), (7.5, 10.0),
    ]


def test_segment_laps_sample_indices():
    """Индексы выборок: bisect по оси 0.0..10.0 с шагом 0.01."""
    laps = segment_laps(_make_td())
    # 0.0->0, 3.0->300, 5.5->550, 7.5->750; конец последнего круга
    # = len(оси) = 1001 (исключительно).
    assert [(lap.start_sample, lap.end_sample) for lap in laps] == [
        (0, 300), (300, 550), (550, 750), (750, 1001),
    ]


def test_best_lap_picks_fastest_completed_racing_lap():
    """best_lap -> круг 2 (2.0 с — минимум среди number >= 1 завершённых)."""
    laps = segment_laps(_make_td())
    best = best_lap(laps)
    assert best is not None
    assert best.number == 2
    assert best.lap_time == 2.0
    assert best.completed is True


def test_best_lap_formation_only_returns_none():
    """Только выездной круг (number=0) -> None; пустой список -> None."""
    assert best_lap([Lap(number=0, lap_time=90.0, completed=True)]) is None
    assert best_lap([]) is None


def test_segment_laps_without_lap_event_returns_empty():
    """Без события 'Lap' сегментация невозможна -> []."""
    td = TelemetryData(channels=[
        ChannelSeries(name="Time", unit="s", data=list(_TIME_DATA),
                      frequency_hz=100.0),
        ChannelSeries(name="Speed", unit="km/h",
                      data=[100.0] * len(_TIME_DATA), frequency_hz=100.0),
    ])
    assert segment_laps(td) == []


def test_segment_laps_without_time_channel_returns_empty():
    """Без канала времени ось не найдена -> []."""
    td = TelemetryData(channels=[
        ChannelSeries(name="Lap", unit="", data=list(_LAP_NUMBERS),
                      frequency_hz=0.0, timestamps=list(_LAP_TS)),
        ChannelSeries(name="Speed", unit="km/h",
                      data=[100.0] * len(_TIME_DATA), frequency_hz=100.0),
    ])
    assert segment_laps(td) == []


def test_segment_laps_gps_time_axis_name():
    """Ось с именем 'GPS Time' (до канонизации) тоже поддерживается."""
    laps = segment_laps(_make_td(time_name="GPS Time"))
    assert [lap.number for lap in laps] == [0, 1, 2, 3]
    assert laps[0].lap_time == 3.0


def test_canonicalize_preserves_lap_timestamps():
    """canonicalize_telemetry не теряет timestamps у 'Lap'."""
    td = TelemetryData(channels=[
        ChannelSeries(name="GPS Time", unit="s", data=list(_TIME_DATA),
                      frequency_hz=100.0),
        ChannelSeries(name="Lap", unit="", data=list(_LAP_NUMBERS),
                      frequency_hz=0.0, timestamps=list(_LAP_TS)),
    ])
    td2 = canonicalize_telemetry(td)
    # 'GPS Time' -> 'Time'; 'Lap' остаётся событием с timestamps.
    assert td2.channel("Time") is not None
    lap = td2.channel("Lap")
    assert lap is not None
    assert lap.timestamps == _LAP_TS
    assert len(lap.timestamps) == len(lap.data)
    # Сегментация канонизированных данных даёт те же 4 круга.
    laps = segment_laps(td2)
    assert [l.number for l in laps] == [0, 1, 2, 3]
    assert [l.lap_time for l in laps] == [3.0, 2.5, 2.0, None]


def test_duckdb_reader_preserves_lap_timestamps(tmp_path):
    """DuckDBReader сохраняет ts event-таблицы в ChannelSeries.timestamps."""
    duckdb = pytest.importorskip("duckdb")
    path = tmp_path / "lap_segmentation_test.duckdb"
    con = duckdb.connect(str(path))
    try:
        con.execute('CREATE TABLE "metadata" ("key" VARCHAR, "value" VARCHAR)')
        con.execute(
            "INSERT INTO \"metadata\" VALUES ('Version', '1'), "
            "('TrackName', 'Algarve')"
        )
        con.execute('CREATE TABLE "GPS Time" ("value" DOUBLE)')
        con.execute(
            "INSERT INTO \"GPS Time\" VALUES (0.0), (0.01), (3.0), (7.5)"
        )
        con.execute('CREATE TABLE "Lap" ("ts" DOUBLE, "value" USMALLINT)')
        con.execute(
            "INSERT INTO \"Lap\" VALUES (0.0, 0), (3.0, 1), (5.5, 2), (7.5, 3)"
        )
    finally:
        con.close()  # tmp_path удалит файл сам

    td = DuckDBReader().read(path)
    lap = td.channel("Lap")
    assert lap is not None
    assert lap.frequency_hz == 0.0  # event-канал
    assert lap.timestamps == [0.0, 3.0, 5.5, 7.5]
    assert len(lap.timestamps) == len(lap.data)  # параллельный массив
    assert lap.data == [0.0, 1.0, 2.0, 3.0]
    # Непрерывный канал читается с пустыми timestamps (дефолт).
    assert td.channel("GPS Time") is not None
    assert td.channel("GPS Time").timestamps == []