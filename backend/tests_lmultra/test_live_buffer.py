"""Тесты RollingTelemetryBuffer (Phase 5b).

Детерминированные: TelemetrySample строятся напрямую, без рандома и
внешних источников. Проверяются: имена/единицы/длины каналов,
событийный характер Gear, сохранение None (не выдумывать),
кольцевое окно (отбрасывание старых, хронологический порядок), clear(),
пустой буфер -> пустой TelemetryData.
"""

from __future__ import annotations

import pytest

from lmultra.live_buffer import RollingTelemetryBuffer
from lmultra.models import TelemetrySample


def _sample(i: int, **overrides) -> TelemetrySample:
    """Детерминированный отсчёт: time = i * 0.1, остальные поля —
    константы, зависящие от i (проверяют транспонирование построчно).
    """
    base = dict(
        time=i * 0.1,
        speed=100.0 + i,
        rpm=3000.0 + 10.0 * i,
        throttle=0.5,
        brake=0.1 if i % 2 == 0 else 0.0,
        steering=-10.0 + i,
        yaw_rate=5.0 * i,
        gear=1 + (i % 8),
        wheel_speed_fl=90.0 + i,
        wheel_speed_fr=91.0 + i,
        wheel_speed_rl=89.0 + i,
        wheel_speed_rr=88.0 + i,
        lateral_accel=0.5 + 0.01 * i,
        longitudinal_accel=-0.3 + 0.01 * i,
    )
    base.update(overrides)
    return TelemetrySample(**base)


# ---------------------------------------------------------------------------
# append / len / clear
# ---------------------------------------------------------------------------

class TestBufferBasics:
    def test_append_and_len(self):
        buf = RollingTelemetryBuffer(max_samples=10)
        assert len(buf) == 0
        for i in range(5):
            buf.append(_sample(i))
        assert len(buf) == 5

    def test_clear(self):
        buf = RollingTelemetryBuffer()
        for i in range(5):
            buf.append(_sample(i))
        buf.clear()
        assert len(buf) == 0
        td = buf.to_telemetry_data()
        assert td.samples == []
        # Пустой буфер -> пустой TelemetryData (каналов нет).
        assert td.channels == []

    def test_invalid_max_samples(self):
        with pytest.raises(ValueError):
            RollingTelemetryBuffer(max_samples=0)
        with pytest.raises(ValueError):
            RollingTelemetryBuffer(max_samples=-5)

    def test_default_capacity(self):
        buf = RollingTelemetryBuffer()
        assert buf.max_samples == 1500


# ---------------------------------------------------------------------------
# Кольцевое окно
# ---------------------------------------------------------------------------

class TestRollingWindow:
    def test_overflow_drops_oldest(self):
        buf = RollingTelemetryBuffer(max_samples=3)
        for i in range(10):
            buf.append(_sample(i))
        assert len(buf) == 3
        td = buf.to_telemetry_data()
        # Порядок хронологический: останутся последние 3 (i=7,8,9).
        assert td.channel("Time").data == [0.7, 0.8, 0.9000000000000001] or \
            td.channel("Time").data == pytest.approx([0.7, 0.8, 0.9])
        assert td.channel("Speed").data == [107.0, 108.0, 109.0]

    def test_chronological_order_after_wrap(self):
        buf = RollingTelemetryBuffer(max_samples=4)
        for i in range(8):
            buf.append(_sample(i))
        times = buf.to_telemetry_data().channel("Time").data
        # Строго возрастающая хронология (i=4..7).
        assert times == sorted(times)
        assert times[0] == pytest.approx(0.4)
        assert times[-1] == pytest.approx(0.7)

    def test_append_after_clear_resets_window(self):
        buf = RollingTelemetryBuffer(max_samples=2)
        buf.append(_sample(0))
        buf.append(_sample(1))
        buf.append(_sample(2))  # i=0 вытеснен
        buf.clear()
        buf.append(_sample(100))
        td = buf.to_telemetry_data()
        assert len(td.samples) == 1
        assert td.channel("Time").data == [10.0]


# ---------------------------------------------------------------------------
# to_telemetry_data: каналы
# ---------------------------------------------------------------------------

class TestToTelemetryData:
    def test_channel_names_units_lengths(self):
        n = 6
        buf = RollingTelemetryBuffer(max_samples=n)
        for i in range(n):
            buf.append(_sample(i))
        td = buf.to_telemetry_data()

        expected = {
            "Time": "s",
            "Speed": "km/h",
            "RPM": "RPM",
            "Throttle": "ratio",
            "Brake": "ratio",
            "Steering": "deg",
            "YawRate": "deg/s",
            "LateralAccel": "G",
            "LongitudinalAccel": "G",
            "WheelSpeedFL": "km/h",
            "WheelSpeedFR": "km/h",
            "WheelSpeedRL": "km/h",
            "WheelSpeedRR": "km/h",
            # Per-wheel: 4 колеса x (3 зоны шин + подвеска + тормоз);
            # порядок группировки — по колесу (tire -> susp -> brake).
            "TireTempFL_I": "C", "TireTempFL_M": "C", "TireTempFL_O": "C",
            "SuspPosFL": "mm", "BrakeTempFL": "C",
            "TireTempFR_I": "C", "TireTempFR_M": "C", "TireTempFR_O": "C",
            "SuspPosFR": "mm", "BrakeTempFR": "C",
            "TireTempRL_I": "C", "TireTempRL_M": "C", "TireTempRL_O": "C",
            "SuspPosRL": "mm", "BrakeTempRL": "C",
            "TireTempRR_I": "C", "TireTempRR_M": "C", "TireTempRR_O": "C",
            "SuspPosRR": "mm", "BrakeTempRR": "C",
            "Gear": "",
        }
        assert td.n_channels == len(expected)
        names = [ch.name for ch in td.channels]
        assert names == list(expected.keys())  # порядок фиксирован
        for ch in td.channels:
            assert ch.unit == expected[ch.name]
            assert len(ch.data) == n  # длина = размер окна

    def test_gear_is_event_channel(self):
        buf = RollingTelemetryBuffer(max_samples=5)
        for i in range(5):
            buf.append(_sample(i))
        gear = buf.to_telemetry_data().channel("Gear")
        # Событийный канал: frequency_hz == 0.0, timestamps == time.
        assert gear.frequency_hz == 0.0
        assert gear.timestamps == [s.time for s in buf.to_telemetry_data().samples]
        assert gear.data == [1, 2, 3, 4, 5]  # 1 + (i % 8), i=0..4

    def test_continuous_channels_have_empty_timestamps(self):
        buf = RollingTelemetryBuffer(max_samples=3)
        for i in range(3):
            buf.append(_sample(i))
        td = buf.to_telemetry_data()
        for ch in td.channels:
            if ch.name != "Gear":
                assert ch.timestamps == []

    def test_values_transposed_per_row(self):
        buf = RollingTelemetryBuffer(max_samples=3)
        for i in range(3):
            buf.append(_sample(i))
        td = buf.to_telemetry_data()
        # Speed = 100 + i по строкам -> колонка.
        assert td.channel("Speed").data == [100.0, 101.0, 102.0]
        assert td.channel("Steering").data == [-10.0, -9.0, -8.0]
        # samples заполнены как есть (те же отсчёты, хронология).
        assert [s.time for s in td.samples] == [0.0, 0.1, 0.2]

    def test_none_values_not_fabricated(self):
        # Отсчёт с частичными None: None остаётся None в каналах.
        buf = RollingTelemetryBuffer(max_samples=2)
        buf.append(TelemetrySample(time=0.0, speed=120.0))  # остальное None
        buf.append(TelemetrySample(time=0.1, speed=None, throttle=0.7))
        td = buf.to_telemetry_data()
        speed = td.channel("Speed")
        assert speed.data == [120.0, None]  # НЕ 0, не выдумано
        rpm = td.channel("RPM")
        assert rpm.data == [None, None]  # канал создан, значения None
        thr = td.channel("Throttle")
        assert thr.data == [None, 0.7]
        gear = td.channel("Gear")
        assert gear.data == [None, None]
        assert gear.timestamps == [0.0, 0.1]

    def test_all_none_channel_still_created(self):
        # Зафиксированное решение: каналы со ВСЕМИ None создаются
        # (фиксированная колоночная схема), а не пропускаются.
        buf = RollingTelemetryBuffer(max_samples=2)
        buf.append(TelemetrySample())  # всё None
        buf.append(TelemetrySample())  # всё None
        td = buf.to_telemetry_data()
        assert td.channel("SuspPosRR") is not None
        assert td.channel("SuspPosRR").data == [None, None]

    def test_empty_buffer_gives_empty_telemetry_data(self):
        td = RollingTelemetryBuffer().to_telemetry_data()
        assert td.n_channels == 0
        assert td.samples == []
        assert td.n_samples == 0

    def test_to_telemetry_data_is_pure(self):
        # Повторный вызов не мутирует буфер и даёт эквивалентный результат.
        buf = RollingTelemetryBuffer(max_samples=4)
        for i in range(4):
            buf.append(_sample(i))
        td1 = buf.to_telemetry_data()
        td2 = buf.to_telemetry_data()
        assert len(buf) == 4
        assert [ch.name for ch in td1.channels] == \
               [ch.name for ch in td2.channels]
        assert td1.channel("Speed").data == td2.channel("Speed").data
        # Буфер не изменился после сериализации.
        assert len(buf.to_telemetry_data().samples) == 4

    def test_integration_with_mock_reader(self):
        # Смоук-путь Phase 5a -> 5b: MockLiveTelemetryReader -> буфер.
        from lmultra.adapters.shared_memory import (
            MockLiveTelemetryReader,
        )
        reader = MockLiveTelemetryReader()
        buf = RollingTelemetryBuffer(max_samples=500)
        for _ in range(500):
            buf.append(reader.read_sample())
        assert len(buf) == 500
        td = buf.to_telemetry_data()
        assert td.n_channels == 34  # 13 непрерывных + 20 per-wheel + Gear
        assert td.n_samples == 500
        assert td.channel("Time").data[0] == 0.0
        assert td.channel("Time").data[-1] == pytest.approx(9.98)
