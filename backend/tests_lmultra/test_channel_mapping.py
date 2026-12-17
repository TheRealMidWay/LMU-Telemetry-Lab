"""Тесты channel_mapping.canonicalize_telemetry (реальные каналы LMU -> канон).

Phase 2. Фикстуры строятся вручную через models.TelemetryData /
models.ChannelSeries (имена/единицы по docs/REAL_SCHEMA.md) — без реальных
файлов и запущенной игры. Проверяются: маппинг реальных имён,
нормализация единиц, ресемплинг к оси времени Time, идемпотентность,
физический yaw-прокси из G Force Lat + Speed с авто-калибровкой знака
(_detect_lat_sign), сохранение реального YawRate, полный профиль на
реальных именах.
"""

from __future__ import annotations

import math

from lmultra.channel_mapping import (
    STEER_RANGE_DEG,
    _detect_lat_sign,
    canonicalize_telemetry,
)
from lmultra.models import ChannelSeries, TelemetryData
from lmultra.telemetry_analyzer import analyze_driver_style


def _ch(name: str, unit: str, data: list, freq: float = 100.0) -> ChannelSeries:
    return ChannelSeries(name=name, unit=unit, data=list(data), frequency_hz=freq)


def _real_style_td(n_corners: int = 3, per: int = 100) -> TelemetryData:
    """Фазы straight->braking->turn_in->apex->exit на РЕАЛЬНЫХ именах LMU.

    Единицы по REAL_SCHEMA.md: Ground Speed км/ч, Throttle/Brake Pos %,
    Steering Pos %, Wheel Speed-* м/с, TyresTempLeft/Right-* C,
    G Force Lat/Long G, GPS Time с, Engine RPM RPM, Gear событие.
    """
    speed: list[float] = []
    thr: list[float] = []
    brk: list[float] = []
    stw: list[float] = []
    lat: list[float] = []
    lon: list[float] = []
    rpm: list[float] = []
    gps_t: list[float] = []
    gear: list[float] = []
    ws = {w: [] for w in ("FL", "FR", "RL", "RR")}
    tl = {w: [] for w in ("FL", "FR", "RL", "RR")}
    tr = {w: [] for w in ("FL", "FR", "RL", "RR")}

    for c in range(n_corners):
        sign = 1.0 if c % 2 == 0 else -1.0
        for j in range(per):
            t = j / per
            if t < 0.25:        # straight
                spd, th, bk = 220.0, 90.0, 2.0
                sw = 0.0
            elif t < 0.45:      # braking
                p = (t - 0.25) / 0.20
                spd, th = 220.0 - 120.0 * p, 0.0
                bk, sw = 20.0 + 70.0 * p, 0.0
            elif t < 0.65:      # turn_in
                p = (t - 0.45) / 0.20
                spd = 100.0
                th, bk = 10.0 + 20.0 * p, 60.0
                sw = sign * 80.0 * p
            elif t < 0.80:      # apex
                spd, th, bk = 100.0, 40.0, 30.0
                sw = sign * 80.0
            else:               # exit
                p = (t - 0.80) / 0.20
                spd = 100.0 + 120.0 * p
                th, bk = 40.0 + 50.0 * p, 10.0
                sw = sign * 80.0 * (1.0 - p)

            speed.append(spd)
            thr.append(th)
            brk.append(bk)
            stw.append(sw)
            # G Force Lat: знаковая (знак = направление поворота), |G| <= 2.
            lat.append(sign * min(2.0, 0.017 * abs(sw)))
            # G Force Long: торможение отрицательное, разгон положительный.
            if bk > 50.0:
                lon.append(-0.8)
            elif th > 50.0:
                lon.append(0.2)
            else:
                lon.append(0.05)
            rpm.append(2500.0 + spd * 25.0)
            gps_t.append(len(speed) / 100.0)
            gear.append(float(int(spd / 45.0) + 1))
            for w in ("FL", "FR", "RL", "RR"):
                ws[w].append(spd / 3.6)      # м/с
                tl[w].append(88.0 + c)       # внутренняя зона, C
                tr[w].append(96.0 + c)       # внешняя зона, C

    channels = [
        _ch("Ground Speed", "km/h", speed),
        _ch("Throttle Pos", "%", thr),
        _ch("Brake Pos", "%", brk),
        _ch("Steering Pos", "%", stw),
        _ch("Engine RPM", "RPM", rpm),
        _ch("GPS Time", "s", gps_t),
        _ch("G Force Lat", "G", lat, 10.0),
        _ch("G Force Long", "G", lon, 10.0),
        _ch("Gear", "", gear, 0.0),
    ]
    for w in ("FL", "FR", "RL", "RR"):
        channels.append(_ch(f"Wheel Speed-{w}", "m/s", ws[w]))
        channels.append(_ch(f"TyresTempLeft-{w}", "C", tl[w]))
        channels.append(_ch(f"TyresTempRight-{w}", "C", tr[w]))
    return TelemetryData(channels=channels)


def test_real_names_mapped_to_canonical():
    """Ground Speed->Speed, Steering Pos->Steering, Wheel/Tyres->канон."""
    td = TelemetryData(channels=[
        _ch("Ground Speed", "km/h", [100.0]),
        _ch("Steering Pos", "%", [50.0]),
        _ch("Wheel Speed-FL", "m/s", [27.78]),
        _ch("TyresTempLeft-FL", "C", [85.0]),
        _ch("TyresTempRight-FL", "C", [95.0]),
    ])
    out = canonicalize_telemetry(td)
    names = {ch.name for ch in out.channels}
    assert {"Speed", "Steering", "WheelSpeedFL", "TireTempFL_I",
            "TireTempFL_O"} <= names


def test_unit_normalization():
    """% -> ratio (Throttle/Brake), % -> deg (Steering), м/с -> км/ч (Wheel)."""
    td = TelemetryData(channels=[
        _ch("Throttle Pos", "%", [50.0], 50.0),
        _ch("Brake Pos", "%", [100.0], 50.0),
        _ch("Wheel Speed-FL", "m/s", [27.78], 100.0),
        _ch("Steering Pos", "%", [50.0, 100.0], 100.0),
    ])
    out = canonicalize_telemetry(td)
    by = {ch.name: ch for ch in out.channels}
    assert abs(by["Throttle"].data[0] - 0.5) < 1e-9
    assert by["Throttle"].unit == "ratio"
    assert abs(by["Brake"].data[0] - 1.0) < 1e-9
    assert by["Brake"].unit == "ratio"
    assert abs(by["WheelSpeedFL"].data[0] - 100.0) < 0.05  # 27.78 м/с
    assert by["WheelSpeedFL"].unit == "km/h"
    # Steering Pos % -> deg при STEER_RANGE_DEG=220.0:
    # 50% -> 110.0 deg, 100% -> 220.0 deg.
    assert abs(by["Steering"].data[0] - 110.0) < 1e-9
    assert abs(by["Steering"].data[1] - 220.0) < 1e-9
    assert abs(by["Steering"].data[1] - STEER_RANGE_DEG) < 1e-9
    assert by["Steering"].unit == "deg"


def test_idempotent():
    """canonicalize(canonicalize(td)) == canonicalize(td) (имена+данные+единицы)."""
    td = _real_style_td()
    once = canonicalize_telemetry(td)
    twice = canonicalize_telemetry(once)
    assert [c.name for c in once.channels] == [c.name for c in twice.channels]
    for a, b in zip(once.channels, twice.channels):
        assert a.unit == b.unit, f"канал {a.name}: единица изменилась"
        assert a.data == b.data, f"канал {a.name}: данные изменились"
        assert a.frequency_hz == b.frequency_hz


def test_yaw_proxy_from_g_force_lat():
    """Нет YawRate + есть G Force Lat И Speed -> физический yaw-прокси."""
    lat = [0.5, -1.0, 0.0, 1.5, -0.5]
    speed_kmh = [36.0, 72.0, 108.0, 18.0, 90.0]
    td = TelemetryData(channels=[
        _ch("Steering Pos", "%", [50.0] * 5),
        _ch("G Force Lat", "G", lat, 10.0),
        _ch("Ground Speed", "km/h", speed_kmh),
    ])
    out = canonicalize_telemetry(td)
    yaw = out.channel("YawRate")
    assert yaw is not None, "yaw-прокси не построен"
    assert yaw.unit == "deg/s"
    assert len(yaw.data) == 5
    # 5 отсчётов < _SIGN_MIN_SAMPLES -> дефолтный знак +1.0 (не инвертировать):
    # yaw_degps[i] == +lat[i] * 9.81 / max(speed_kmh[i]/3.6, 1.0) * 180/pi
    for i in range(5):
        expected = lat[i] * 9.81 / max(speed_kmh[i] / 3.6, 1.0) * (180.0 / math.pi)
        assert abs(yaw.data[i] - expected) < 1e-9
    assert any(v < 0 for v in yaw.data)  # знак следует за lat (дефолт +1.0)


def test_no_speed_no_yaw_proxy():
    """Нет Speed -> yaw-прокси НЕ строится (одного LateralAccel мало)."""
    td = TelemetryData(channels=[
        _ch("Steering Pos", "%", [50.0] * 20),
        _ch("G Force Lat", "G", [1.2] * 20, 10.0),
    ])
    out = canonicalize_telemetry(td)
    assert out.channel("LateralAccel") is not None
    assert out.channel("YawRate") is None


def test_detect_lat_sign_agreeing():
    """Устойчивые повороты: sign(lat)==sign(steering) -> +1.0 (не инвертировать).

    Знак «G Force Lat» у подавляющего большинства машин LMU совпадает
    со знаком «Steering Pos» — дефолт авто-калибровки не инвертировать.
    """
    n = 60
    stw = [40.0 if (i // 10) % 2 == 0 else -40.0 for i in range(n)]
    lat = [1.2 if s > 0 else -1.2 for s in stw]
    spd = [100.0] * n
    sign = _detect_lat_sign(
        _ch("LateralAccel", "G", lat, 10.0),
        _ch("Steering", "deg", stw),
        _ch("Speed", "km/h", spd),
    )
    assert sign == 1.0


def test_detect_lat_sign_opposite():
    """sign(lat)==-sign(steering) -> -1.0 (инвертировать lat)."""
    n = 60
    stw = [40.0 if (i // 10) % 2 == 0 else -40.0 for i in range(n)]
    lat = [-1.2 if s > 0 else 1.2 for s in stw]
    spd = [100.0] * n
    sign = _detect_lat_sign(
        _ch("LateralAccel", "G", lat, 10.0),
        _ch("Steering", "deg", stw),
        _ch("Speed", "km/h", spd),
    )
    assert sign == -1.0


def test_detect_lat_sign_insufficient_default():
    """Пустые/недостаточные данные -> +1.0 (дефолт: не инвертировать).

    Три варианта дефолта: пустые каналы; мало отсчётов (ниже
    _SIGN_MIN_SAMPLES = 50) даже с явно противоположными знаками; все
    отсчёты ниже порогов информативности (|stw| <= 15 deg,
    |lat| <= 0.8 G, speed <= 40 km/h — шум, знак неинформативен).
    """
    # Пустые данные.
    assert _detect_lat_sign(
        _ch("LateralAccel", "G", [], 10.0),
        _ch("Steering", "deg", []),
        _ch("Speed", "km/h", []),
    ) == 1.0
    # Мало отсчётов при противоположных знаках: total < _SIGN_MIN_SAMPLES
    # -> дефолт +1.0 (иначе было бы -1.0).
    assert _detect_lat_sign(
        _ch("LateralAccel", "G", [-1.2] * 10, 10.0),
        _ch("Steering", "deg", [40.0] * 10),
        _ch("Speed", "km/h", [100.0] * 10),
    ) == 1.0
    # Все отсчёты — шум ниже порогов информативности -> дефолт +1.0.
    assert _detect_lat_sign(
        _ch("LateralAccel", "G", [0.1] * 60, 10.0),
        _ch("Steering", "deg", [5.0] * 60),
        _ch("Speed", "km/h", [10.0] * 60),
    ) == 1.0


def test_resample_to_master_time_axis():
    """Brake вдвое короче Time -> ресемпл к длине Time, интерполяция."""
    td = TelemetryData(channels=[
        _ch("GPS Time", "s", [i * 0.01 for i in range(21)], 100.0),
        _ch("Brake Pos", "%", [float(10 * i) for i in range(11)], 50.0),
    ])
    out = canonicalize_telemetry(td)
    brake = out.channel("Brake")
    assert len(brake.data) == 21  # == длине Time (master)
    assert brake.unit == "ratio"
    assert brake.frequency_hz == 100.0  # частота master-канала
    # Линейный разгон 0..100 % -> ratio 0..1; контрольные точки интерполяции:
    assert abs(brake.data[0] - 0.0) < 1e-9
    assert abs(brake.data[1] - 0.05) < 1e-9   # x=0.5 -> середина 0.0/0.1
    assert abs(brake.data[10] - 0.5) < 1e-9   # середина ряда
    assert abs(brake.data[20] - 1.0) < 1e-9


def test_events_not_resampled():
    """Событийные каналы (freq 0) сохраняют свою длину."""
    td = TelemetryData(channels=[
        _ch("GPS Time", "s", [i * 0.01 for i in range(21)], 100.0),
        _ch("Gear", "", [1.0, 2.0, 3.0, 4.0, 5.0], 0.0),
    ])
    out = canonicalize_telemetry(td)
    gear = out.channel("Gear")
    assert gear is not None
    assert len(gear.data) == 5  # не ресемплин под 21


def test_real_yaw_preserved_no_proxy():
    """Если Yaw Rate присутствует — он сохраняется, прокси НЕ строится."""
    td = TelemetryData(channels=[
        _ch("Yaw Rate", "deg/s", [10.0, -20.0]),   # реальное альт-имя
        _ch("G Force Lat", "G", [0.5, 0.5], 10.0),
        _ch("Steering", "deg", [0.0] * 2),
    ])
    out = canonicalize_telemetry(td)
    yaw = out.channel("YawRate")
    assert yaw is not None
    assert yaw.data == [10.0, -20.0]  # исходные данные, не прокси
    assert out.channel("Yaw Rate") is None  # переименован, не дубликат
    assert sum(1 for c in out.channels if c.name == "YawRate") == 1


def test_metadata_and_unknown_channels_preserved():
    """metadata/version сохраняются; неизвестный канал — passthrough."""
    td = TelemetryData(
        channels=[
            _ch("Ground Speed", "km/h", [120.0]),
            _ch("Wind Speed", "m/s", [4.0, 5.0], 1.0),  # неизвестный канал
        ],
        metadata={"CarName": "Test Car", "CarClass": "GT3"},
        version="1",
    )
    out = canonicalize_telemetry(td)
    assert out.metadata == {"CarName": "Test Car", "CarClass": "GT3"}
    assert out.version == "1"
    assert out.channel("Speed").data == [120.0]
    ws = out.channel("Wind Speed")
    assert ws is not None and ws.data == [4.0, 5.0] and ws.frequency_hz == 1.0


def test_analyze_driver_style_real_names():
    """Полный профиль на реальных именах: ненулевые зоны/повороты."""
    td = _real_style_td()
    p = analyze_driver_style(td)
    assert p.braking.n_zones == 3
    assert p.braking.peak_brake_max > 0.5
    assert p.cornering.n_corners == 3
    assert p.exit.throttle_onset_rate_peak > 0.0
    assert p.tires.avg_spread > 0.0
    assert p.summary