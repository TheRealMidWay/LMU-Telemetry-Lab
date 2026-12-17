"""Тесты compute_live_timing / LiveTiming (Phase 5b, санитизация Phase 9).

Детерминированные: LiveScoring строятся напрямую (без shared memory).
Проверяются: вычисление current_sector_time по секторам 1/2/3 с
деградациями при None, best_sector3/last_sector3 (вывод из круга и
секторов), gap-ы (Phase 10: gap_current_sector всегда None — его
заполняет движок из трекера live_splits; gap_last_lap — здесь),
нормализация
сектора (None/вне диапазона -> 0), прокидывание lap_number/in_pits/
on_track, обратная совместимость конструктора LiveTiming() (дефолты),
санитизация дефолтных сентинелов rF2/LMU (<= 0 / < 0 -> None,
Phase 9).
"""

from __future__ import annotations

import pytest

from lmultra.live_timing import LiveTiming, compute_live_timing
from lmultra.models import LiveScoring


# ---------------------------------------------------------------------------
# Полный набор данных: все три сектора
# ---------------------------------------------------------------------------

class TestFullData:
    def test_all_three_sectors(self):
        sc = LiveScoring(
            lap_number=5,
            sector=3,
            current_lap_time=90.0,
            last_lap_time=100.0,
            best_lap_time=95.0,
            last_sector1=30.0,
            last_sector2=32.0,
            best_sector1=29.0,
            best_sector2=31.0,
            in_pits=False,
            on_track=True,
        )
        t = compute_live_timing(sc)
        assert t.lap_number == 5
        assert t.sector == 3
        assert t.current_lap_time == 90.0
        # S3 текущего: 90 - 30 - 32 = 28.
        assert t.current_sector_time == pytest.approx(28.0)
        # last_sector3 = 100 - 30 - 32 = 38.
        assert t.last_sector3 == pytest.approx(38.0)
        # best_sector3 = 95 - 29 - 31 = 35.
        assert t.best_sector3 == pytest.approx(35.0)
        # Phase 10: compute_live_timing всегда ставит gap_current_sector=None
        # (поле заполняет движок из трекера сплитов live_splits).
        assert t.gap_current_sector is None
        # gap_last_lap = 100 - 95 = 5.
        assert t.gap_last_lap == pytest.approx(5.0)
        assert t.in_pits is False
        assert t.on_track is True

    def test_passthrough_fields(self):
        sc = LiveScoring(
            lap_number=12, sector=1, current_lap_time=10.0,
            in_pits=True, on_track=False,
        )
        t = compute_live_timing(sc)
        assert t.lap_number == 12
        assert t.in_pits is True
        assert t.on_track is False


# ---------------------------------------------------------------------------
# current_sector_time по секторам + деградации
# ---------------------------------------------------------------------------

class TestCurrentSectorTime:
    def test_sector1_full_lap_time(self):
        sc = LiveScoring(sector=1, current_lap_time=25.5)
        t = compute_live_timing(sc)
        # S1 не завершён: всё время круга — это время S1.
        assert t.current_sector_time == pytest.approx(25.5)

    def test_sector2_subtracts_last_sector1(self):
        sc = LiveScoring(
            sector=2, current_lap_time=60.0, last_sector1=30.0,
        )
        t = compute_live_timing(sc)
        assert t.current_sector_time == pytest.approx(30.0)

    def test_sector2_degrades_without_last_sector1(self):
        sc = LiveScoring(sector=2, current_lap_time=60.0)
        t = compute_live_timing(sc)
        # Деградация: всё время круга пока относится к S2.
        assert t.current_sector_time == pytest.approx(60.0)

    def test_sector3_subtracts_both(self):
        sc = LiveScoring(
            sector=3, current_lap_time=90.0,
            last_sector1=30.0, last_sector2=32.0,
        )
        t = compute_live_timing(sc)
        assert t.current_sector_time == pytest.approx(28.0)

    def test_sector3_degrades_partial(self):
        # Только last_sector1 есть: вычитаем только его.
        sc = LiveScoring(
            sector=3, current_lap_time=90.0, last_sector1=30.0,
        )
        t = compute_live_timing(sc)
        assert t.current_sector_time == pytest.approx(60.0)
        # Только last_sector2 есть.
        sc2 = LiveScoring(
            sector=3, current_lap_time=90.0, last_sector2=32.0,
        )
        t2 = compute_live_timing(sc2)
        assert t2.current_sector_time == pytest.approx(58.0)
        # Ни одного: деградация до полного времени круга.
        sc3 = LiveScoring(sector=3, current_lap_time=90.0)
        t3 = compute_live_timing(sc3)
        assert t3.current_sector_time == pytest.approx(90.0)

    def test_sector_zero_when_unknown(self):
        # None -> 0; вне диапазона (4, -1) -> 0.
        assert compute_live_timing(LiveScoring()).sector == 0
        assert compute_live_timing(LiveScoring(sector=4)).sector == 0
        assert compute_live_timing(LiveScoring(sector=-1)).sector == 0
        # При неизвестном секторе current_sector_time не вычисляется.
        t = compute_live_timing(LiveScoring(current_lap_time=50.0))
        assert t.current_sector_time is None


# ---------------------------------------------------------------------------
# Вывод S3 (best/last)
# ---------------------------------------------------------------------------

class TestSector3Derivation:
    def test_best_sector3_derived(self):
        sc = LiveScoring(
            best_lap_time=95.0, best_sector1=29.0, best_sector2=31.0,
        )
        t = compute_live_timing(sc)
        assert t.best_sector3 == pytest.approx(35.0)

    def test_best_sector3_none_when_incomplete(self):
        # Не все три значения — None.
        sc = LiveScoring(best_lap_time=95.0, best_sector1=29.0)
        assert compute_live_timing(sc).best_sector3 is None
        # Результат <= 0 (S1+S2 >= круга) — тоже None.
        sc2 = LiveScoring(
            best_lap_time=50.0, best_sector1=30.0, best_sector2=25.0,
        )
        assert compute_live_timing(sc2).best_sector3 is None

    def test_last_sector3_derived(self):
        sc = LiveScoring(
            last_lap_time=100.0, last_sector1=30.0, last_sector2=32.0,
        )
        t = compute_live_timing(sc)
        assert t.last_sector3 == pytest.approx(38.0)

    def test_last_sector3_none_when_incomplete(self):
        sc = LiveScoring(last_lap_time=100.0, last_sector1=30.0)
        assert compute_live_timing(sc).last_sector3 is None
        sc2 = LiveScoring(last_lap_time=100.0, last_sector2=32.0)
        assert compute_live_timing(sc2).last_sector3 is None


# ---------------------------------------------------------------------------
# Gap-ы
# ---------------------------------------------------------------------------

class TestGaps:
    def test_gap_last_lap(self):
        sc = LiveScoring(last_lap_time=101.5, best_lap_time=100.0)
        t = compute_live_timing(sc)
        assert t.gap_last_lap == pytest.approx(1.5)

    def test_gap_last_lap_none_when_missing(self):
        # Нет last_lap_time.
        sc = LiveScoring(best_lap_time=100.0)
        assert compute_live_timing(sc).gap_last_lap is None
        # Нет best_lap_time.
        sc2 = LiveScoring(last_lap_time=101.5)
        assert compute_live_timing(sc2).gap_last_lap is None

    def test_gap_current_sector_none_for_sector2(self):
        # Phase 10: гэп сектора НЕ считается в compute_live_timing
        # (gap_current_sector всегда None) — его заполняет движок из
        # трекера сплитов (live_splits: дельта к лучшему на сплитах).
        # Fallback current_sector_time по-прежнему вычисляется: 62 - 30 = 32.
        sc = LiveScoring(
            sector=2, current_lap_time=62.0, last_sector1=30.0,
            best_sector2=33.0,
        )
        t = compute_live_timing(sc)
        assert t.current_sector_time == pytest.approx(32.0)
        assert t.gap_current_sector is None

    def test_gap_current_sector_none_for_sector3(self):
        # Phase 10: гэп сектора не вычисляется в compute_live_timing
        # (gap_current_sector всегда None; его заполняет движок из
        # трекера live_splits). Вывод best_sector3 сохраняется:
        # 95 - 29 - 31 = 35.
        sc = LiveScoring(
            sector=3, current_lap_time=90.0,
            last_sector1=30.0, last_sector2=32.0,
            best_lap_time=95.0, best_sector1=29.0, best_sector2=31.0,
        )
        t = compute_live_timing(sc)
        assert t.current_sector_time == pytest.approx(28.0)
        assert t.best_sector3 == pytest.approx(35.0)
        assert t.gap_current_sector is None

    def test_gap_current_sector_none_when_best_missing(self):
        sc = LiveScoring(sector=1, current_lap_time=25.0)
        # best_sector1 отсутствует -> gap None.
        assert compute_live_timing(sc).gap_current_sector is None

    def test_gap_current_sector_none_when_sector_unknown(self):
        sc = LiveScoring(current_lap_time=25.0, best_sector1=24.0)
        t = compute_live_timing(sc)
        # sector=0: gap не вычисляется (даже при наличии best_sector1).
        assert t.gap_current_sector is None

    def test_purity_no_mutation(self):
        # compute_live_timing не мутирует входной LiveScoring.
        sc = LiveScoring(
            lap_number=3, sector=2, current_lap_time=60.0,
            last_sector1=30.0, best_sector2=33.0,
        )
        before = LiveScoring(**{f: getattr(sc, f) for f in
                                ("lap_number", "sector", "current_lap_time",
                                 "last_sector1", "best_sector2")})
        compute_live_timing(sc)
        assert sc.lap_number == before.lap_number
        assert sc.sector == before.sector
        assert sc.current_lap_time == before.current_lap_time
        assert sc.last_sector1 == before.last_sector1
        assert sc.best_sector2 == before.best_sector2


# ---------------------------------------------------------------------------
# Обратная совместимость конструктора
# ---------------------------------------------------------------------------

class TestLiveTimingDataclass:
    def test_default_constructor(self):
        t = LiveTiming()
        assert t.lap_number is None
        assert t.sector == 0
        assert t.current_lap_time is None
        assert t.current_sector_time is None
        assert t.last_sector1 is None
        assert t.last_sector2 is None
        assert t.last_sector3 is None
        assert t.last_lap_time is None
        assert t.best_lap_time is None
        assert t.best_sector1 is None
        assert t.best_sector2 is None
        assert t.best_sector3 is None
        assert t.gap_last_lap is None
        assert t.gap_current_sector is None
        assert t.in_pits is False
        assert t.on_track is False

    def test_empty_scoring_gives_defaults(self):
        # Пустой LiveScoring (shared memory недоступна) — без исключений.
        t = compute_live_timing(LiveScoring())
        assert t.sector == 0
        assert t.current_sector_time is None
        assert t.gap_last_lap is None
        assert t.gap_current_sector is None
        assert t.best_sector3 is None
        assert t.last_sector3 is None


# ---------------------------------------------------------------------------
# Санитизация дефолтных сентинелов rF2/LMU (Phase 9)
# ---------------------------------------------------------------------------

class TestSentinelSanitization:
    """rF2/LMU scoring по умолчанию отдаёт «нет данных» как -1.0/0.0
    (mTimeIntoLap в гараже бывает отрицательным, -0.02). Такие значения
    -> None; вычисления идут только по санитизированным значениям."""

    def test_garage_sentinels_all_none(self):
        # (a) Гараж: best_*=-1, last_*=0, current_lap=-0.02, sector=1.
        sc = LiveScoring(
            lap_number=0, sector=1,
            current_lap_time=-0.02,
            best_lap_time=-1.0, best_sector1=-1.0, best_sector2=-1.0,
            last_lap_time=0.0, last_sector1=0.0, last_sector2=0.0,
            in_pits=True, on_track=False,
        )
        t = compute_live_timing(sc)
        # Все времена -> None (сентинелы «нет данных» не попадают в UI).
        assert t.current_lap_time is None
        assert t.current_sector_time is None
        assert t.last_lap_time is None
        assert t.last_sector1 is None
        assert t.last_sector2 is None
        assert t.last_sector3 is None
        assert t.best_lap_time is None
        assert t.best_sector1 is None
        assert t.best_sector2 is None
        assert t.best_sector3 is None
        # Гэпы не вычисляются из мусора.
        assert t.gap_last_lap is None
        assert t.gap_current_sector is None
        # Статусы прокидываются как есть.
        assert t.in_pits is True
        assert t.on_track is False

    def test_first_lap_on_track_sentinel_best_last(self):
        # (b) Первый круг на трассе: sector=1, current_lap=9.29,
        #     best_*=-1, last_*=-1 -> время сектора есть, gap-ов нет.
        sc = LiveScoring(
            lap_number=1, sector=1, current_lap_time=9.29,
            best_lap_time=-1.0, best_sector1=-1.0, best_sector2=-1.0,
            last_lap_time=-1.0, last_sector1=-1.0, last_sector2=-1.0,
            in_pits=False, on_track=True,
        )
        t = compute_live_timing(sc)
        assert t.current_lap_time == pytest.approx(9.29)
        # S1 не завершён: всё время круга — это время S1.
        assert t.current_sector_time == pytest.approx(9.29)
        # best/last — сентинелы -> None; gap-ов нет (не «+0.00»/«+10.29»).
        assert t.best_lap_time is None
        assert t.best_sector1 is None
        assert t.best_sector2 is None
        assert t.best_sector3 is None
        assert t.last_lap_time is None
        assert t.last_sector1 is None
        assert t.last_sector2 is None
        assert t.last_sector3 is None
        assert t.gap_current_sector is None
        assert t.gap_last_lap is None

    def test_positive_lap_gaps_unchanged(self):
        # (c) Нормальный круг с положительными значениями: гэпы как раньше.
        sc = LiveScoring(
            lap_number=5, sector=3, current_lap_time=90.0,
            last_lap_time=100.0, best_lap_time=95.0,
            last_sector1=30.0, last_sector2=32.0,
            best_sector1=29.0, best_sector2=31.0,
            on_track=True,
        )
        t = compute_live_timing(sc)
        assert t.current_sector_time == pytest.approx(28.0)
        assert t.best_sector3 == pytest.approx(35.0)
        assert t.last_sector3 == pytest.approx(38.0)
        # Phase 10: gap_current_sector всегда None (его заполняет движок
        # из трекера live_splits); gap_last_lap считается как раньше.
        assert t.gap_current_sector is None
        assert t.gap_last_lap == pytest.approx(5.0)

    def test_negative_current_sector_time_is_none(self):
        # (d) Отрицательный результат current_sector_time -> None
        #     (несостыковка: sector=2, current_lap=5 < last_s1=7).
        sc = LiveScoring(
            sector=2, current_lap_time=5.0,
            last_sector1=7.0, best_sector2=8.0,
        )
        t = compute_live_timing(sc)
        # 5 - 7 = -2 < 0 -> None (вместо мусорного «S2: -10.00»).
        assert t.current_sector_time is None
        # gap_current_sector зависит от current_sector_time -> тоже None.
        assert t.gap_current_sector is None

    def test_last_sector3_nonpositive_is_none(self):
        # Phase 9: last_sector3 <= 0 -> None (раньше знак не проверялся).
        sc = LiveScoring(
            last_lap_time=50.0, last_sector1=30.0, last_sector2=25.0,
        )
        assert compute_live_timing(sc).last_sector3 is None
        # Положительный — выводится как раньше.
        sc2 = LiveScoring(
            last_lap_time=100.0, last_sector1=30.0, last_sector2=32.0,
        )
        assert compute_live_timing(sc2).last_sector3 == pytest.approx(38.0)

    def test_current_lap_time_zero_is_valid(self):
        # current_lap_time=0.0 допустим (порог >= 0): круг только стартовал.
        sc = LiveScoring(sector=1, current_lap_time=0.0)
        t = compute_live_timing(sc)
        assert t.current_lap_time == 0.0
        assert t.current_sector_time == 0.0

    def test_sentinel_input_not_mutated(self):
        # Санитизация не мутирует входной LiveScoring (чистая функция).
        sc = LiveScoring(
            sector=2, current_lap_time=-0.02,
            best_lap_time=-1.0, last_lap_time=0.0,
        )
        compute_live_timing(sc)
        assert sc.current_lap_time == -0.02
        assert sc.best_lap_time == -1.0
        assert sc.last_lap_time == 0.0

    def test_mixed_partial_sentinels(self):
        # Частичные данные: валидный current_lap + сентинел best ->
        # время сектора есть, gap к «лучшему» не выводится.
        sc = LiveScoring(
            sector=2, current_lap_time=62.0,
            last_sector1=-1.0,      # сентинел -> деградация
            best_sector2=-1.0,      # сентинел -> gap None
            on_track=True,
        )
        t = compute_live_timing(sc)
        # last_sector1=-1 -> None -> деградация: всё время круга = S2.
        assert t.current_sector_time == pytest.approx(62.0)
        assert t.gap_current_sector is None
        assert t.last_sector1 is None
