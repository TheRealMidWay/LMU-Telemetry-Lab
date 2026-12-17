"""Тесты live_engine.py (Phase 5c, интеграция сплитов Phase 10).

Детерминированные: LiveCoachEngine на MockLiveTelemetryReader, на
stateful-ридер с последовательностью секторов 1→2→3→1 (Phase 10:
трекер сплитов) и на ридерах, бросающих исключение — tick() не
падает, буфер растёт, reset() очищает. БЕЗ реальной LMU.
"""

from __future__ import annotations

import pytest

from lmultra.adapters.shared_memory import MockLiveTelemetryReader
from lmultra.live_buffer import RollingTelemetryBuffer
from lmultra.live_engine import LiveCoachEngine
from lmultra.live_overlay import OverlayState
from lmultra.models import LiveScoring, TelemetrySample


class _ExplodingReader:
    """Ридер, бросающий исключение в указанном методе (тест graceful)."""

    def __init__(self, fail_on: str) -> None:
        self._fail_on = fail_on

    def available(self) -> bool:
        return True

    def read_sample(self) -> TelemetrySample:
        if self._fail_on == "sample":
            raise RuntimeError("shared memory недоступна")
        return TelemetrySample(time=0.0, speed=120.0)

    def read_scoring(self) -> LiveScoring:
        if self._fail_on == "scoring":
            raise RuntimeError("shared memory недоступна")
        return LiveScoring()


class _GoodScoringReader:
    """Stateful-ридер: последовательность тиков полного круга (Phase 10).

    Шаг 0.06 с (тик ~20 Гц), переходы секторов 1→2→3→1;
    best_sector1=0.20, best_sector2=0.38. mTimeIntoLap
    (current_lap_time) растёт с шагом 0.2 — НЕ часы (факт живого
    лога); реальный таймер круга движок считает из sample.time
    (session_time − lap_start).
    """

    def __init__(self) -> None:
        self._tick = 0

    def available(self) -> bool:
        return True

    def read_sample(self) -> TelemetrySample:
        # первый тик — 0.02 с (совместимость со старым тестом),
        # далее шаг 0.06 с
        t = 0.02 + self._tick * 0.06
        return TelemetrySample(time=t, speed=150.0, rpm=5000.0)

    def read_scoring(self) -> LiveScoring:
        k = self._tick
        # сектор: 1 (k 0..4), 2 (k 5..9), 3 (k 10..14), 1 (k >= 15, круг 2)
        if k < 5:
            sector = 1
        elif k < 10:
            sector = 2
        elif k < 15:
            sector = 3
        else:
            sector = 1
        scoring = LiveScoring(
            lap_number=1 if k < 15 else 2,
            sector=sector,
            current_lap_time=0.2 * k,  # mTimeIntoLap: шаг 0.2, НЕ часы
            best_sector1=0.20,
            best_sector2=0.38,
            on_track=True,
        )
        self._tick += 1
        return scoring


class TestTickHappyPath:
    def test_tick_returns_overlay_state(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        state = engine.tick()
        assert isinstance(state, OverlayState)

    def test_buffer_grows_on_tick(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        assert len(engine.buffer) == 0
        engine.tick()
        assert len(engine.buffer) == 1
        engine.tick()
        engine.tick()
        assert len(engine.buffer) == 3

    def test_mock_scoring_default_hint(self):
        # MockLiveTelemetryReader.read_scoring() -> дефолтный LiveScoring
        # (on_track=False) -> подсказка «нет телеметрии», буфер растёт.
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        state = engine.tick()
        assert state.on_track is False
        assert state.hint_text == "Нет данных телеметрии"
        assert state.hint_level == "info"
        assert len(engine.buffer) == 1

    def test_good_scoring_hint(self):
        # Phase 10: движок прогоняет timing через трекер сплитов —
        # последовательность тиков 1→2→3→1 с шагом 0.06 с. Форма дельты
        # как в реальном кейсе из лога (сплит 24.2 против лучшего
        # 24.13 -> +0.07, info — НЕ «-24.13»): на переходе 1→2 висит
        # «S1: +0.07 с», в секторе 3 — накопленная S1+S2.
        engine = LiveCoachEngine(_GoodScoringReader())
        # тик 1 (k=0): сектор 1 — сид (lap_start = 0.02 - 0.0).
        state = engine.tick()
        assert state.on_track is True
        assert state.lap_number == 1
        assert state.sector == 1
        assert state.hint_text == "Сектор 1"
        assert state.hint_level == "info"
        # тики 2..5 (k=1..4): всё ещё сектор 1.
        for _ in range(4):
            engine.tick()
        # тик 6 (k=5): переход 1→2 — дельта S1 = s1 - best_sector1.
        state = engine.tick()
        assert state.sector == 2
        assert state.hint_text == "S1: +0.07 с"
        assert state.hint_level == "info"
        # реальный таймер круга (session - lap_start), НЕ mTimeIntoLap (1.0)
        assert state.current_lap_time == pytest.approx(0.30)
        assert state.current_sector_time == pytest.approx(0.03)
        # тики 7..10 (k=6..9): сектор 2, дельта S1 сохраняется.
        for _ in range(4):
            engine.tick()
        # тик 11 (k=10): переход 2→3 — накопленная S1+S2.
        state = engine.tick()
        assert state.sector == 3
        assert state.hint_text == "S2: -0.01 с"
        assert state.hint_level == "info"
        # тики 12..15 (k=11..14): сектор 3.
        for _ in range(4):
            engine.tick()
        # тик 16 (k=15): переход 3→1 — новый круг, сплиты сброшены.
        state = engine.tick()
        assert state.sector == 1
        assert state.lap_number == 2
        assert state.hint_text == "Сектор 1"
        assert state.hint_level == "info"


class TestGracefulDegradation:
    def test_read_sample_raises(self):
        engine = LiveCoachEngine(_ExplodingReader("sample"))
        state = engine.tick()
        assert isinstance(state, OverlayState)
        assert state.on_track is False
        assert state.hint_text == "Нет данных телеметрии"
        assert state.hint_level == "info"

    def test_read_scoring_raises(self):
        engine = LiveCoachEngine(_ExplodingReader("scoring"))
        state = engine.tick()
        assert state.on_track is False
        assert state.hint_text == "Нет данных телеметрии"
        assert state.hint_level == "info"

    def test_repeated_failures_do_not_crash(self):
        engine = LiveCoachEngine(_ExplodingReader("sample"))
        for _ in range(3):
            state = engine.tick()
            assert state.hint_text == "Нет данных телеметрии"


class TestBufferAccessAndReset:
    def test_buffer_is_rolling(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader(), max_samples=10)
        assert isinstance(engine.buffer, RollingTelemetryBuffer)
        assert engine.buffer.max_samples == 10

    def test_max_samples_capacity(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader(), max_samples=3)
        for _ in range(5):
            engine.tick()
        assert len(engine.buffer) == 3

    def test_reset_clears_buffer(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        engine.tick()
        engine.tick()
        assert len(engine.buffer) == 2
        engine.reset()
        assert len(engine.buffer) == 0

    def test_reset_then_tick_again(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        engine.tick()
        engine.reset()
        state = engine.tick()
        assert isinstance(state, OverlayState)
        assert len(engine.buffer) == 1


class TestRunGenerator:
    def test_run_yields_overlay_states(self):
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        gen = engine.run(interval_s=0.0)
        states = [next(gen) for _ in range(3)]
        assert all(isinstance(s, OverlayState) for s in states)
        assert len(engine.buffer) == 3


class TestLastSampleAndError:
    """Phase 7: диагностика последнего тика (last_sample/last_error)."""

    def test_initial_state_no_data(self):
        """До первого тика last_sample/last_error — None (данных нет)."""
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        assert engine.last_sample is None
        assert engine.last_error is None

    def test_success_sets_sample_clears_error(self):
        """Успешный тик: last_sample = отсчёт ридера, last_error = None."""
        engine = LiveCoachEngine(_GoodScoringReader())
        state = engine.tick()
        assert isinstance(state, OverlayState)
        assert isinstance(engine.last_sample, TelemetrySample)
        assert engine.last_sample is not None
        assert engine.last_sample.time == 0.02
        assert engine.last_sample.speed == 150.0
        assert engine.last_sample.rpm == 5000.0
        assert engine.last_error is None

    def test_failure_sets_error_clears_sample(self):
        """Падающий ридер: last_error = "{TypeName}: {exc}", sample=None."""
        engine = LiveCoachEngine(_ExplodingReader("sample"))
        state = engine.tick()
        # Деградация как раньше: резервный OverlayState.
        assert isinstance(state, OverlayState)
        assert state.on_track is False
        assert state.hint_text == "Нет данных телеметрии"
        assert state.hint_level == "info"
        # Диагностика: ошибка есть, sample сброшен.
        assert engine.last_sample is None
        assert engine.last_error is not None
        assert engine.last_error.startswith("RuntimeError:")
        assert "shared memory недоступна" in engine.last_error

    def test_recovery_after_failure(self):
        """После серии падений успешный тик сбрасывает last_error в None."""
        reader = _ExplodingReader("sample")
        engine = LiveCoachEngine(reader)
        # Падение -> ошибка есть.
        engine.tick()
        assert engine.last_error is not None
        # Восстановление: ридер больше не падает -> диагностика чистая.
        reader._fail_on = "never"
        engine.tick()
        assert engine.last_error is None
        assert engine.last_sample is not None

    def test_properties_read_only(self):
        """last_sample/last_error — только для чтения (сеттер отсутствует)."""
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        with pytest.raises(AttributeError):
            engine.last_sample = TelemetrySample()  # type: ignore[misc]
        with pytest.raises(AttributeError):
            engine.last_error = "boom"  # type: ignore[misc]
