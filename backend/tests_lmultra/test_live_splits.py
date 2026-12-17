"""Тесты live_splits.py (Phase 10).

Чистое питание трекера: последовательность тиков с шагом 0.06 с,
переходы 1→2→3→1 — точность mid-интерполяции (±0.03), s1/s2/cum2,
дельта по best_sector1/2, сохранение дельты весь сектор, сброс
(in_pits / on_track=False / сектор 0 / session_time None / скачок
сектора), сид в середине круга (sector 1 и sector 2), реальный
таймер круга (session − lap_start, НЕ mTimeIntoLap), несколько
кругов подряд. Реальный кейс из лога: best_s1=24.13, сплит 24.2 ->
дельта +0.07 (info), а НЕ «-24.13 с» старой формулы.
"""

from __future__ import annotations

import pytest

from lmultra.live_overlay import build_overlay_state
from lmultra.live_splits import LiveSplitsTracker, SplitsState
from lmultra.live_timing import LiveTiming

STEP = 0.06  # шаг тикера LMU (mElapsedTime, ~20 Гц -> 0.06–0.08 с)
BEST_S1 = 24.13  # лучший S1 из живого лога
BEST_S2 = 38.00  # лучший S2 (для накопленной дельты)


def _timing(sector=1, current_lap_time=None, lap_number=None,
            best_sector1=None, best_sector2=None,
            in_pits=False, on_track=True):
    """Санитизированный LiveTiming для чистого питания трекера."""
    return LiveTiming(
        lap_number=lap_number, sector=sector,
        current_lap_time=current_lap_time,
        best_sector1=best_sector1, best_sector2=best_sector2,
        in_pits=in_pits, on_track=on_track,
    )


def _feed_sector(tracker, t_start, sector, n, *, lap_number=1,
                 best_s1=None, best_s2=None):
    """Скармить n тиков сектора с шагом STEP, начиная с t_start.

    Возвращает (последнее состояние, время следующего тика).
    """
    state = None
    for i in range(n):
        t = round(t_start + i * STEP, 10)
        state = tracker.update(
            _timing(sector=sector, lap_number=lap_number,
                    best_sector1=best_s1, best_sector2=best_s2),
            t,
        )
    return state, round(t_start + n * STEP, 10)


def _seeded_tracker():
    """Треккер после сида (sector 1, lap_start=0.0) и перехода 1→2."""
    tracker = LiveSplitsTracker()
    tracker.update(_timing(sector=1, current_lap_time=0.0, lap_number=3), 0.0)
    tracker.update(_timing(sector=2, lap_number=3), 24.0)
    return tracker


# ---------------------------------------------------------------------------
# Дефолты и независимость экземпляров
# ---------------------------------------------------------------------------

class TestSplitsStateDefaults:
    def test_all_defaults(self):
        st = SplitsState()
        assert st.lap_number is None
        assert st.sector == 0
        assert st.s1 is None
        assert st.s2 is None
        assert st.cum2 is None
        assert st.current_sector_time is None
        assert st.current_lap_time is None
        assert st.split_index == 0
        assert st.last_split == 0
        assert st.delta_to_best is None

    def test_trackers_are_independent_no_global_state(self):
        # Два трекера не влияют друг на друга (нет глобального состояния).
        t1 = LiveSplitsTracker()
        t2 = LiveSplitsTracker()
        t1.update(_timing(sector=1, current_lap_time=0.0, lap_number=1), 0.0)
        t2.update(_timing(sector=2, lap_number=9), 0.0)
        s1 = t1.update(_timing(sector=1, lap_number=1), 0.06)
        s2 = t2.update(_timing(sector=2, lap_number=9), 0.06)
        assert s1.sector == 1 and s1.lap_number == 1
        assert s2.sector == 2 and s2.lap_number == 9


# ---------------------------------------------------------------------------
# Правило 1: ветки сброса
# ---------------------------------------------------------------------------

class TestResetBranch:
    def test_session_time_none_resets(self):
        tracker = _seeded_tracker()
        st = tracker.update(_timing(sector=2, lap_number=3), None)
        assert st.s1 is None
        assert st.s2 is None
        assert st.cum2 is None
        assert st.current_sector_time is None
        assert st.current_lap_time is None
        assert st.split_index == 0
        assert st.last_split == 0
        assert st.delta_to_best is None
        # sector/lap_number — из timing (не сбрасываются).
        assert st.sector == 2
        assert st.lap_number == 3

    def test_not_on_track_resets(self):
        tracker = _seeded_tracker()
        st = tracker.update(
            _timing(sector=2, lap_number=3, on_track=False), 30.0)
        assert st.s1 is None and st.s2 is None and st.cum2 is None
        assert st.current_sector_time is None
        assert st.current_lap_time is None
        assert st.split_index == 0 and st.last_split == 0
        assert st.delta_to_best is None
        assert st.sector == 2 and st.lap_number == 3

    def test_in_pits_resets(self):
        tracker = _seeded_tracker()
        st = tracker.update(
            _timing(sector=2, lap_number=3, in_pits=True), 30.0)
        assert st.s1 is None and st.s2 is None and st.cum2 is None
        assert st.current_sector_time is None
        assert st.split_index == 0 and st.delta_to_best is None

    def test_sector_zero_resets(self):
        tracker = _seeded_tracker()
        st = tracker.update(_timing(sector=0, lap_number=3), 30.0)
        assert st.sector == 0
        assert st.s1 is None and st.s2 is None and st.cum2 is None
        assert st.current_sector_time is None
        assert st.split_index == 0 and st.delta_to_best is None

    def test_reset_then_reseed(self):
        # После сброса следующий валидный тик — сид по правилу 3.
        tracker = _seeded_tracker()
        tracker.update(_timing(sector=2, on_track=False), 30.0)
        st = tracker.update(
            _timing(sector=1, current_lap_time=10.0, lap_number=3), 40.0)
        # lap_start = 40.0 - 10.0 = 30.0; граница = lap_start.
        assert st.current_sector_time == pytest.approx(10.0)
        assert st.current_lap_time == pytest.approx(10.0)
        assert st.split_index == 0
        assert st.last_split == 0
        assert st.delta_to_best is None


# ---------------------------------------------------------------------------
# Правило 3: сид в середине круга
# ---------------------------------------------------------------------------

class TestSeedMidLap:
    def test_seed_sector1_from_current_lap_time(self):
        tracker = LiveSplitsTracker()
        st = tracker.update(
            _timing(sector=1, current_lap_time=40.0, lap_number=5), 100.0)
        # lap_start = 100.0 - 40.0 = 60.0; граница сектора 1 = lap_start.
        assert st.sector == 1
        assert st.lap_number == 5
        assert st.current_sector_time == pytest.approx(40.0)
        assert st.current_lap_time == pytest.approx(40.0)
        assert st.split_index == 0
        assert st.last_split == 0
        assert st.delta_to_best is None
        assert st.s1 is None

    def test_seed_sector2_no_time_seed(self):
        # sector=2: сид по current_lap_time НЕ делаем (это не время).
        tracker = LiveSplitsTracker()
        st = tracker.update(
            _timing(sector=2, current_lap_time=40.0, lap_number=5), 100.0)
        assert st.current_sector_time is None
        assert st.current_lap_time is None
        assert st.split_index == 0
        assert st.delta_to_best is None

    def test_seed_sector3_no_time_seed(self):
        tracker = LiveSplitsTracker()
        st = tracker.update(
            _timing(sector=3, current_lap_time=40.0, lap_number=5), 100.0)
        assert st.current_sector_time is None
        assert st.current_lap_time is None

    def test_seed_sector1_without_lap_time(self):
        # sector=1, но current_lap_time=None: сида по времени нет.
        tracker = LiveSplitsTracker()
        st = tracker.update(_timing(sector=1, lap_number=5), 100.0)
        assert st.current_sector_time is None
        assert st.current_lap_time is None
        assert st.split_index == 0

    def test_seed_sector2_then_transition_2_to_3(self):
        # После сида sector=2 (lap_start=None) переход 2→3: граница по
        # середине тиков, но s2/cum2 не считаются (lap_start неизвестен).
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=2), 100.0)
        st = tracker.update(_timing(sector=3), 138.0)
        # T = (100.0+138.0)/2 = 119.0 — граница сектора 3.
        assert st.split_index == 2
        assert st.last_split == 2
        assert st.s2 is None  # lap_start неизвестен
        assert st.cum2 is None
        assert st.delta_to_best is None
        assert st.current_sector_time is None
        assert st.current_lap_time is None


# ---------------------------------------------------------------------------
# Правило 2: mid-интерполяция границы перехода
# ---------------------------------------------------------------------------

class TestMidInterpolation:
    def test_boundary_is_midpoint_not_tick_time(self):
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        tracker.update(_timing(sector=1), 24.12)
        # Тик сектора 2 с большим шагом между тиками.
        st = tracker.update(_timing(sector=2), 24.30)
        # Граница = середина (24.12+24.30)/2 = 24.21, НЕ время тика.
        assert st.s1 == pytest.approx(24.21)
        assert st.s1 != pytest.approx(24.30)

    def test_interpolation_error_within_half_step(self):
        # Истинная граница 24.20; тики: сектор1@24.18, сектор2@24.24.
        # Оценка (24.18+24.24)/2 = 24.21 -> ошибка 0.01 <= 0.03 (полшага).
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        tracker.update(_timing(sector=1), 24.18)
        st = tracker.update(_timing(sector=2), 24.24)
        assert st.s1 == pytest.approx(24.21)
        assert abs(st.s1 - 24.20) <= 0.03

    def test_transition_tick_updates_sector_time(self):
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        tracker.update(_timing(sector=1), 24.12)
        st = tracker.update(_timing(sector=2), 24.18)
        # T=(24.12+24.18)/2=24.15; время сектора 2 = 24.18-24.15 = 0.03.
        assert st.current_sector_time == pytest.approx(0.03)
        assert st.current_lap_time == pytest.approx(24.18)


# ---------------------------------------------------------------------------
# Правило 4: переходы 1→2, 2→3, 3→1 и скачки
# ---------------------------------------------------------------------------

class TestTransitions:
    def test_1_to_2_split(self):
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1,
                    best_sector1=24.13), 0.0)
        tracker.update(
            _timing(sector=1, lap_number=1, best_sector1=24.13), 24.12)
        st = tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13), 24.18)
        # T1 = (24.12+24.18)/2 = 24.15 -> s1 = 24.15.
        assert st.s1 == pytest.approx(24.15)
        assert st.split_index == 1
        assert st.last_split == 1
        # Дельта к лучшему: 24.15 - 24.13 = +0.02 (НЕ -24.13 старой формулы).
        assert st.delta_to_best == pytest.approx(0.02)
        assert st.s2 is None and st.cum2 is None

    def test_1_to_2_without_best_sector1(self):
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        tracker.update(_timing(sector=1), 24.12)
        st = tracker.update(_timing(sector=2), 24.18)
        assert st.s1 == pytest.approx(24.15)
        assert st.split_index == 1 and st.last_split == 1
        assert st.delta_to_best is None  # нет best_sector1
        # Время сектора всё равно считается от границы.
        assert st.current_sector_time == pytest.approx(0.03)

    def test_2_to_3_split_cumulative(self):
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1,
                    best_sector1=24.13, best_sector2=38.00), 0.0)
        tracker.update(
            _timing(sector=1, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 24.12)
        tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 24.18)
        tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 62.10)
        st = tracker.update(
            _timing(sector=3, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 62.16)
        # T2 = (62.10+62.16)/2 = 62.13.
        assert st.s2 == pytest.approx(37.98)   # 62.13 - 24.15
        assert st.cum2 == pytest.approx(62.13)  # 62.13 - 0.0
        assert st.split_index == 2
        assert st.last_split == 2
        # Накопленная дельта S1+S2: 62.13 - (24.13+38.00) = 0.00.
        assert st.delta_to_best == pytest.approx(0.0, abs=1e-9)

    def test_2_to_3_requires_both_best_sectors(self):
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0,
                    best_sector1=24.13), 0.0)
        tracker.update(_timing(sector=1, best_sector1=24.13), 24.12)
        tracker.update(_timing(sector=2, best_sector1=24.13), 24.18)
        tracker.update(_timing(sector=2, best_sector1=24.13), 62.10)
        # Нет best_sector2 -> накопленная дельта None.
        st = tracker.update(_timing(sector=3, best_sector1=24.13), 62.16)
        assert st.s2 == pytest.approx(37.98)
        assert st.cum2 == pytest.approx(62.13)
        assert st.split_index == 2 and st.last_split == 2
        assert st.delta_to_best is None

    def test_3_to_1_new_lap_reset(self):
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1), 0.0)
        tracker.update(_timing(sector=1), 24.12)
        tracker.update(_timing(sector=2), 24.18)   # 1→2: s1
        tracker.update(_timing(sector=2), 62.10)
        tracker.update(_timing(sector=3), 62.16)   # 2→3: s2
        tracker.update(_timing(sector=3), 118.32)
        st = tracker.update(_timing(sector=1, lap_number=2), 118.38)
        # 3→1: T0 = (118.32+118.38)/2 = 118.35 -> lap_start нового круга.
        assert st.s1 is None and st.s2 is None and st.cum2 is None
        assert st.split_index == 0 and st.last_split == 0
        assert st.delta_to_best is None
        # Граница круга — по СЕКТОРУ 3→1, а не по lap_number.
        assert st.current_sector_time == pytest.approx(0.03)
        assert st.current_lap_time == pytest.approx(0.03)
        assert st.lap_number == 2

    def test_jump_1_to_3_resets_and_seeds(self):
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        # Скачок 1→3 (пропущен сектор 2): сброс + сид по правилу 3.
        st = tracker.update(
            _timing(sector=3, current_lap_time=12.0), 24.0)
        # Сид sector=3: lap_start=None -> времена не выводятся.
        assert st.sector == 3
        assert st.s1 is None and st.s2 is None and st.cum2 is None
        assert st.split_index == 0 and st.last_split == 0
        assert st.delta_to_best is None
        assert st.current_sector_time is None
        assert st.current_lap_time is None

    def test_jump_2_to_1_resets_and_seeds(self):
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        tracker.update(_timing(sector=2), 24.0)
        # Скачок 2→1: сброс + сид (sector 1, без current_lap_time).
        st = tracker.update(_timing(sector=1), 48.0)
        assert st.sector == 1
        assert st.s1 is None
        assert st.split_index == 0
        # Сид без current_lap_time -> времена не выводятся.
        assert st.current_sector_time is None
        assert st.current_lap_time is None


# ---------------------------------------------------------------------------
# Правило 6: дельта и метка сплита сохраняются весь сектор
# ---------------------------------------------------------------------------

class TestDeltaPreservation:
    def test_s1_delta_hangs_throughout_sector2(self):
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1,
                    best_sector1=24.13), 0.0)
        tracker.update(
            _timing(sector=1, lap_number=1, best_sector1=24.13), 24.12)
        tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13), 24.18)
        # Весь сектор 2 дельта S1 висит (сплитов больше нет).
        st = tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13), 40.0)
        assert st.delta_to_best == pytest.approx(0.02)
        assert st.split_index == 1 and st.last_split == 1
        st = tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13), 62.10)
        assert st.delta_to_best == pytest.approx(0.02)

    def test_cum_delta_hangs_throughout_sector3(self):
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1,
                    best_sector1=24.13, best_sector2=38.00), 0.0)
        tracker.update(
            _timing(sector=1, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 24.12)
        tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 24.18)
        tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 62.10)
        st = tracker.update(
            _timing(sector=3, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 62.16)
        assert st.delta_to_best == pytest.approx(0.0, abs=1e-9)
        # Весь сектор 3 накопленная дельта S1+S2 сохраняется.
        st = tracker.update(
            _timing(sector=3, lap_number=1, best_sector1=24.13,
                    best_sector2=38.00), 100.0)
        assert st.delta_to_best == pytest.approx(0.0, abs=1e-9)
        assert st.split_index == 2 and st.last_split == 2

    def test_sector1_new_lap_delta_none(self):
        # В секторе 1 нового круга delta_to_best=None (там gap_last_lap).
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1), 0.0)
        tracker.update(_timing(sector=2, lap_number=1), 24.12)
        tracker.update(_timing(sector=3, lap_number=1), 62.10)
        st = tracker.update(_timing(sector=1, lap_number=2), 118.32)
        assert st.delta_to_best is None
        assert st.last_split == 0


# ---------------------------------------------------------------------------
# Полный круг с шагом 0.06: сплиты, дельты, круг 2 точный от границы 3→1
# ---------------------------------------------------------------------------

class TestFullLapFeed:
    def test_full_lap_with_006_step(self):
        tracker = LiveSplitsTracker()
        # Сид: старт круга 1 в t=0.0 (sector 1, current_lap_time=0.0).
        st = tracker.update(
            _timing(sector=1, current_lap_time=0.0, lap_number=1,
                    best_sector1=BEST_S1, best_sector2=BEST_S2), 0.0)
        assert st.current_sector_time == pytest.approx(0.0)
        assert st.current_lap_time == pytest.approx(0.0)
        assert st.split_index == 0

        # Сектор 1: 402 тика (0.06..24.12), шаг 0.06.
        st, t = _feed_sector(tracker, STEP, 1, 402, lap_number=1,
                             best_s1=BEST_S1, best_s2=BEST_S2)
        assert st.split_index == 0
        assert st.current_sector_time == pytest.approx(24.12)
        assert st.current_lap_time == pytest.approx(24.12)

        # Переход 1→2 при t=24.18: T1=(24.12+24.18)/2=24.15.
        st = tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=BEST_S1,
                    best_sector2=BEST_S2), t)
        assert st.s1 == pytest.approx(24.15)
        assert st.split_index == 1 and st.last_split == 1
        assert st.delta_to_best == pytest.approx(0.02)  # 24.15-24.13
        assert st.current_sector_time == pytest.approx(0.03)  # 24.18-24.15

        # Сектор 2: 632 тика (24.24..62.10); дельта S1 висит весь сектор.
        st, t = _feed_sector(tracker, round(t + STEP, 10), 2, 632,
                             lap_number=1, best_s1=BEST_S1, best_s2=BEST_S2)
        assert st.delta_to_best == pytest.approx(0.02)
        assert st.split_index == 1
        assert st.current_sector_time == pytest.approx(37.95)  # 62.10-24.15

        # Переход 2→3 при t=62.16: T2=(62.10+62.16)/2=62.13.
        st = tracker.update(
            _timing(sector=3, lap_number=1, best_sector1=BEST_S1,
                    best_sector2=BEST_S2), t)
        assert st.s2 == pytest.approx(37.98)    # 62.13-24.15
        assert st.cum2 == pytest.approx(62.13)  # 62.13-0.0
        assert st.split_index == 2 and st.last_split == 2
        # Накопленная дельта S1+S2: 62.13-(24.13+38.00)=0.00.
        assert st.delta_to_best == pytest.approx(0.0, abs=1e-9)

        # Сектор 3: 937 тиков (62.22..118.38); накопленная дельта висит.
        st, t = _feed_sector(tracker, round(t + STEP, 10), 3, 937,
                             lap_number=1, best_s1=BEST_S1, best_s2=BEST_S2)
        assert st.delta_to_best == pytest.approx(0.0, abs=1e-9)
        assert st.split_index == 2

        # Переход 3→1 при t=118.44: новый круг, lap_start=118.41
        # (граница по сектору, а НЕ по lap_number).
        st = tracker.update(
            _timing(sector=1, lap_number=2, best_sector1=BEST_S1,
                    best_sector2=BEST_S2), t)
        assert st.s1 is None and st.s2 is None and st.cum2 is None
        assert st.split_index == 0 and st.last_split == 0
        assert st.delta_to_best is None
        assert st.current_sector_time == pytest.approx(0.03)  # 118.44-118.41
        assert st.current_lap_time == pytest.approx(0.03)

        # Круг 2: сектор 1, 400 тиков (118.50..142.44).
        st, t = _feed_sector(tracker, round(t + STEP, 10), 1, 400,
                             lap_number=2, best_s1=BEST_S1, best_s2=BEST_S2)
        assert st.split_index == 0

        # 1→2 при t=142.50: T1=(142.44+142.50)/2=142.47;
        # s1 мерится от границы 3→1 (118.41), НЕ от нового сида.
        st = tracker.update(
            _timing(sector=2, lap_number=2, best_sector1=BEST_S1,
                    best_sector2=BEST_S2), t)
        assert st.s1 == pytest.approx(24.06)   # 142.47-118.41
        assert st.delta_to_best == pytest.approx(-0.07)  # 24.06-24.13


# ---------------------------------------------------------------------------
# РЕАЛЬНЫЙ таймер круга: session_time − lap_start (НЕ mTimeIntoLap)
# ---------------------------------------------------------------------------

class TestRealLapTimer:
    """SplitsState.current_lap_time — реальный таймер круга.

    mTimeIntoLap растёт пропорционально дистанции (за 118.6 с круга
    доходит только до ~105, при скорости 0 замирает, шаг 0.2 с),
    поэтому таймер круга считается от точного session_time.
    """

    def test_timer_reaches_1186_not_105(self):
        # Кейс из лога: круг 118.6 с реального времени, mTimeIntoLap
        # только ~105 — таймер всё равно набирает 118.6 (session_time).
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        st = tracker.update(
            _timing(sector=1, current_lap_time=105.39, lap_number=1), 118.6)
        # Таймер от сессии: 118.6-0.0, а НЕ 105.39 (mTimeIntoLap).
        assert st.current_lap_time == pytest.approx(118.6)
        assert st.current_sector_time == pytest.approx(118.6)

    def test_timer_does_not_freeze(self):
        # При mTimeIntoLap, замёршем на 50.0 (скорость 0), таймер круга
        # продолжает идти по session_time.
        tracker = LiveSplitsTracker()
        tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        st1 = tracker.update(_timing(sector=1, current_lap_time=50.0), 60.0)
        st2 = tracker.update(_timing(sector=1, current_lap_time=50.0), 61.0)
        assert st1.current_lap_time == pytest.approx(60.0)
        assert st2.current_lap_time == pytest.approx(61.0)
        assert st2.current_lap_time > st1.current_lap_time

    def test_timer_none_until_first_3_to_1_unless_seeded(self):
        # Сид sector=2 (без сида по времени): таймер None до первого
        # перехода 3→1.
        tracker = LiveSplitsTracker()
        st = tracker.update(_timing(sector=2, current_lap_time=40.0), 100.0)
        assert st.current_lap_time is None
        st = tracker.update(_timing(sector=3), 138.0)
        # 2→3: lap_start ещё неизвестен -> таймер None.
        assert st.current_lap_time is None
        st = tracker.update(_timing(sector=1), 194.0)
        # 3→1: lap_start = (138.0+194.0)/2 = 166.0 -> таймер появился.
        assert st.current_lap_time == pytest.approx(28.0)  # 194.0-166.0
        assert st.current_sector_time == pytest.approx(28.0)

    def test_timer_seed_sector1_from_lap_time(self):
        # Сид sector=1 с current_lap_time: таймер = session - lap_start.
        tracker = LiveSplitsTracker()
        st = tracker.update(
            _timing(sector=1, current_lap_time=75.8, lap_number=3), 100.0)
        # lap_start = 100.0-75.8 = 24.2.
        assert st.current_lap_time == pytest.approx(75.8)
        assert st.current_sector_time == pytest.approx(75.8)


# ---------------------------------------------------------------------------
# Реальный кейс из лога: best_s1=24.13, сплит 24.2 -> дельта +0.07
# ---------------------------------------------------------------------------

class TestRealCaseFromLog:
    def test_split_2420_delta_plus_007_info(self):
        # Старая формула давала бред «S1: -24.13 с» в начале сектора;
        # трекер: сплит 24.2 -> дельта +0.07 (info, не warn).
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.05, lap_number=1,
                    best_sector1=24.13), 0.05)
        # Тики сектора 1 по сетке 0.06: 0.11..24.17.
        _feed_sector(tracker, 0.11, 1, 402, lap_number=1, best_s1=24.13)
        # 1→2 при t=24.23: T1=(24.17+24.23)/2=24.20 -> s1=24.20.
        st = tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13), 24.23)
        assert st.s1 == pytest.approx(24.20)
        # Дельта +0.07 (медленнее лучшего), а НЕ -24.13.
        assert st.delta_to_best == pytest.approx(0.07)
        assert st.delta_to_best > 0
        assert st.delta_to_best > -1.0

    def test_hud_hint_and_level_for_real_case(self):
        # HUD (build_overlay_state): подсказка показывает дельту S1,
        # уровень info (не warn): 0.07 между порогами -0.05 и 0.30.
        tracker = LiveSplitsTracker()
        tracker.update(
            _timing(sector=1, current_lap_time=0.05, lap_number=1,
                    best_sector1=24.13), 0.05)
        _feed_sector(tracker, 0.11, 1, 402, lap_number=1, best_s1=24.13)
        st = tracker.update(
            _timing(sector=2, lap_number=1, best_sector1=24.13), 24.23)
        assert st.delta_to_best == pytest.approx(0.07)
        # Поля в LiveTiming перекрывает движок (как в live_engine.tick).
        timing = LiveTiming(
            lap_number=1, sector=st.sector,
            current_lap_time=st.current_lap_time,
            current_sector_time=st.current_sector_time,
            gap_current_sector=st.delta_to_best,
            on_track=True,
        )
        s = build_overlay_state(timing)
        assert s.hint_text == "S1: +0.07 с"
        assert s.hint_level == "info"  # не warn: 0.07 между порогами


# ---------------------------------------------------------------------------
# Отсутствие алиасинга: update возвращает свежую копию
# ---------------------------------------------------------------------------

class TestNoAliasing:
    def test_update_returns_fresh_copy(self):
        tracker = LiveSplitsTracker()
        st1 = tracker.update(_timing(sector=1, current_lap_time=0.0), 0.0)
        st2 = tracker.update(_timing(sector=1), 0.06)
        assert st1 is not st2
        # Мутация возвращённого состояния не влияет на трекер.
        st2.s1 = 999.0
        st2.delta_to_best = -123.0
        # 1→2 при t=0.12: T=(0.06+0.12)/2=0.09 -> s1=0.09, НЕ 999.
        st3 = tracker.update(_timing(sector=2), 0.12)
        assert st3.s1 == pytest.approx(0.09)
        assert st3.delta_to_best is None  # нет best_sector1
