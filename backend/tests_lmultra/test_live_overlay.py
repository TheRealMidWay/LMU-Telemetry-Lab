"""Тесты live_overlay.py (Phase 5c).

Детерминированные: build_overlay_state на известном LiveTiming —
прокидывание полей, hint_text/hint_level по всем веткам, форматирование
+.2f с явным знаком, дефолты OverlayState (обратная совместимость
конструктора). БЕЗ реальной LMU.
"""

from __future__ import annotations

from lmultra.live_overlay import (
    HINT_GOOD_DELTA,
    HINT_WARN_DELTA,
    OverlayState,
    build_overlay_state,
)
from lmultra.live_timing import LiveTiming


class TestOverlayStateDefaults:
    """OverlayState: ВСЕ поля с дефолтами — обратная совместимость."""

    def test_defaults(self):
        s = OverlayState()
        assert s.lap_number == 0
        assert s.sector == 0
        assert s.current_lap_time is None
        assert s.current_sector_time is None
        assert s.last_lap_time is None
        assert s.best_lap_time is None
        assert s.gap_last_lap is None
        assert s.gap_current_sector is None
        assert s.in_pits is False
        assert s.on_track is False
        assert s.hint_text == ""
        assert s.hint_level == "info"

    def test_partial_kwargs_backward_compatible(self):
        s = OverlayState(
            lap_number=7, sector=2, on_track=True,
            hint_text="S2: +0.35 с", hint_level="warn",
        )
        assert s.lap_number == 7
        assert s.sector == 2
        assert s.on_track is True
        assert s.hint_text == "S2: +0.35 с"
        assert s.hint_level == "warn"
        # Непереданные поля остаются дефолтами.
        assert s.current_lap_time is None
        assert s.gap_last_lap is None
        assert s.in_pits is False


class TestBuildOverlayStatePassthrough:
    def test_passthrough_all_fields(self):
        timing = LiveTiming(
            lap_number=7,
            sector=2,
            current_lap_time=40.0,
            current_sector_time=20.0,
            last_lap_time=95.0,
            best_lap_time=94.0,
            gap_last_lap=1.0,
            gap_current_sector=-0.5,
            in_pits=False,
            on_track=True,
        )
        s = build_overlay_state(timing)
        assert s.lap_number == 7
        assert s.sector == 2
        assert s.current_lap_time == 40.0
        assert s.current_sector_time == 20.0
        assert s.last_lap_time == 95.0
        assert s.best_lap_time == 94.0
        assert s.gap_last_lap == 1.0
        assert s.gap_current_sector == -0.5
        assert s.in_pits is False
        assert s.on_track is True

    def test_empty_timing_graceful(self):
        # LiveTiming() — on_track=False -> подсказка «нет телеметрии».
        s = build_overlay_state(LiveTiming())
        assert s.on_track is False
        assert s.lap_number == 0
        assert s.hint_text == "Нет данных телеметрии"
        assert s.hint_level == "info"

    def test_lap_number_none_degrades_to_zero(self):
        timing = LiveTiming(lap_number=None, sector=1, on_track=True)
        s = build_overlay_state(timing)
        assert s.lap_number == 0


class TestHintTextRules:
    def test_not_on_track(self):
        # on_track=False приоритетнее in_pits и gap-ов.
        t = LiveTiming(
            on_track=False, in_pits=True, lap_number=3, sector=1,
            gap_last_lap=0.5,
        )
        s = build_overlay_state(t)
        assert s.hint_text == "Нет данных телеметрии"
        assert s.hint_level == "info"
        # Прокидывание полей всё равно происходит.
        assert s.lap_number == 3
        assert s.in_pits is True

    def test_in_pits(self):
        t = LiveTiming(on_track=True, in_pits=True, sector=2)
        s = build_overlay_state(t)
        assert s.hint_text == "Пит-лейн"
        assert s.hint_level == "info"

    def test_sector_gap_good(self):
        # Phase 10: в секторе 2 показывается дельта S1-сплита (метка S{sector-1}).
        t = LiveTiming(on_track=True, sector=2, gap_current_sector=-0.10)
        s = build_overlay_state(t)
        assert s.hint_text == "S1: -0.10 с"
        assert s.hint_level == "good"

    def test_sector_gap_info(self):
        t = LiveTiming(on_track=True, sector=1, gap_current_sector=0.0)
        s = build_overlay_state(t)
        assert s.hint_text == "S1: +0.00 с"
        assert s.hint_level == "info"

    def test_sector_gap_warn(self):
        # Phase 10: в секторе 3 показывается накопленная дельта S1+S2 (метка S{sector-1}).
        t = LiveTiming(on_track=True, sector=3, gap_current_sector=0.35)
        s = build_overlay_state(t)
        assert s.hint_text == "S2: +0.35 с"
        assert s.hint_level == "warn"

    def test_boundary_good_delta(self):
        # gap == HINT_GOOD_DELTA ровно -> "good" (<=).
        t = LiveTiming(
            on_track=True, sector=1, gap_current_sector=HINT_GOOD_DELTA
        )
        s = build_overlay_state(t)
        assert s.hint_level == "good"

    def test_boundary_warn_delta(self):
        # gap == HINT_WARN_DELTA ровно -> "info" (warn только строго >).
        t = LiveTiming(
            on_track=True, sector=1, gap_current_sector=HINT_WARN_DELTA
        )
        s = build_overlay_state(t)
        assert s.hint_level == "info"
        # Чуть выше порога -> "warn".
        t2 = LiveTiming(
            on_track=True, sector=1,
            gap_current_sector=HINT_WARN_DELTA + 0.01,
        )
        s2 = build_overlay_state(t2)
        assert s2.hint_level == "warn"

    def test_lap_gap_hint_good(self):
        t = LiveTiming(
            on_track=True, sector=1, gap_current_sector=None,
            gap_last_lap=-0.12,
        )
        s = build_overlay_state(t)
        assert s.hint_text == "Круг: -0.12 с"
        assert s.hint_level == "good"

    def test_lap_gap_hint_warn(self):
        t = LiveTiming(
            on_track=True, sector=2, gap_current_sector=None,
            gap_last_lap=0.45,
        )
        s = build_overlay_state(t)
        assert s.hint_text == "Круг: +0.45 с"
        assert s.hint_level == "warn"

    def test_sector_zero_skips_sector_hint(self):
        # sector 0 -> подсказка по сектору пропускается, смотрим gap_last_lap.
        t = LiveTiming(
            on_track=True, sector=0, gap_current_sector=0.5,
            gap_last_lap=-0.12,
        )
        s = build_overlay_state(t)
        assert s.hint_text == "Круг: -0.12 с"
        assert s.hint_level == "good"

    def test_no_gaps_known_sector(self):
        t = LiveTiming(on_track=True, sector=2)
        s = build_overlay_state(t)
        assert s.hint_text == "Сектор 2"
        assert s.hint_level == "info"

    def test_no_gaps_unknown_sector(self):
        # sector 0 и нет gap-ов -> пустая подсказка (деградация).
        t = LiveTiming(on_track=True, sector=0)
        s = build_overlay_state(t)
        assert s.hint_text == ""
        assert s.hint_level == "info"


class TestFormatting:
    def test_positive_sign_explicit(self):
        t = LiveTiming(on_track=True, sector=1, gap_current_sector=0.123)
        s = build_overlay_state(t)
        assert s.hint_text == "S1: +0.12 с"

    def test_negative_two_decimals(self):
        t = LiveTiming(on_track=True, sector=1, gap_current_sector=-0.056)
        s = build_overlay_state(t)
        assert s.hint_text == "S1: -0.06 с"

    def test_lap_gap_formatting(self):
        t = LiveTiming(
            on_track=True, sector=0, gap_current_sector=None,
            gap_last_lap=2.5,
        )
        s = build_overlay_state(t)
        assert s.hint_text == "Круг: +2.50 с"


class TestConstants:
    def test_thresholds(self):
        assert HINT_GOOD_DELTA == -0.05
        assert HINT_WARN_DELTA == 0.30
