"""Тесты адаптера live shared memory.

Mock-путь (существующие тесты) + реальный путь Phase 5a: вендоренный
pyRfactor2SharedMemory тестируется детерминированно, БЕЗ реальной LMU —
SimInfoAPI заменяется duck-typed заглушкой, данные берутся из реальных
вендоренных ctypes-структур rF2data.
"""

from __future__ import annotations

import ctypes
import math
from types import SimpleNamespace

from lmultra.adapters.shared_memory import (
    LiveTelemetryReader,
    MockLiveTelemetryReader,
    live_reader,
)
from lmultra.models import LiveScoring, TelemetrySample
from lmultra.vendor.pyRfactor2SharedMemory import rF2data


def test_mock_reader_available():
    reader = MockLiveTelemetryReader()
    assert reader.available() is True


def test_mock_reader_time_grows():
    reader = MockLiveTelemetryReader()
    times = [reader.read_sample().time for _ in range(10)]
    for prev, cur in zip(times, times[1:]):
        assert cur > prev, "время должно строго расти"
    # Шаг 0.02 c = 50 Гц.
    for prev, cur in zip(times, times[1:]):
        assert abs((cur - prev) - 0.02) < 1e-6


def test_mock_reader_fields_in_range(mock_live_reader):
    for _ in range(50):
        s = mock_live_reader.read_sample()
        assert s.time is not None
        assert s.speed is not None and s.speed >= 0.0
        assert s.throttle is not None and 0.0 <= s.throttle <= 1.0
        assert s.brake is not None and 0.0 <= s.brake <= 1.0
        assert s.rpm is not None and s.rpm >= 0.0
        assert s.gear is not None and 1 <= s.gear <= 8
        assert s.steering is not None  # знак может быть любым
        assert s.yaw_rate is not None


def test_mock_reader_deterministic_sequence():
    """Два ридера с одинаковым start_index дают одинаковую последовательность."""
    a = MockLiveTelemetryReader()
    b = MockLiveTelemetryReader()
    for _ in range(20):
        sa, sb = a.read_sample(), b.read_sample()
        assert sa == sb


def test_factory_returns_reader():
    assert isinstance(live_reader(mock=True), MockLiveTelemetryReader)
    assert isinstance(live_reader(), LiveTelemetryReader)


# ---------------------------------------------------------------------------
# Phase 5a: реальный путь — вендоренный pyRfactor2SharedMemory.
# Детерминированно, БЕЗ реальной LMU: SimInfoAPI заменяется duck-typed
# заглушкой, данные — реальными вендоренными ctypes-структурами rF2data.
# ---------------------------------------------------------------------------


class _FakeSimInfoAPI:
    """Заглушка SimInfoAPI: те же имена методов, что у вендоренной."""

    def __init__(self, tele=None, scor=None, shm=True, rf2_raises=False,
                 on_track=True, track_name=b"Spa-Francorchamps"):
        self._tele = tele
        self._scor = scor
        self._shm = shm
        self._rf2_raises = rf2_raises
        self._on_track = on_track
        self.Rf2Scor = SimpleNamespace(
            mScoringInfo=SimpleNamespace(mTrackName=track_name)
        )
        self.closed_calls = 0

    def isSharedMemoryAvailable(self):
        return self._shm

    def isRF2running(self):
        if self._rf2_raises:
            raise RuntimeError("psutil отсутствует (симуляция)")
        return True

    def playersVehicleTelemetry(self):
        return self._tele

    def playersVehicleScoring(self):
        return self._scor

    def isOnTrack(self):
        return self._on_track

    def close(self):
        self.closed_calls += 1


def _fake_telemetry():
    """Известный rF2VehicleTelemetry с контрольными числами (rF2data)."""
    t = rF2data.rF2VehicleTelemetry()
    t.mElapsedTime = 12.5
    t.mLocalVel.x, t.mLocalVel.y, t.mLocalVel.z = 30.0, 40.0, 0.0  # |v|=50 м/с
    t.mEngineRPM = 7000.0
    t.mUnfilteredThrottle = 0.75
    t.mUnfilteredBrake = 0.25
    t.mUnfilteredSteering = 0.5        # -1..1 -> град: 0.5*220 = 110
    t.mLocalRot.z = 1.0                # рад/с -> град/с
    t.mGear = 4
    t.mLocalAccel.x = 9.81             # м/с² -> g: продольное 1.0
    t.mLocalAccel.y = -4.905           # поперечное -0.5
    for w in t.mWheels:
        w.mStaticUndeflectedRadius = 33   # см -> 0.33 м
        w.mRotation = 50.0                # рад/с -> 50*0.33*3.6 = 59.4 км/ч
        w.mTemperature[0] = 300.15        # К -> °C: 27.0
        w.mTemperature[1] = 305.15        # °C: 32.0
        w.mTemperature[2] = 310.15        # °C: 37.0
        w.mSuspensionDeflection = 0.05    # м -> мм: 50.0
        w.mBrakeTemp = 250.0              # °C прямое
    return t


def test_live_reader_available_true_when_shm_ok():
    api = _FakeSimInfoAPI(shm=True)
    assert LiveTelemetryReader(api=api).available() is True


def test_live_reader_available_false_when_no_shm():
    api = _FakeSimInfoAPI(shm=False)
    assert LiveTelemetryReader(api=api).available() is False


def test_live_reader_available_survives_rf2_error():
    # isRF2running бросает (например, без psutil) — available() НЕ падает.
    api = _FakeSimInfoAPI(shm=True, rf2_raises=True)
    assert LiveTelemetryReader(api=api).available() is True


def test_live_reader_read_sample_maps_units():
    api = _FakeSimInfoAPI(tele=_fake_telemetry())
    s = LiveTelemetryReader(api=api).read_sample()
    # скорость: |mLocalVel| = 50 м/с -> 180 км/ч
    assert s.speed == 180.0
    # педали: ratio 0..1
    assert s.throttle == 0.75
    assert s.brake == 0.25
    # руль: -1..1 -> град (x STEER_RANGE_DEG=220.0)
    assert s.steering == 110.0
    # передача: int (-1=R, 0=N, 1+ вперёд)
    assert s.gear == 4 and isinstance(s.gear, int)
    # ускорения: м/с² -> g (÷9.81)
    assert abs(s.lateral_accel - (-0.5)) < 1e-9
    assert abs(s.longitudinal_accel - 1.0) < 1e-9
    # прочие поля
    assert s.time == 12.5
    assert s.rpm == 7000.0
    assert abs(s.yaw_rate - 180.0 / math.pi) < 1e-9  # 1 рад/с -> град/с
    # колёса: рад/с * м * 3.6 -> км/ч; К -> °C; м -> мм
    assert abs(s.wheel_speed_fl - 59.4) < 1e-6
    assert s.tire_fl_inner == 27.0
    assert s.tire_fr_middle == 32.0
    assert s.tire_rl_outer == 37.0
    assert s.suspension_travel_fl == 50.0
    assert s.brake_temp_rr == 250.0


def test_live_reader_read_sample_unavailable_returns_empty():
    api = _FakeSimInfoAPI(shm=False)
    s = LiveTelemetryReader(api=api).read_sample()
    assert isinstance(s, TelemetrySample)
    assert s.time is None and s.speed is None and s.gear is None


def test_live_reader_read_scoring_maps():
    scor = rF2data.rF2VehicleScoring()
    scor.mSector = 2                      # rF2: 0=S3, 1=S1, 2=S2 -> sector 2
    scor.mTimeIntoLap = 45.5
    scor.mLastLapTime = 91.2
    scor.mBestLapTime = 90.5
    scor.mLastSector1 = 30.0
    scor.mLastSector2 = 75.0              # кумулятивно -> чистый S2 = 45.0
    scor.mBestSector1 = 29.0
    scor.mBestSector2 = 73.0              # -> чистый S2 = 44.0
    scor.mInPits = 1
    # c_ubyte*64: явный экземпляр массива (bytes/list -> TypeError в ctypes)
    scor.mVehicleName = (ctypes.c_ubyte * 64)(
        *b"McLaren 720S GT3 Evo".ljust(64, b"\0"))
    tele = rF2data.rF2VehicleTelemetry()
    tele.mLapNumber = 7
    api = _FakeSimInfoAPI(tele=tele, scor=scor, on_track=True)
    ls = LiveTelemetryReader(api=api).read_scoring()
    assert ls.lap_number == 7
    assert ls.sector == 2
    assert ls.current_lap_time == 45.5
    assert ls.last_lap_time == 91.2
    assert ls.best_lap_time == 90.5
    assert ls.last_sector1 == 30.0
    assert ls.last_sector2 == 45.0
    assert ls.best_sector1 == 29.0
    assert ls.best_sector2 == 44.0
    assert ls.in_pits is True
    assert ls.on_track is True
    assert ls.track_name == "Spa-Francorchamps"
    assert ls.vehicle_name == "McLaren 720S GT3 Evo"


def test_live_reader_sector_nomenclature_map():
    # rF2 mSector: 0=sector3, 1=sector1, 2=sector2 -> канонические 1/2/3.
    for raw, expected in ((0, 3), (1, 1), (2, 2)):
        scor = rF2data.rF2VehicleScoring()
        scor.mSector = raw
        api = _FakeSimInfoAPI(scor=scor)
        ls = LiveTelemetryReader(api=api).read_scoring()
        assert ls.sector == expected


def test_live_reader_read_scoring_unavailable_returns_defaults():
    api = _FakeSimInfoAPI(shm=False)
    ls = LiveTelemetryReader(api=api).read_scoring()
    assert isinstance(ls, LiveScoring)
    assert ls.lap_number is None and ls.in_pits is False
    assert ls.track_name == ""


def test_live_reader_close_releases_api():
    api = _FakeSimInfoAPI()
    reader = LiveTelemetryReader(api=api)
    reader.close()
    assert api.closed_calls == 1
    assert reader._api is None
    reader.close()  # идемпотентен: повторный close не бросает
    assert api.closed_calls == 1


def test_lazy_import_does_not_touch_shared_memory():
    # Контракт Phase 5a: import пакета НЕ читает shared memory —
    # SimInfoAPI не создаётся при импорте; конструктор ленив.
    import sys

    import lmultra.adapters  # noqa: F401
    reader = LiveTelemetryReader()
    assert reader._api is None
    assert ("lmultra.vendor.pyRfactor2SharedMemory.sharedMemoryAPI"
            not in sys.modules)


def test_live_scoring_defaults():
    ls = LiveScoring()
    assert ls.lap_number is None
    assert ls.sector is None
    assert ls.current_lap_time is None
    assert ls.last_lap_time is None
    assert ls.best_lap_time is None
    assert ls.last_sector1 is None
    assert ls.last_sector2 is None
    assert ls.best_sector1 is None
    assert ls.best_sector2 is None
    assert ls.in_pits is False
    assert ls.on_track is False
    assert ls.track_name == ""
    assert ls.vehicle_name == ""


def test_live_scoring_backward_compatible_constructor():
    # Все поля именованные и опциональны: частичный конструктор валиден.
    ls = LiveScoring(lap_number=3, sector=2, best_lap_time=90.5)
    assert ls.lap_number == 3 and ls.sector == 2
    assert ls.best_lap_time == 90.5
    assert ls.current_lap_time is None and ls.in_pits is False
    # Позиционный конструктор (порядок полей dataclass стабилен).
    ls2 = LiveScoring(5, 1, 10.0, 95.0, 90.0, 30.0, 45.0, 29.0, 44.0,
                      False, True, "Spa", "Car")
    assert ls2.lap_number == 5 and ls2.on_track is True
    assert ls2.vehicle_name == "Car"
