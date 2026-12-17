"""Rolling-буфер live-телеметрии (Phase 5b).

``RollingTelemetryBuffer`` накапливает потоковые ``TelemetrySample``
(live shared memory, Phase 5a) в кольцевом окне фиксированной ёмкости и
конвертирует окно в колоночный ``TelemetryData`` (стиль MoTeC /
canonical-имена channel_mapping.py, Phase 2b): строки samples
транспонируются в колонки ChannelSeries.

Дизайн-решения (Phase 5b):
  - Окно: ``collections.deque(maxlen=max_samples)`` — при переполнении
    отбрасывается САМЫЙ СТАРЫЙ отсчёт; порядок в буфере ХРОНОЛОГИЧЕСКИЙ
    (старые -> новые), первый элемент = самый старый.
  - None-значения полей sample остаются None в списках каналов (НЕ
    заменяются на 0 и не выдумываются) — graceful-деградация как в
    адаптерах Phase 5a. Каналы, где ВСЕ значения None, всё равно
    создаются (фиксированная колоночная схема: потребитель всегда видит
    полный набор каналов и сам решает, как трактовать None).
  - Gear — СОБЫТИЙНЫЙ канал (Phase 4a): frequency_hz = 0.0, data =
    значения gear, timestamps = метки времени из поля time (как
    event-канал 'Lap' в .duckdb-адаптере). Остальные каналы —
    непрерывные: frequency_hz = 0.0 (частота live-потока неизвестна до
    ресемплинга; время = позиция в data), timestamps пустые.
  - to_telemetry_data() НЕ мутирует буфер и возвращает НОВЫЙ
    TelemetryData (чистая функция: только чтение состояния буфера);
    samples в TelemetryData заполняются как есть (копия списка, те же
    объекты samples — буфер владеет ими до следующего append/clear).
  - Только stdlib; никаких внешних зависимостей и побочных эффектов на
    внешний мир.

Маппинг поле TelemetrySample -> канал (имена и единицы КАК в
channel_mapping.py; <w> ∈ {fl, fr, rl, rr}, <W> ∈ {FL, FR, RL, RR}):

    time                  -> Time (s)
    speed                 -> Speed (km/h)
    rpm                   -> RPM (RPM)
    throttle              -> Throttle (ratio)
    brake                 -> Brake (ratio)
    steering              -> Steering (deg)
    yaw_rate              -> YawRate (deg/s)
    lateral_accel         -> LateralAccel (G)
    longitudinal_accel    -> LongitudinalAccel (G)
    wheel_speed_fl/fr/rl/rr -> WheelSpeedFL/FR/RL/RR (km/h)
    tire_<w>_inner        -> TireTemp<W>_I (C)
    tire_<w>_outer        -> TireTemp<W>_O (C)
    tire_<w>_middle       -> TireTemp<W>_M (C, passthrough-имя: зоны
                             inner/middle/outer — конвенция Phase 5a
                             адаптера shared memory; в channel_mapping
                             таких имён нет, они вводятся здесь)
    suspension_travel_<w> -> SuspPos<W> (mm, passthrough-имя)
    brake_temp_<w>        -> BrakeTemp<W> (C, passthrough-имя)
    gear                  -> Gear (событийный канал, см. выше)
"""

from __future__ import annotations

from collections import deque

from lmultra.models import (
    ChannelSeries,
    TelemetryData,
    TelemetrySample,
)

# Канонические имена/единицы непрерывных каналов live-буфера
# (синхронизировано с channel_mapping._CANON_UNIT, Phase 2b).
# Формат: (имя канала, единица, поле TelemetrySample).
# Gear вынесен отдельно — событийный канал.
_CONTINUOUS_CHANNELS: tuple[tuple[str, str, str], ...] = (
    ("Time", "s", "time"),
    ("Speed", "km/h", "speed"),
    ("RPM", "RPM", "rpm"),
    ("Throttle", "ratio", "throttle"),
    ("Brake", "ratio", "brake"),
    ("Steering", "deg", "steering"),
    ("YawRate", "deg/s", "yaw_rate"),
    ("LateralAccel", "G", "lateral_accel"),
    ("LongitudinalAccel", "G", "longitudinal_accel"),
    ("WheelSpeedFL", "km/h", "wheel_speed_fl"),
    ("WheelSpeedFR", "km/h", "wheel_speed_fr"),
    ("WheelSpeedRL", "km/h", "wheel_speed_rl"),
    ("WheelSpeedRR", "km/h", "wheel_speed_rr"),
)

# Колёса для per-wheel каналов (tire/suspension/brake); порядок FL, FR,
# RL, RR — конвенция rF2/LMU (адаптер Phase 5a). Имена каналов:
# TireTemp<W>_I/_M/_O (C), SuspPos<W> (mm), BrakeTemp<W> (C), где <W> —
# верхний регистр колеса; зоны шин inner/middle/outer -> I/M/O
# (passthrough-имена, конвенция Phase 5a адаптера shared memory).
_CORNERS: tuple[str, ...] = ("fl", "fr", "rl", "rr")

# Зоны температур шин: inner/middle/outer -> суффикс канала I/M/O.
_TIRE_ZONES: tuple[tuple[str, str], ...] = (
    ("inner", "I"),
    ("middle", "M"),
    ("outer", "O"),
)


class RollingTelemetryBuffer:
    """Кольцевой буфер live-отсчётов телеметрии фиксированной ёмкости.

    ``max_samples`` — максимум отсчётов в окне (по умолчанию 1500 ≈
    30 с при 50 Гц). При переполнении самый старый отсчёт отбрасывается
    (deque maxlen); порядок накопления — хронологический.

    Публичный API:
      - ``append(sample)`` — добавить отсчёт в хвост окна;
      - ``clear()`` — опустошить буфер;
      - ``len(buffer)`` — число отсчётов в окне (текущая заполненность);
      - ``to_telemetry_data()`` — транспонировать окно в TelemetryData
        с каноническими ChannelSeries (имена/единицы как в
        channel_mapping); буфер не мутируется.
    """

    def __init__(self, max_samples: int = 1500) -> None:
        if max_samples <= 0:
            raise ValueError(
                f"max_samples должен быть > 0, получено {max_samples}"
            )
        self._max_samples = max_samples
        self._samples: deque[TelemetrySample] = deque(maxlen=max_samples)

    @property
    def max_samples(self) -> int:
        """Ёмкость окна (константа после создания)."""
        return self._max_samples

    def append(self, sample: TelemetrySample) -> None:
        """Добавить отсчёт в хвост окна (старейший отбрасывается при
        переполнении). None-поля sample не нормализуются — остаются как
        есть (graceful-деградация Phase 5a)."""
        self._samples.append(sample)

    def clear(self) -> None:
        """Опустошить буфер (окно сбрасывается, ёмкость сохраняется)."""
        self._samples.clear()

    def __len__(self) -> int:
        """Число отсчётов в окне (0..max_samples)."""
        return len(self._samples)

    def to_telemetry_data(self) -> TelemetryData:
        """Транспонировать окно буфера в колоночный TelemetryData.

        ЧИСТАЯ: буфер не мутируется, возвращается НОВЫЙ TelemetryData.
        Порядок каналов фиксирован (синхронно-детерминирован):
        непрерывные (_CONTINUOUS_CHANNELS) -> per-wheel (tire I/M/O,
        suspension, brake по колёсам FL/FR/RL/RR) -> Gear (событийный).

        Правила заполнения:
          - длина каждого канала == len(buffer) (окно целиком, включая
            отсчёты с None-полями: None остаётся None в data, не 0);
          - непрерывные каналы: frequency_hz = 0.0 (частота live-потока
            не известна; время = позиция в data), timestamps пустые;
          - Gear (событийный): frequency_hz = 0.0, data = gear,
            timestamps = time из тех же отсчётов (Phase 4a-конвенция);
          - samples: копия списка (те же объекты), порядок хронологический.
        """
        samples = list(self._samples)
        if not samples:
            # Пустой буфер -> пустой TelemetryData (каналов нет).
            return TelemetryData()
        channels: list[ChannelSeries] = []

        # (1) Непрерывные каналы: Time/Speed/.../WheelSpeedRR.
        for name, unit, field in _CONTINUOUS_CHANNELS:
            channels.append(
                ChannelSeries(
                    name=name,
                    unit=unit,
                    data=[getattr(s, field) for s in samples],
                    frequency_hz=0.0,
                )
            )

        # (2) Per-wheel каналы: tire I/M/O, suspension, brake.
        for corner in _CORNERS:
            w = corner.upper()
            # Температуры шин: три зоны на колесо.
            for zone, zone_letter in _TIRE_ZONES:
                field = f"tire_{corner}_{zone}"
                channels.append(
                    ChannelSeries(
                        name=f"TireTemp{w}_{zone_letter}",
                        unit="C",
                        data=[getattr(s, field) for s in samples],
                        frequency_hz=0.0,
                    )
                )
            # Ход подвески и температура тормозов.
            channels.append(
                ChannelSeries(
                    name=f"SuspPos{w}",
                    unit="mm",
                    data=[getattr(s, f"suspension_travel_{corner}")
                          for s in samples],
                    frequency_hz=0.0,
                )
            )
            channels.append(
                ChannelSeries(
                    name=f"BrakeTemp{w}",
                    unit="C",
                    data=[getattr(s, f"brake_temp_{corner}")
                          for s in samples],
                    frequency_hz=0.0,
                )
            )

        # (3) Gear — событийный канал (Phase 4a): frequency_hz=0.0,
        #     timestamps = метки времени из поля time.
        channels.append(
            ChannelSeries(
                name="Gear",
                unit="",
                data=[s.gear for s in samples],
                frequency_hz=0.0,
                timestamps=[s.time for s in samples],
            )
        )

        return TelemetryData(
            channels=channels,
            samples=samples,
            laps=[],
            metadata={},
            version="",
        )


__all__ = ["RollingTelemetryBuffer"]
