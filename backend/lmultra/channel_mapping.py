"""Маппинг реальных имён/единиц каналов LMU -> канонические имена анализатора.

Phase 2. Реальные записи LMU (.duckdb, docs/REAL_SCHEMA.md) используют
имена каналов, отличные от канонических имён анализатора
(telemetry_analyzer.py). Этот модуль переименовывает реальные имена в
канонические и нормализует единицы, чтобы вся остальная аналитика
работала без изменений:

  Ground Speed (km/h)   -> Speed              (km/h, как есть)
  Throttle Pos (%)      -> Throttle           (ratio 0..1, делить на 100)
  Brake Pos (%)         -> Brake              (ratio 0..1, делить на 100)
  Steering Pos (%)      -> Steering           (deg = pct * STEER_RANGE_DEG/100)
  Engine RPM (RPM)      -> RPM                (как есть)
  GPS Time (s)          -> Time               (как есть)
  Gear (событие)        -> Gear               (как есть)
  Wheel Speed-FL..RR    -> WheelSpeedFL..RR   (m/s -> km/h, умножить на 3.6)
  TyresTempLeft-*       -> TireTemp*_I        (C, внутренняя зона шины)
  TyresTempRight-*      -> TireTemp*_O        (C, внешняя зона шины)
  G Force Lat (G)       -> LateralAccel       (G, знаковый)
  G Force Long (G)      -> LongitudinalAccel  (G, знаковый)
  Yaw Rate (deg/s)      -> YawRate            (как есть)

Yaw-прокси: если в записи НЕТ канала YawRate / "Yaw Rate", но есть
LateralAccel (G Force Lat) И Speed, создаётся синтетический канал
YawRate (deg/s) по физической формуле — ПОСЛЕ ресемплинга, чтобы lat
и speed были на одной временной оси:
    yaw_degps[i] = sign * lat_g[i] * 9.81 / max(speed_kmh[i] / 3.6, 1.0) * 180/pi
Знак lat НЕ фиксирован: единая инверсия неверна (её калибровка была
выполнена на аномальной записи Spa WRT #32:ITA). У подавляющего
большинства машин LMU знак «G Force Lat» СОВПАДАЕТ со знаком
«Steering Pos»; знак зависит от КОНКРЕТНОЙ ЗАПИСИ, а не от машины,
поэтому знак авто-калибруется (_detect_lat_sign) по знаковой
корреляции steering <-> lat внутри записи; дефолт (недостаточно
данных/ничья) — +1.0 (не инвертировать). Если Speed отсутствует,
yaw-прокси НЕ строится.

Ресемплинг: все непрерывные каналы выравниваются по длине канала Time
(master) линейной интерполяцией (resample_to_master); событийные каналы
(frequency_hz == 0, напр. Gear) не ресемплируются.

canonicalize_telemetry ИДЕМПОТЕНТНА: канал, уже имеющий каноническое
имя, проходит без изменений (нормализация повторно не применяется);
metadata / version / samples / laps сохраняются.

Только stdlib; никаких внешних зависимостей.
"""

from __future__ import annotations

import math

from lmultra.models import ChannelSeries, TelemetryData

# ---------------------------------------------------------------------------
# Фикстуры-константы (задокументированы; уточняются по реальным логам)
# ---------------------------------------------------------------------------

# Steering Pos (%): полу-замок руля гиперкара ~220 deg (100% = полу-замок).
# Откалибровано по реальным записям: типичный поворот 20-40% -> 44-88 deg,
# пики руля в повороте 60-90 deg.
STEER_RANGE_DEG = 220.0

# Ускорение свободного падения для физического yaw-прокси (м/с^2).
_GRAVITY_MPS2 = 9.81

# Пороги авто-калибровки знака yaw-прокси (_detect_lat_sign): учитываются
# только «информативные» отсчёты — заметный угол руля, заметное
# латеральное ускорение и скорость выше зоны шума yaw-прокси
# (деление на max(v, 1.0) на низких скоростях усиливает шум lat).
_SIGN_LAT_MIN_G = 0.8        # мин. |G Force Lat|, G
_SIGN_SPEED_MIN = 40.0       # мин. Speed, км/ч
_SIGN_STEER_MIN = 15.0       # мин. |Steering|, deg
_SIGN_MIN_SAMPLES = 50       # мин. число отсчётов; меньше -> дефолт +1.0

# Каноническое имя -> кортеж реальных альтернатив (docs/REAL_SCHEMA.md).
CANONICAL_TO_REAL: dict[str, tuple[str, ...]] = {
    "Speed": ("Ground Speed",),
    "Throttle": ("Throttle Pos",),
    "Brake": ("Brake Pos",),
    "Steering": ("Steering Pos",),
    "RPM": ("Engine RPM",),
    "Time": ("GPS Time",),
    "Gear": ("Gear",),
    "WheelSpeedFL": ("Wheel Speed-FL",),
    "WheelSpeedFR": ("Wheel Speed-FR",),
    "WheelSpeedRL": ("Wheel Speed-RL",),
    "WheelSpeedRR": ("Wheel Speed-RR",),
    "TireTempFL_I": ("TyresTempLeft-FL",),
    "TireTempFL_O": ("TyresTempRight-FL",),
    "TireTempFR_I": ("TyresTempLeft-FR",),
    "TireTempFR_O": ("TyresTempRight-FR",),
    "TireTempRL_I": ("TyresTempLeft-RL",),
    "TireTempRL_O": ("TyresTempRight-RL",),
    "TireTempRR_I": ("TyresTempLeft-RR",),
    "TireTempRR_O": ("TyresTempRight-RR",),
    "LateralAccel": ("G Force Lat",),
    "LongitudinalAccel": ("G Force Long",),
    "YawRate": ("Yaw Rate", "YawRate"),
}

# Обратный маппинг: реальное имя -> каноническое имя.
_REAL_TO_CANONICAL: dict[str, str] = {
    real: canon for canon, reals in CANONICAL_TO_REAL.items() for real in reals
}

# Целевая единица для каждого канонического имени. Gear исключён намеренно:
# это event-канал, его единица сохраняется как есть (в записи — пустая).
_CANON_UNIT: dict[str, str] = {
    "Speed": "km/h",
    "Throttle": "ratio",
    "Brake": "ratio",
    "Steering": "deg",
    "RPM": "RPM",
    "Time": "s",
    "WheelSpeedFL": "km/h",
    "WheelSpeedFR": "km/h",
    "WheelSpeedRL": "km/h",
    "WheelSpeedRR": "km/h",
    "TireTempFL_I": "C",
    "TireTempFL_O": "C",
    "TireTempFR_I": "C",
    "TireTempFR_O": "C",
    "TireTempRL_I": "C",
    "TireTempRL_O": "C",
    "TireTempRR_I": "C",
    "TireTempRR_O": "C",
    "LateralAccel": "G",
    "LongitudinalAccel": "G",
    "YawRate": "deg/s",
}


def _converted_data(canon: str, unit: str, data: list[float]) -> list[float]:
    """Нормализация значений реального канала к каноническим единицам.

    Применяется ТОЛЬКО когда исходное имя реальное (переименование).
    Конверсия выполняется, если текущая единица НЕ совпадает с целевой
    (в т.ч. пустая единица = дефолт реальной схемы); иначе данные
    копируются как есть.
    """
    if canon in ("Throttle", "Brake") and unit != "ratio":
        return [v / 100.0 for v in data]          # % -> ratio (0..1)
    if canon == "Steering" and unit != "deg":
        return [v * STEER_RANGE_DEG / 100.0 for v in data]  # % -> deg
    if canon.startswith("WheelSpeed") and unit != "km/h":
        return [v * 3.6 for v in data]            # m/s -> km/h
    return list(data)  # Speed/RPM/Time/TireTemp*/G-ускорения/Yaw/Gear — как есть


def _detect_lat_sign(lat: ChannelSeries, steering: ChannelSeries,
                     speed: ChannelSeries) -> float:
    """Авто-калибровка знака lat: +1.0 (не инвертировать) или -1.0.

    Знак «G Force Lat» в LMU для подавляющего большинства машин
    СОВПАДАЕТ со знаком «Steering Pos» (измерено: United Autosports
    #95:EC — 61-66% same, Akkodis ASP — 60-69%, Team WRT #32:WEC —
    96.7% same), но знак зависит от КОНКРЕТНОЙ ЗАПИСИ, а не от машины
    (внутри #32: ITA=3.3% same, LM=60.1%, WEC=96.7%). Поэтому единая
    инверсия неверна: знак определяется по знаковой корреляции
    steering <-> lat внутри самой записи.

    Подсчитывается доля согласованных знаков sign(steering[i]) ==
    sign(lat[i]) среди отсчётов, где отсчёт «информативен»:
    abs(steering[i]) > _SIGN_STEER_MIN, abs(lat[i]) > _SIGN_LAT_MIN_G,
    speed[i] > _SIGN_SPEED_MIN (низкие скорость/углы/ускорения — шум,
    знак там неинформативен). Если согласованных БОЛЬШЕ, чем
    противоположных -> +1.0; если МЕНЬШЕ -> -1.0; при ничьей или при
    total < _SIGN_MIN_SAMPLES -> +1.0 (дефолт: не инвертировать).
    """
    agree = 0
    opposite = 0
    n = min(len(lat.data), len(steering.data), len(speed.data))
    for i in range(n):
        s = steering.data[i]
        g = lat.data[i]
        if abs(s) > _SIGN_STEER_MIN and abs(g) > _SIGN_LAT_MIN_G \
                and speed.data[i] > _SIGN_SPEED_MIN:
            if s * g > 0:
                agree += 1
            else:
                opposite += 1
    total = agree + opposite
    if total < _SIGN_MIN_SAMPLES:
        return 1.0  # недостаточно данных -> дефолт: не инвертировать
    if agree >= opposite:
        return 1.0  # знаки совпадают (в т.ч. ничья) -> не инвертировать
    return -1.0     # знаки противоположны -> инвертировать lat


def _yaw_proxy(lat: ChannelSeries, speed: ChannelSeries,
               steering: ChannelSeries | None = None) -> ChannelSeries:
    """Физический yaw-прокси из LateralAccel (G) и Speed (км/ч).

    Формула кругового движения (угловая скорость = a_lat / v):
        yaw_degps[i] = sign * lat_g[i] * 9.81 / max(speed_mps[i], 1.0) * 180/pi,
    где speed_mps[i] = speed_kmh[i] / 3.6. Знак sign определяет
    _detect_lat_sign по знаковой корреляции steering <-> lat: у
    подавляющего большинства машин LMU знак «G Force Lat» совпадает
    со знаком «Steering Pos» (единая инверсия была бы неверна — она
    откалибрована на аномальной записи Spa WRT #32:ITA). Знак зависит
    от конкретной записи, поэтому авто-детект внутри записи; при
    отсутствии steering (None) или недостаточно данных sign = +1.0
    (дефолт: не инвертировать). Инверсия/не-инверсия даёт
    sign(yaw)==sign(steering) в устойчивом повороте — иначе
    контр-руление и баланс under/over считаются по мусорным знакам.
    Нижняя граница max(v, 1.0) м/с защищает от деления ~на ноль на
    низких скоростях. Ожидает каналы, уже ресемплинутые к мастер-оси
    (resample_to_master); длина прокси = min(len(lat), len(speed)),
    частота берётся от LateralAccel.
    """
    sign = 1.0
    if steering is not None:
        sign = _detect_lat_sign(lat, steering, speed)
    n = min(len(lat.data), len(speed.data))
    data: list[float] = [
        sign * lat.data[i] * _GRAVITY_MPS2 / max(speed.data[i] / 3.6, 1.0)
        * (180.0 / math.pi)
        for i in range(n)
    ]
    return ChannelSeries(
        name="YawRate", unit="deg/s", data=data, frequency_hz=lat.frequency_hz
    )


def _interp_to(data: list[float], master_len: int) -> list[float]:
    """Линейная интерполяция канала к master_len отсчётам по индексу.

    Для каждого i в [0, master_len): x = i * (len - 1) / (master_len - 1);
    j0 = floor(x), j1 = min(j0 + 1, len - 1), frac = x - j0;
    value = data[j0] * (1 - frac) + data[j1] * frac.
    """
    n = len(data)
    if master_len <= 0:
        return []
    if n == 0:
        return [0.0] * master_len
    if master_len == 1 or n == 1:
        return [data[0]] * master_len
    span = master_len - 1
    out: list[float] = []
    for i in range(master_len):
        x = i * (n - 1) / span
        j0 = int(math.floor(x))
        j1 = min(j0 + 1, n - 1)
        frac = x - j0
        out.append(data[j0] * (1.0 - frac) + data[j1] * frac)
    return out


def resample_to_master(td: TelemetryData) -> TelemetryData:
    """Выровнять все непрерывные каналы по длине канала Time (master).

    Правила:
      - master — канал «Time»; если Time отсутствует, td возвращается
        без изменений;
      - канал, длина которого уже равна master_len, не трогается;
      - событийные каналы (frequency_hz == 0.0, напр. Gear) НЕ
        ресемплируются;
      - иначе — линейная интерполяция к master_len (_interp_to),
        frequency_hz := частота master-канала (100 Гц).
    """
    time_ch = td.channel("Time")
    if time_ch is None:
        return td
    master_len = len(time_ch.data)
    master_freq = time_ch.frequency_hz
    out_channels: list[ChannelSeries] = []
    for ch in td.channels:
        # Phase 4a: канал Time и событийные каналы (frequency_hz == 0.0,
        # например 'Lap') копируются как есть — вместе с их timestamps.
        if ch.name == "Time" or ch.frequency_hz == 0.0 or len(ch.data) == master_len:
            out_channels.append(ch)
        else:
            out_channels.append(
                ChannelSeries(
                    name=ch.name,
                    unit=ch.unit,
                    data=_interp_to(ch.data, master_len),
                    frequency_hz=master_freq,
                )
            )
    return TelemetryData(
        channels=out_channels,
        samples=list(td.samples),
        laps=list(td.laps),
        metadata=dict(td.metadata),
        version=td.version,
    )


def canonicalize_telemetry(td: TelemetryData) -> TelemetryData:
    """Вернуть НОВЫЙ TelemetryData с каноническими именами/единицами.

    Порядок шагов:
      (1) переименование + нормализация единиц (Throttle/Brake % -> ratio,
          Steering % -> deg * STEER_RANGE_DEG/100, WheelSpeed м/с -> км/ч);
          неизвестные каналы копируются как есть (passthrough);
      (2) resample_to_master — все непрерывные каналы к оси времени Time;
      (3) yaw-прокси из ресемплинутых LateralAccel + Speed (см. _yaw_proxy),
          если канонического YawRate нет.
    Поля metadata / version / samples / laps сохраняются.

    Идемпотентна: повторный вызов на результате не меняет данные
    (ресемплинг к Time той же длины = no-op; yaw-прокси не строится,
    если YawRate уже есть).
    """
    out_channels: list[ChannelSeries] = []
    for ch in td.channels:
        canon = _REAL_TO_CANONICAL.get(ch.name, ch.name)
        if canon in _CANON_UNIT or canon == "Gear":
            unit = ch.unit if canon == "Gear" else _CANON_UNIT[canon]
            out_channels.append(
                ChannelSeries(
                    name=canon,
                    unit=unit,
                    data=_converted_data(canon, ch.unit, ch.data),
                    frequency_hz=ch.frequency_hz,
                    timestamps=list(ch.timestamps),  # Phase 4a: сохранение меток event-канала
                )
            )
        else:
            # Неизвестный канал — passthrough как есть.
            out_channels.append(
                ChannelSeries(
                    name=ch.name,
                    unit=ch.unit,
                    data=list(ch.data),
                    frequency_hz=ch.frequency_hz,
                    timestamps=list(ch.timestamps),  # Phase 4a: сохранение меток event-канала
                )
            )

    td_out = TelemetryData(
        channels=out_channels,
        samples=list(td.samples),
        laps=list(td.laps),
        metadata=dict(td.metadata),
        version=td.version,
    )

    # (2) Ресемплинг непрерывных каналов к оси времени Time (master).
    td_out = resample_to_master(td_out)

    # (3) Yaw-прокси из ресемплинутых LateralAccel + Speed: приоритет у
    #     реального YawRate / "Yaw Rate" (passthrough); прокси строится
    #     только если канонического YawRate нет И Speed присутствует.
    names = {ch.name for ch in td_out.channels}
    if "YawRate" not in names and "LateralAccel" in names and "Speed" in names:
        lat = td_out.channel("LateralAccel")
        speed = td_out.channel("Speed")
        steering = td_out.channel("Steering")  # может отсутствовать -> None
        td_out.channels.append(_yaw_proxy(lat, speed, steering))

    return td_out