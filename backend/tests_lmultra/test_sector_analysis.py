"""Тесты анализа потерь времени по секторам (Phase 4b).

Детерминированные: TelemetryData собирается вручную из event-каналов
(Lap / Lap Time / Last Sector1 / Last Sector2 / Best Sector1/2 /
In Pits) и оси времени, БЕЗ реальных .duckdb-файлов. Семантика:
'Last Sector2' накопительный (S1+S2), поэтому s2 = Last2 − Last1,
s3 = Lap Time − Last2 (см. docs/REAL_SCHEMA.md, FORMAT_MAP.md §2.2).
"""

from __future__ import annotations

import json

import pytest

from lmultra.models import ChannelSeries, SetupFile, TelemetryData
from lmultra.report import render_json_report, render_markdown_report
from lmultra.sector_analysis import (
    SectorLoss,
    SectorLossReport,
    SectorTimes,
    extract_sector_times,
    sector_losses,
)

# Ось времени: 1 Гц, 0.0 .. 250.0 сек.
_TIME_DATA = [float(i) for i in range(251)]

# Событие 'Lap': границы кругов 0..4 (круги по 60/58/62/60 сек + последний
# незавершённый). События секторов LMU приходятся на КОНЕЦ круга.
_LAP_TS = [0.0, 60.0, 118.0, 180.0, 240.0]
_LAP_NUMBERS = [0.0, 1.0, 2.0, 3.0, 4.0]
_SECTOR_TS = [60.0, 118.0, 180.0, 240.0]  # концы завершённых кругов 0..3


def _event(name: str, ts: list[float], values: list[float]) -> ChannelSeries:
    """Event-канал как его читает адаптер .duckdb (ts/value, ORDER BY ts)."""
    return ChannelSeries(
        name=name, unit="s", data=list(values),
        frequency_hz=0.0, timestamps=list(ts),
    )


def _time_axis() -> ChannelSeries:
    return ChannelSeries(
        name="Time", unit="s", data=list(_TIME_DATA), frequency_hz=1.0,
    )


def _make_td(with_sector_events: bool = True, with_best: bool = False,
             with_pits: bool = False) -> TelemetryData:
    """Стандартный датасет: 5 кругов (4 завершённых + 1 незавершённый).

    Времена секторов завершённых кругов 0..3 (сек):
      круг 0: s1=20.0, s2=20.0, s3=20.0, total=60.0
      круг 1: s1=19.0, s2=19.0, s3=20.0, total=58.0
      круг 2: s1=21.0, s2=22.0, s3=19.0, total=62.0
      круг 3: s1=19.5, s2=19.5, s3=20.5, total=60.0
    Last Sector2 задан НАКОПИТЕЛЬНЫМ (S1+S2), как в реальных данных.
    """
    channels = [_time_axis(), _event("Lap", _LAP_TS, _LAP_NUMBERS)]
    if with_sector_events:
        channels += [
            _event("Last Sector1", _SECTOR_TS, [20.0, 19.0, 21.0, 19.5]),
            # накопительное S1+S2: 40/38/43/39
            _event("Last Sector2", _SECTOR_TS, [40.0, 38.0, 43.0, 39.0]),
            _event("Lap Time", _SECTOR_TS, [60.0, 58.0, 62.0, 60.0]),
        ]
    if with_best:
        # рекорд сессии установлен на круге 1 (ts=118.0)
        channels += [
            _event("Best Sector1", [118.0], [18.5]),
            _event("Best Sector2", [118.0], [37.5]),  # накопительное
        ]
    if with_pits:
        # пит-лейн внутри круга 1 (окно [60, 118])
        channels.append(_event("In Pits", [90.0], [1.0]))
    return TelemetryData(channels=channels, metadata={"TrackName": "Algarve"})


# ---------------------------------------------------------------------------
# extract_sector_times
# ---------------------------------------------------------------------------


def test_extract_sector_times_from_cumulative_last_sector2():
    """s2 = Last2 − Last1, s3 = LapTime − Last2, total = Lap Time."""
    sts = extract_sector_times(_make_td())
    assert [st.lap_number for st in sts] == [0, 1, 2, 3, 4]
    completed = [st for st in sts if st.completed]
    assert len(completed) == 4
    # круг 0: 60 с -> 20/20/20
    assert (completed[0].s1, completed[0].s2, completed[0].s3) == (
        pytest.approx(20.0), pytest.approx(20.0), pytest.approx(20.0))
    assert completed[0].total == pytest.approx(60.0)
    # круг 1: 58 с; Last2=38 (накоп.) -> s2=38−19=19, s3=58−38=20
    assert (completed[1].s1, completed[1].s2, completed[1].s3) == (
        pytest.approx(19.0), pytest.approx(19.0), pytest.approx(20.0))
    assert completed[1].total == pytest.approx(58.0)
    # круг 2: 62 с; Last2=43 -> s2=43−21=22, s3=62−43=19
    assert (completed[2].s1, completed[2].s2, completed[2].s3) == (
        pytest.approx(21.0), pytest.approx(22.0), pytest.approx(19.0))
    assert completed[2].total == pytest.approx(62.0)
    # сумма секторов == total для каждого завершённого круга
    for st in completed:
        assert st.s1 + st.s2 + st.s3 == pytest.approx(st.total)


def test_extract_sector_times_incomplete_lap_has_none_values():
    """Незавершённый круг (конец записи): completed=False, сектора None."""
    sts = extract_sector_times(_make_td())
    last = sts[-1]
    assert last.lap_number == 4
    assert last.completed is False
    assert last.s1 is None and last.s2 is None
    assert last.s3 is None and last.total is None
    assert last.in_pits is False


def test_extract_sector_times_pit_lap_marked_not_dropped():
    """Pit-круг помечается in_pits=True, но НЕ выбрасывается."""
    sts = extract_sector_times(_make_td(with_pits=True))
    flags = {st.lap_number: st.in_pits for st in sts}
    assert flags == {0: False, 1: True, 2: False, 3: False, 4: False}
    pit = next(st for st in sts if st.in_pits)
    # помеченный круг по-прежнему имеет времена секторов
    assert pit.s1 is not None and pit.total is not None


def test_extract_sector_times_fallback_equal_thirds():
    """Без секторных событий круг делится на 3 равных сектора."""
    sts = extract_sector_times(_make_td(with_sector_events=False))
    completed = [st for st in sts if st.completed]
    assert len(completed) == 4
    # круг 0: 60 с -> по 20 с на сектор, total=60
    assert (completed[0].s1, completed[0].s2, completed[0].s3) == (
        pytest.approx(20.0),) * 3
    assert completed[0].total == pytest.approx(60.0)
    # круг 2: 62 с -> 62/3 на сектор
    assert completed[2].s1 == pytest.approx(62.0 / 3.0)
    assert completed[2].total == pytest.approx(62.0)
    # незавершённый круг — None
    assert sts[-1].completed is False and sts[-1].s1 is None


def test_extract_sector_times_is_pure():
    """Функции не мутируют входной TelemetryData."""
    td = _make_td(with_best=True, with_pits=True)
    n_channels = len(td.channels)
    names = [ch.name for ch in td.channels]
    extract_sector_times(td)
    sector_losses(td)
    assert len(td.channels) == n_channels
    assert [ch.name for ch in td.channels] == names


# ---------------------------------------------------------------------------
# sector_losses
# ---------------------------------------------------------------------------


def test_sector_losses_deltas_against_best_lap_own_sectors():
    """Без Best-событий референс = самый быстрый круг сам с собой.

    Лучший круг — 1 (58 с). Дельты: круг 1 — нули; круг 2 (+2/+3/−1/+4);
    круг 3 (+0.5/+0.5/+0.5/+2). Худший сектор — S2 (средняя +1.17).
    """
    report = sector_losses(_make_td())
    assert report.best_lap_number == 1
    assert report.best_total == pytest.approx(58.0)
    assert report.best_s1 == pytest.approx(19.0)
    assert report.best_s2 == pytest.approx(19.0)
    assert report.best_s3 == pytest.approx(20.0)
    # боевые круги 1..3 в per_lap; круг 0 (formation) и 4 (незавершён) нет
    assert [loss.lap_number for loss in report.per_lap] == [1, 2, 3]
    by_num = {loss.lap_number: loss for loss in report.per_lap}
    assert by_num[1].s1_delta == pytest.approx(0.0)
    assert by_num[2].total_delta == pytest.approx(4.0)
    assert by_num[2].s2_delta == pytest.approx(3.0)
    assert by_num[3].s1_delta == pytest.approx(0.5)
    # худший сектор: S2, средняя (0+3+0.5)/3 ≈ +1.1667
    assert report.worst_sector == 2
    assert report.worst_sector_avg_delta == pytest.approx(3.5 / 3.0)
    assert "S2" in report.summary
    assert "теряет в среднем" in report.summary


def test_sector_losses_uses_best_sector_events_as_reference():
    """При наличии Best Sector1/2 референс секторов — из них.

    Best1=18.5, Best2=37.5 (накоп.) -> best_s1=18.5, best_s2=19.0,
    best_s3=58−37.5=20.5; best_total по-прежнему из best_lap (круг 1).
    """
    report = sector_losses(_make_td(with_best=True))
    assert report.best_lap_number == 1
    assert report.best_total == pytest.approx(58.0)
    assert report.best_s1 == pytest.approx(18.5)
    assert report.best_s2 == pytest.approx(19.0)
    assert report.best_s3 == pytest.approx(20.5)
    # дельты круга 2 против нового референса: s1=21−18.5=+2.5
    by_num = {loss.lap_number: loss for loss in report.per_lap}
    assert by_num[2].s1_delta == pytest.approx(2.5)
    assert by_num[2].s2_delta == pytest.approx(3.0)
    assert by_num[2].s3_delta == pytest.approx(-1.5)
    # худший сектор: S1, средняя (0.5+2.5+1.0)/3 ≈ +1.3333
    assert report.worst_sector == 1
    assert report.worst_sector_avg_delta == pytest.approx(4.0 / 3.0)
    assert report.summary.startswith("S1")


def test_sector_losses_excludes_pit_lap_from_calculation():
    """Pit-круг (in_pits) не попадает в per_lap отчёта о потерях."""
    report = sector_losses(_make_td(with_pits=True))
    # круг 1 помечен пит-лейн -> в per_lap остаются круги 2 и 3
    assert [loss.lap_number for loss in report.per_lap] == [2, 3]
    assert report.best_total == pytest.approx(58.0)


def test_sector_losses_empty_telemetry_graceful():
    """Пустой td / нет Lap / нет оси времени -> пустой отчёт, worst=0."""
    empty = SectorLossReport()
    assert sector_losses(TelemetryData()) == empty
    # есть ось времени, но нет события 'Lap'
    no_lap = TelemetryData(channels=[_time_axis()])
    assert sector_losses(no_lap) == empty
    # есть 'Lap', но нет канала времени
    no_time = TelemetryData(channels=[
        _event("Lap", _LAP_TS, _LAP_NUMBERS),
    ])
    assert sector_losses(no_time) == empty
    for td in (TelemetryData(), no_lap, no_time):
        assert extract_sector_times(td) == []
        rep = sector_losses(td)
        assert rep.per_lap == []
        assert rep.worst_sector == 0
        assert rep.best_total is None
        assert rep.summary == ""


def test_sector_loss_report_constructors_have_defaults():
    """Все поля dataclass-ов имеют дефолты (обратная совместимость)."""
    st = SectorTimes()
    assert (st.lap_number, st.s1, st.completed, st.in_pits) == (
        0, None, True, False)
    loss = SectorLoss()
    assert loss.lap_number == 0 and loss.s1_delta is None
    rep = SectorLossReport()
    assert rep.best_lap_number == 0
    assert rep.per_lap == []
    assert rep.worst_sector == 0
    assert rep.summary == ""
    # конструкторы принимают позиционные и именованные аргументы
    assert SectorTimes(1, 1.0, 2.0, 3.0, 6.0, False, True).total == 6.0
    assert SectorLoss(2, 0.1, 0.2, 0.3, 0.6).total_delta == pytest.approx(0.6)


# ---------------------------------------------------------------------------
# обратная совместимость report.py
# ---------------------------------------------------------------------------


def _report_inputs():
    from lmultra.telemetry_analyzer import (
        BrakingMetrics,
        CorneringMetrics,
        DriverStyleProfile,
        ExitMetrics,
        TireMetrics,
    )
    profile = DriverStyleProfile(
        braking=BrakingMetrics(lockup_count=1),
        cornering=CorneringMetrics(balance="understeer", understeer_count=2),
        exit=ExitMetrics(wheelspin_count=1),
        tires=TireMetrics(avg_spread=3.0),
        summary="Недоповорот на поворотах.",
    )
    setup = SetupFile(car="LMGT3 Car", track="Algarve")
    tuned = SetupFile(car="LMGT3 Car", track="Algarve")
    return profile, [], setup, tuned


def test_render_markdown_without_sector_loss_keeps_placeholder():
    """Вызов без sector_loss работает как раньше: секция-заглушка TODO."""
    profile, recs, setup, tuned = _report_inputs()
    md = render_markdown_report(profile, recs, setup, tuned, None)
    assert "## Потери времени по секторам" in md
    assert "(нет данных — сегментация по кругам TODO)" in md
    # явный None эквивалентен отсутствию аргумента
    md_none = render_markdown_report(
        profile, recs, setup, tuned, None, sector_loss=None)
    assert md_none == md
    # пустой SectorLossReport() тоже даёт прежнюю заглушку (обратная
    # совместимость старых вызовов и тестов test_setup_advisor.py)
    md_empty = render_markdown_report(
        profile, recs, setup, tuned, None, SectorLossReport())
    assert "(нет данных — сегментация по кругам TODO)" in md_empty
    assert md_empty == md


def test_render_markdown_with_sector_loss_renders_table():
    """Непустой sector_loss -> таблица дельт, лучший круг, worst-сектор."""
    profile, recs, setup, tuned = _report_inputs()
    sl = sector_losses(_make_td(with_best=True))
    md = render_markdown_report(profile, recs, setup, tuned, None, sl)
    assert "## Потери времени по секторам" in md
    assert "(нет данных" not in md
    assert "Лучший круг: **#1**" in md
    assert "| Круг | Δ S1, с | Δ S2, с | Δ S3, с | Δ итог, с |" in md
    assert "| #2 " in md  # строка дельт круга 2
    assert "Худший сектор: **S1**" in md
    assert "Средние дельты:" in md
    assert sl.summary in md


def test_render_json_with_and_without_sector_loss():
    """JSON: ключ 'sector_loss' только при непустом отчёте."""
    profile, recs, setup, tuned = _report_inputs()
    # без sector_loss — как раньше, ключа нет
    base = json.loads(render_json_report(profile, recs, setup, tuned, None))
    assert "sector_loss" not in base
    assert set(base) == {
        "summary", "symptoms", "recommendations", "tuned_setup_path"}
    # пустой SectorLossReport() — тоже без ключа
    empty = json.loads(render_json_report(
        profile, recs, setup, tuned, None, SectorLossReport()))
    assert "sector_loss" not in empty
    # непустой отчёт — ключ с contract-полями
    sl = SectorLossReport(
        best_lap_number=1, best_total=58.0, best_s1=18.5, best_s2=19.0,
        best_s3=20.5,
        per_lap=[SectorLoss(1, 0.0, 0.0, 0.0, 0.0)],
        worst_sector=1, worst_sector_avg_delta=1.0,
        summary="S1 теряет в среднем +1.00с",
    )
    data = json.loads(render_json_report(
        profile, recs, setup, tuned, "out/tuned.svm", sl))
    assert "sector_loss" in data
    slj = data["sector_loss"]
    assert slj["best_total"] == pytest.approx(58.0)
    assert slj["worst_sector"] == 1
    assert slj["summary"] == "S1 теряет в среднем +1.00с"
    assert len(slj["per_lap"]) == 1
    assert slj["per_lap"][0]["lap_number"] == 1