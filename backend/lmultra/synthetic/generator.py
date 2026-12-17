"""Детерминированный генератор синтетических данных LMUltra.

Три продукта:
- generate_lap_telemetry  — синтетический круг с реалистичной ФОРМОЙ
  сигналов (brake-всплески перед поворотами, throttle на выходе,
  чередующийся steering, speed между поворотами, yaw_rate коррелирует
  со steering) в канальной форме ChannelSeries;
- generate_corner_telemetry — «поворотная» телеметрия с фазовой структурой
  каждого поворота (straight -> braking -> turn_in -> apex -> exit) для
  анализатора (telemetry_analyzer.py); упрощённая, но реалистичная модель,
  с смещениями understeer/oversteer и инъекциями lockup/wheelspin;
- generate_synthetic_svm  — реалистичный по структуре .svm сетап;
- generate_synthetic_duckdb — реальный .duckdb-файл по схеме LMU
  (metadata / continuous / event / wheel таблицы) для тестов ридеров.

Гарантия детерминизма: random.seed(42) по умолчанию; имена ключей сетапа
— ФИКСТУРЫ для тестов, а не строгая схема LMU (номенклатура будет
уточнена по реальному файлу).
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from lmultra.channel_mapping import STEER_RANGE_DEG
from lmultra.models import (
    ChannelSeries,
    SetupFile,
    SetupSection,
    TelemetryData,
    TelemetrySample,
)

DEFAULT_SEED = 42
DEFAULT_N_SAMPLES = 1000
DEFAULT_FREQUENCY_HZ = 50.0

# Форма синтетического круга: номера поворотов с координатами на треке
# (доля круга) и типом (медленный/средний/быстрый).
_CORNER_PLAN = [
    (0.08, "slow"),
    (0.22, "medium"),
    (0.38, "fast"),
    (0.55, "slow"),
    (0.70, "medium"),
    (0.88, "fast"),
]


def _corner_profile(progress: float) -> tuple[int, str]:
    """Вернуть (номер поворота, тип) для точки круга progress в [0, 1)."""
    idx = min(range(len(_CORNER_PLAN)), key=lambda i: abs(_CORNER_PLAN[i][0] - progress))
    number, kind = _CORNER_PLAN[idx]
    return number, kind


# ---------------------------------------------------------------------------
# Шаг 2: упрощённая модель «поворотной» телеметрии для анализатора стиля
# вождения (telemetry_analyzer.py). Это намеренно упрощённая физическая
# модель (НЕ симуляция шин/аэродинамики): форма сигналов каждого поворота
# задаётся интерполяцией между целевыми значениями пяти фаз + детерминированный
# шум. Два прогона с одним seed дают идентичные данные.
# ---------------------------------------------------------------------------

# Упрощённая модель yaw: YAW_GAIN (deg/s) на deg угла руля.
# Должна совпадать с YAW_GAIN в telemetry_analyzer.py (0.3 — калибровка
# по реальному файлу Spa 1.5).
YAW_GAIN = 0.3

# Форма поворота по типу: (straight_speed км/ч, apex_speed км/ч,
# steering_peak град, brake_peak 0..1). Типы чередуются по кругу.
# steering_peak — реалистичный угол руля гиперкара (60-140 deg): при
# YAW_GAIN=0.3 даёт yaw 18-42 deg/s и латеральное ~1.7-2.1 G, что
# надёжно сдвигает классификацию баланса относительно порога THRESH
# анализатора (8 deg/s) при смещениях understeer/oversteer_bias.
_CORNER_SHAPE = {
    "slow": (200.0, 85.0, 140.0, 0.90),
    "medium": (220.0, 140.0, 100.0, 0.80),
    "fast": (240.0, 210.0, 60.0, 0.70),
}
_CORNER_TYPES = ("slow", "medium", "fast")

# Фазы поворота: (имя, начало, конец) в долях samples_per_corner.
# straight -> braking -> turn_in -> apex -> exit.
_CORNER_PHASES = (
    ("straight", 0.00, 0.25),
    ("braking", 0.25, 0.45),
    ("turn_in", 0.45, 0.65),
    ("apex", 0.65, 0.80),
    ("exit", 0.80, 1.00),
)


def _corner_phase(progress: float) -> tuple[str, float]:
    """Вернуть (имя фазы, локальный прогресс 0..1) для прогресса 0..1."""
    for name, lo, hi in _CORNER_PHASES:
        if lo <= progress < hi:
            return name, (progress - lo) / (hi - lo)
    return "exit", 1.0


def _smoothstep(t: float) -> float:
    """Плавная S-образная интерполяция 0..1 (упрощение формы фаз)."""
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def generate_lap_telemetry(
    n_samples: int = DEFAULT_N_SAMPLES,
    seed: int = DEFAULT_SEED,
    frequency_hz: float = DEFAULT_FREQUENCY_HZ,
) -> TelemetryData:
    """Сгенерировать детерминированный синтетический круг в канальной форме.

    Каналы: Speed (км/ч), Throttle (0..1), Brake (0..1), Steering (град),
    YawRate (град/с), RPM, Gear — все одинаковой длины n_samples, с
    согласованной физически правдоподобной формой:
      - brake всплеском на торможении перед поворотами;
      - throttle открытым на выходе из поворотов;
      - steering чередующимися поворотами (знак по типу трассы);
      - speed растущей/падающей между поворотами;
      - yaw_rate коррелирующим со steering.
    """
    rng = random.Random(seed)
    dt = 1.0 / frequency_hz if frequency_hz > 0 else 0.02

    speed: list[float] = []
    throttle: list[float] = []
    brake: list[float] = []
    steering: list[float] = []
    yaw_rate: list[float] = []
    rpm: list[float] = []
    gear: list[float] = []

    for i in range(n_samples):
        progress = i / n_samples  # 0..1 — доля круга
        _, kind = _corner_profile(progress)

        # Тип поворота задает целевую скорость и остроту руления.
        if kind == "slow":
            target_speed = 90.0 + rng.uniform(-5.0, 5.0)
            corner_radius = 0.35
        elif kind == "medium":
            target_speed = 160.0 + rng.uniform(-8.0, 8.0)
            corner_radius = 0.55
        else:  # fast
            target_speed = 260.0 + rng.uniform(-10.0, 10.0)
            corner_radius = 0.8

        # Скорость: плавная интерполяция между целевыми скоростями поворотов
        # + шум; на прямоых (между поворотами) скорость выше целевой.
        wave = math.sin(2.0 * math.pi * (progress * len(_CORNER_PLAN)))
        speed_val = target_speed + 40.0 * (1.0 - abs(wave)) + rng.uniform(-4.0, 4.0)
        speed_val = max(40.0, min(320.0, speed_val))

        # Throttle: открыт на выходе из поворота, закрыт на входе.
        throttle_val = 0.5 + 0.45 * wave + rng.uniform(-0.05, 0.05)
        throttle_val = max(0.0, min(1.0, throttle_val))

        # Brake: всплеск при замедлении (перед поворотом, wave < 0 фаза).
        brake_wave = max(0.0, -wave) + rng.uniform(0.0, 0.1)
        brake_val = max(0.0, min(1.0, brake_wave))

        # Steering: чередующиеся повороты; знак меняется на каждом повороте.
        sign = 1.0 if (i // max(1, n_samples // len(_CORNER_PLAN))) % 2 == 0 else -1.0
        steering_val = sign * corner_radius * 180.0 * (0.6 + 0.4 * abs(wave))
        steering_val += rng.uniform(-3.0, 3.0)

        # YawRate коррелирует со steering (с запаздом и затуханием).
        yaw_val = steering_val * 0.05 + rng.uniform(-1.5, 1.5)

        # RPM и Gear согласованы со скоростью.
        rpm_val = 3000.0 + speed_val * 28.0 + rng.uniform(-150.0, 150.0)
        gear_val = float(int(max(1.0, min(8.0, speed_val / 45.0 + 1.0))))

        speed.append(round(speed_val, 3))
        throttle.append(round(throttle_val, 4))
        brake.append(round(brake_val, 4))
        steering.append(round(steering_val, 3))
        yaw_rate.append(round(yaw_val, 3))
        rpm.append(round(rpm_val, 1))
        gear.append(gear_val)

    def series(name: str, unit: str, values: list[float]) -> ChannelSeries:
        return ChannelSeries(
            name=name, unit=unit, data=values, frequency_hz=frequency_hz
        )

    channels = [
        series("Speed", "km/h", speed),
        series("Throttle", "ratio", throttle),
        series("Brake", "ratio", brake),
        series("Steering", "deg", steering),
        series("YawRate", "deg/s", yaw_rate),
        series("RPM", "rpm", rpm),
        series("Gear", "gear", gear),
    ]

    # Строчная форма (TelemetrySample) — для паритета с live-адаптером.
    samples = [
        TelemetrySample(
            time=round(i * dt, 6),
            speed=speed[i],
            throttle=throttle[i],
            brake=brake[i],
            steering=steering[i],
            yaw_rate=yaw_rate[i],
            rpm=rpm[i],
            gear=int(gear[i]),
        )
        for i in range(n_samples)
    ]

    return TelemetryData(channels=channels, samples=samples, laps=[])


def generate_corner_telemetry(
    n_corners: int = 3,
    samples_per_corner: int = 200,
    seed: int = DEFAULT_SEED,
    understeer_bias: float = 0.0,
    oversteer_bias: float = 0.0,
    inject_lockup: bool = False,
    inject_wheelspin: bool = False,
) -> TelemetryData:
    """Детерминированная «поворотная» телеметрия для анализатора стиля.

    Колоночная форма (ChannelSeries): все каналы согласованы по длине
    n_corners * samples_per_corner. Каждый поворот разбит на пять фаз
    (упрощённая, но реалистичная ФОРМА сигналов — не физическая симуляция):

      straight  — speed высокая (~200-240 км/ч), throttle ~1, brake ~0,
                  steering ~0;
      braking   — brake нарастает до пика (0.7-0.9), speed падает,
                  throttle ~0, steering ~0; при inject_lockup скорости
                  колёс в середине торможения проседают ниже скорости
                  машины (slip ~30%);
      turn_in   — steering растёт от 0 к пику, brake плавно отпускается
                  (trail-brake);
      apex      — steering = пик, speed минимальна на повороте,
                  LateralAccel пик;
      exit      — steering спадает к 0, throttle открывается, speed
                  растёт; при inject_wheelspin задние колёса (> Speed на
                  12-18%) в фазе открытия газа.

    Модель yaw_rate (намеренно упрощена, константа YAW_GAIN выше):
      yaw = YAW_GAIN * steering + oversteer_bias - understeer_bias
    в фазах поворота (turn_in/apex/exit); на прямых и при торможении
    yaw ~ 0. Смещения understeer/oversteer_bias — константные сдвиги
    в град/с, применяются только в фазах поворота.

    Температуры шин генерируются с устойчивым разбросом
    Inner < Middle < Outer (метрика camber-spread ненулевая по построению).
    SuspensionTravel — умеренный шум + перенос нагрузки в поворотах;
    во втором повороте смоделировано «проседание» (bottoming).

    Детерминизм: random.Random(seed); два вызова с одним seed дают
    идентичные данные.
    """
    rng = random.Random(seed)
    frequency_hz = DEFAULT_FREQUENCY_HZ
    dt = 1.0 / frequency_hz
    n_total = n_corners * samples_per_corner

    time_c: list[float] = []
    speed_c: list[float] = []
    throttle_c: list[float] = []
    brake_c: list[float] = []
    steering_c: list[float] = []
    yaw_c: list[float] = []
    rpm_c: list[float] = []
    gear_c: list[float] = []
    ws_fl: list[float] = []
    ws_fr: list[float] = []
    ws_rl: list[float] = []
    ws_rr: list[float] = []
    tire_c: dict[str, list[float]] = {
        f"{w}_{z}": [] for w in ("FL", "FR", "RL", "RR") for z in ("I", "M", "O")
    }
    lat_c: list[float] = []
    lon_c: list[float] = []
    susp_c: dict[str, list[float]] = {w: [] for w in ("FL", "FR", "RL", "RR")}

    for c in range(n_corners):
        kind = _CORNER_TYPES[c % len(_CORNER_TYPES)]
        straight_speed, apex_speed, steer_peak, brake_peak = _CORNER_SHAPE[kind]
        # Знак поворота чередуется: чётные — вправо (+), нечётные — влево (-).
        sign = 1.0 if c % 2 == 0 else -1.0

        for j in range(samples_per_corner):
            progress = j / samples_per_corner  # 0..1 внутри поворота
            phase, p = _corner_phase(progress)

            # --- Speed: плавная интерполяция между целевыми скоростями фаз ---
            if phase == "straight":
                spd = straight_speed + rng.uniform(-5.0, 5.0)
            elif phase == "braking":
                spd = _lerp(straight_speed, apex_speed * 1.15, _smoothstep(p))
                spd += rng.uniform(-3.0, 3.0)
            elif phase == "turn_in":
                spd = _lerp(apex_speed * 1.15, apex_speed, _smoothstep(p))
                spd += rng.uniform(-3.0, 3.0)
            elif phase == "apex":
                spd = apex_speed + rng.uniform(-3.0, 3.0)
            else:  # exit
                spd = _lerp(apex_speed, straight_speed, _smoothstep(p))
                spd += rng.uniform(-4.0, 4.0)
            spd = max(30.0, spd)

            # --- Throttle: закрыт на входе, открывается на выходе ---
            if phase == "straight":
                thr = 0.9 + rng.uniform(-0.05, 0.10)
            elif phase == "braking":
                thr = rng.uniform(0.0, 0.05)
            elif phase == "turn_in":
                thr = _lerp(0.05, 0.35, _smoothstep(p)) + rng.uniform(-0.03, 0.03)
            elif phase == "apex":
                thr = _lerp(0.35, 0.60, _smoothstep(p)) + rng.uniform(-0.03, 0.03)
            else:  # exit — throttle application
                thr = _lerp(0.60, 1.0, _smoothstep(p)) + rng.uniform(-0.03, 0.03)
            thr = max(0.0, min(1.0, thr))

            # --- Brake: нарастание -> trail-brake (отпускание) -> стабилизация ---
            if phase == "straight":
                brk = rng.uniform(0.0, 0.03)
            elif phase == "braking":
                brk = _lerp(0.10, brake_peak, _smoothstep(p))
            elif phase == "turn_in":
                brk = _lerp(brake_peak, 0.25, _smoothstep(p))  # trail-brake
            elif phase == "apex":
                brk = 0.18 + rng.uniform(-0.03, 0.03)
            else:  # exit
                brk = _lerp(0.20, 0.02, _smoothstep(p))
            brk = max(0.0, min(1.0, brk))

            # --- Steering: рост к пику на turn_in, удержание, спад на exit ---
            if phase == "straight":
                stw = rng.uniform(-1.5, 1.5)
            elif phase == "braking":
                stw = rng.uniform(-2.0, 2.0)
            elif phase == "turn_in":
                stw = sign * _lerp(0.0, steer_peak, _smoothstep(p))
                stw += rng.uniform(-0.5, 0.5)
            elif phase == "apex":
                stw = sign * (steer_peak + rng.uniform(-1.0, 1.0))
            else:  # exit
                stw = sign * _lerp(steer_peak, 0.0, _smoothstep(p))
                stw += rng.uniform(-0.5, 0.5)

            # --- YawRate: упрощённая модель (см. docstring и YAW_GAIN) ---
            if phase in ("straight", "braking"):
                yaw = rng.uniform(-0.5, 0.5)  # на прямых yaw ~ 0
            else:
                yaw = (
                    YAW_GAIN * stw
                    + oversteer_bias
                    - understeer_bias
                    + rng.uniform(-0.5, 0.5)
                )

            # --- Скорости колёс (с опциональной инъекцией дефектов) ---
            if inject_lockup and phase == "braking" and p >= 0.3:
                # Блокировка: колёса замедлены относительно машины (slip ~32%).
                front_factor, rear_factor = 0.68, 0.68
            elif inject_wheelspin and phase == "exit":
                # Пробуксовка: задние колёса быстрее машины ~на 15%.
                front_factor, rear_factor = 1.0, 1.15
            else:
                front_factor, rear_factor = 1.0, 1.0
            ws_fl.append(round(spd * front_factor * (1.0 + rng.uniform(-0.02, 0.02)), 3))
            ws_fr.append(round(spd * front_factor * (1.0 + rng.uniform(-0.02, 0.02)), 3))
            ws_rl.append(round(spd * rear_factor * (1.0 + rng.uniform(-0.02, 0.02)), 3))
            ws_rr.append(round(spd * rear_factor * (1.0 + rng.uniform(-0.02, 0.02)), 3))

            # --- Температуры шин: устойчивый разброс Inner < Middle < Outer ---
            tire_base = 80.0 + 5.0 * c  # нагрев растёт по круга
            tire_c["FL_I"].append(round(tire_base + rng.uniform(0.0, 2.0), 2))
            tire_c["FL_M"].append(round(tire_base + rng.uniform(4.0, 6.0), 2))
            tire_c["FL_O"].append(round(tire_base + rng.uniform(8.0, 10.0), 2))
            tire_c["FR_I"].append(round(tire_base + rng.uniform(0.0, 2.0), 2))
            tire_c["FR_M"].append(round(tire_base + rng.uniform(4.0, 6.0), 2))
            tire_c["FR_O"].append(round(tire_base + rng.uniform(8.0, 10.0), 2))
            tire_c["RL_I"].append(round(tire_base + rng.uniform(0.0, 2.0), 2))
            tire_c["RL_M"].append(round(tire_base + rng.uniform(4.0, 6.0), 2))
            tire_c["RL_O"].append(round(tire_base + rng.uniform(8.0, 10.0), 2))
            tire_c["RR_I"].append(round(tire_base + rng.uniform(0.0, 2.0), 2))
            tire_c["RR_M"].append(round(tire_base + rng.uniform(4.0, 6.0), 2))
            tire_c["RR_O"].append(round(tire_base + rng.uniform(8.0, 10.0), 2))

            # --- Ускорения (упрощённо): латеральное из yaw*speed,
            #     ЗНАКОВОЕ (знак lat совпадает со знаком steering/yaw —
            #     авто-детект знака в canonicalize_telemetry ожидает
            #     согласованность; продольное считается ниже из
            #     производной Speed) ---
            lat_c.append(round((spd / 3.6 * math.radians(yaw)) / 9.81, 4))

            # --- RPM / Gear согласованы со скоростью ---
            gear_c.append(float(int(max(1.0, min(8.0, spd / 45.0 + 1.0)))))
            rpm_c.append(round(2500.0 + spd * 25.0 + rng.uniform(-100.0, 100.0), 1))

            # --- SuspensionTravel: базовый ход + перенос нагрузки в поворотах;
            #     во втором повороте — «проседание» (bottoming) ---
            travel = 50.0 + rng.uniform(-3.0, 3.0)
            if c == 1 and phase == "apex" and p >= 0.5:
                travel += 12.0  # bottoming: пробой хода подвески
            if phase in ("turn_in", "apex", "exit"):
                transfer = 6.0  # мм переноса нагрузки наружу поворота
                if sign > 0:  # правый поворот: нагрузка смещается влево
                    susp_c["FL"].append(round(travel + transfer, 2))
                    susp_c["FR"].append(round(travel - transfer * 0.5, 2))
                    susp_c["RL"].append(round(travel + transfer, 2))
                    susp_c["RR"].append(round(travel - transfer * 0.5, 2))
                else:  # левый поворот: нагрузка смещается вправо
                    susp_c["FL"].append(round(travel - transfer * 0.5, 2))
                    susp_c["FR"].append(round(travel + transfer, 2))
                    susp_c["RL"].append(round(travel - transfer * 0.5, 2))
                    susp_c["RR"].append(round(travel + transfer, 2))
            else:
                for w in ("FL", "FR", "RL", "RR"):
                    susp_c[w].append(round(travel, 2))

            time_c.append(round(len(time_c) * dt, 6))
            speed_c.append(round(spd, 3))
            throttle_c.append(round(thr, 4))
            brake_c.append(round(brk, 4))
            steering_c.append(round(stw, 3))
            yaw_c.append(round(yaw, 3))

    # --- LongitudinalAccel (g): из конечной разности скорости (упрощённо) ---
    for i in range(n_total):
        if 0 < i < n_total - 1:
            dv = (speed_c[i + 1] - speed_c[i - 1]) / (2.0 * dt)
        elif i == 0:
            dv = (speed_c[1] - speed_c[0]) / dt
        else:
            dv = (speed_c[-1] - speed_c[-2]) / dt
        lon_c.append(round(dv / 3.6 / 9.81, 4))  # км/ч -> м/с -> g

    channels = [
        ChannelSeries("Time", "s", time_c, frequency_hz),
        ChannelSeries("Speed", "km/h", speed_c, frequency_hz),
        ChannelSeries("Throttle", "ratio", throttle_c, frequency_hz),
        ChannelSeries("Brake", "ratio", brake_c, frequency_hz),
        ChannelSeries("Steering", "deg", steering_c, frequency_hz),
        ChannelSeries("YawRate", "deg/s", yaw_c, frequency_hz),
        ChannelSeries("RPM", "rpm", rpm_c, frequency_hz),
        ChannelSeries("Gear", "gear", gear_c, frequency_hz),
        ChannelSeries("WheelSpeedFL", "km/h", ws_fl, frequency_hz),
        ChannelSeries("WheelSpeedFR", "km/h", ws_fr, frequency_hz),
        ChannelSeries("WheelSpeedRL", "km/h", ws_rl, frequency_hz),
        ChannelSeries("WheelSpeedRR", "km/h", ws_rr, frequency_hz),
        ChannelSeries("LateralAccel", "g", lat_c, frequency_hz),
        ChannelSeries("LongitudinalAccel", "g", lon_c, frequency_hz),
    ]
    for w in ("FL", "FR", "RL", "RR"):
        for z in ("I", "M", "O"):
            channels.append(
                ChannelSeries(f"TireTemp{w}_{z}", "deg C", tire_c[f"{w}_{z}"], frequency_hz)
            )
    for w in ("FL", "FR", "RL", "RR"):
        channels.append(
            ChannelSeries(f"SuspensionTravel{w}", "mm", susp_c[w], frequency_hz)
        )

    return TelemetryData(channels=channels, samples=[], laps=[])


# ---------------------------------------------------------------------------
# Phase 2: телеметрия на РЕАЛЬНЫХ именах/единицах каналов LMU
# (docs/REAL_SCHEMA.md) — для проверки профайлера на схеме реальной записи
# ---------------------------------------------------------------------------

# Форма поворота для модели с реальными именами: (straight_speed км/ч,
# apex_speed км/ч, steering_peak %, brake_peak %). Steering Pos %
# нормализуется canonicalize_telemetry: deg = pct * STEER_RANGE_DEG/100;
# пики подобраны так, чтобы канонический угол руля в любом типе поворота
# надёжно превышал порог анализатора (30 deg).
_REAL_CORNER_SHAPE = {
    "slow": (200.0, 85.0, 80.0, 90.0),
    "medium": (220.0, 140.0, 55.0, 80.0),
    "fast": (240.0, 210.0, 45.0, 70.0),
}


def generate_real_named_telemetry(
    n_corners: int = 3,
    samples_per_corner: int = 200,
    seed: int = DEFAULT_SEED,
    inject_lockup: bool = False,
    inject_wheelspin: bool = False,
) -> TelemetryData:
    """Детерминированная телеметрия на РЕАЛЬНЫХ именах/единицах каналов LMU.

    Фазовая модель та же, что у generate_corner_telemetry (straight ->
    braking -> turn_in -> apex -> exit), но имена и единицы каналов —
    реальные (docs/REAL_SCHEMA.md):

      Ground Speed (км/ч, 100 Гц), Throttle Pos / Brake Pos (%, 50 Гц),
      Steering Pos (%, 100 Гц), Engine RPM (RPM), GPS Time (с),
      Wheel Speed-FL/-FR/-RL/-RR (м/с), TyresTempLeft-* (внутренняя зона,
      C), TyresTempRight-* (внешняя зона, C), G Force Lat / G Force Long
      (G, 10 Гц, латеральное знаковое), Gear (событие, единица пустая).

    YawRate НАМЕРЕННО не генерируется: в реальной записи LMU канала
    "Yaw Rate" нет — его заменит yaw-прокси canonicalize_telemetry из
    G Force Lat + Ground Speed (yaw_degps = lat_g * 9.81 / v_mps * 180/pi).
    G Force Lat — боковая перегрузка, знаковая (знак = направление
    поворота), |G| <= 2; на прямых и при торможении ~0 с малым шумом.

    inject_lockup: скорости колёс проседают в середине торможения
    (slip ~32%); inject_wheelspin: задние колёса быстрее машины (~15%)
    в фазе открытия газа. Детерминизм: random.Random(seed); два вызова
    с одним seed дают идентичные данные.
    """
    rng = random.Random(seed)
    n_total = n_corners * samples_per_corner
    dt = 1.0 / 100.0  # GPS Time / основная частота 100 Гц

    ground_speed: list[float] = []
    throttle_pos: list[float] = []
    brake_pos: list[float] = []
    steering_pos: list[float] = []
    engine_rpm: list[float] = []
    gps_time: list[float] = []
    gear: list[float] = []
    g_lat: list[float] = []
    ws = {w: [] for w in ("FL", "FR", "RL", "RR")}
    tyres_left = {w: [] for w in ("FL", "FR", "RL", "RR")}
    tyres_right = {w: [] for w in ("FL", "FR", "RL", "RR")}

    for c in range(n_corners):
        kind = _CORNER_TYPES[c % len(_CORNER_TYPES)]
        straight_speed, apex_speed, steer_pct, brake_peak_pct = _REAL_CORNER_SHAPE[kind]
        # Знак поворота чередуется: чётные — вправо (+), нечётные — влево (-).
        sign = 1.0 if c % 2 == 0 else -1.0

        for j in range(samples_per_corner):
            progress = j / samples_per_corner  # 0..1 внутри поворота
            phase, p = _corner_phase(progress)

            # --- Ground Speed (км/ч): интерполяция между целевыми скоростями ---
            if phase == "straight":
                spd = straight_speed + rng.uniform(-5.0, 5.0)
            elif phase == "braking":
                spd = _lerp(straight_speed, apex_speed * 1.15, _smoothstep(p))
                spd += rng.uniform(-3.0, 3.0)
            elif phase == "turn_in":
                spd = _lerp(apex_speed * 1.15, apex_speed, _smoothstep(p))
                spd += rng.uniform(-3.0, 3.0)
            elif phase == "apex":
                spd = apex_speed + rng.uniform(-3.0, 3.0)
            else:  # exit
                spd = _lerp(apex_speed, straight_speed, _smoothstep(p))
                spd += rng.uniform(-4.0, 4.0)
            spd = max(30.0, spd)

            # --- Throttle Pos / Brake Pos (%): фазовая форма, 0..100 ---
            if phase == "straight":
                thr = 90.0 + rng.uniform(-5.0, 10.0)
                brk = rng.uniform(0.0, 3.0)
            elif phase == "braking":
                thr = rng.uniform(0.0, 5.0)
                brk = _lerp(10.0, brake_peak_pct, _smoothstep(p))
            elif phase == "turn_in":
                thr = _lerp(5.0, 35.0, _smoothstep(p)) + rng.uniform(-3.0, 3.0)
                brk = _lerp(brake_peak_pct, 25.0, _smoothstep(p))  # trail-brake
            elif phase == "apex":
                thr = _lerp(35.0, 60.0, _smoothstep(p)) + rng.uniform(-3.0, 3.0)
                brk = 30.0 + rng.uniform(-3.0, 3.0)
            else:  # exit — открытие дросселя
                thr = _lerp(60.0, 100.0, _smoothstep(p)) + rng.uniform(-3.0, 3.0)
                brk = _lerp(20.0, 2.0, _smoothstep(p))
            thr = max(0.0, min(100.0, thr))
            brk = max(0.0, min(100.0, brk))

            # --- Steering Pos (%): рост к пику на turn_in, спад на exit ---
            if phase in ("straight", "braking"):
                stw = rng.uniform(-2.0, 2.0)
            elif phase == "turn_in":
                stw = sign * _lerp(0.0, steer_pct, _smoothstep(p))
                stw += rng.uniform(-3.0, 3.0)
            elif phase == "apex":
                stw = sign * (steer_pct + rng.uniform(-5.0, 5.0))
            else:  # exit
                stw = sign * _lerp(steer_pct, 0.0, _smoothstep(p))
                stw += rng.uniform(-3.0, 3.0)

            ground_speed.append(round(spd, 2))
            throttle_pos.append(round(thr, 2))
            brake_pos.append(round(brk, 2))
            steering_pos.append(round(stw, 2))

            # --- Wheel Speed-* (м/с), с опциональной инъекцией дефектов ---
            if inject_lockup and phase == "braking" and p >= 0.3:
                # Блокировка: колёса замедлены относительно машины (slip ~32%).
                front_factor, rear_factor = 0.68, 0.68
            elif inject_wheelspin and phase == "exit":
                # Пробуксовка: задние колёса быстрее машины ~на 15%.
                front_factor, rear_factor = 1.0, 1.15
            else:
                front_factor, rear_factor = 1.0, 1.0
            for w, factor in (("FL", front_factor), ("FR", front_factor),
                              ("RL", rear_factor), ("RR", rear_factor)):
                ws[w].append(
                    round(spd / 3.6 * factor * (1.0 + rng.uniform(-0.02, 0.02)), 3)
                )

            # --- Температуры шин: Left = внутренняя, Right = внешняя зона (C);
            #     устойчивый разброс Outer > Inner (метрика camber-spread ---
            #     ненулевая по построению). ---
            tire_base = 80.0 + 5.0 * c  # нагрев растёт по блокам поворотов
            for w in ("FL", "FR", "RL", "RR"):
                tyres_left[w].append(round(tire_base + rng.uniform(0.0, 2.0), 2))
                tyres_right[w].append(round(tire_base + rng.uniform(8.0, 10.0), 2))

            # --- G Force Lat (G): знаковая боковая перегрузка, |G| <= 2 ---
            stw_deg = abs(stw) * STEER_RANGE_DEG / 100.0
            g_lat.append(
                round(sign * min(2.0, 0.12 * stw_deg) + rng.uniform(-0.05, 0.05), 4)
            )

            # --- Engine RPM / GPS Time / Gear согласованы со скоростью ---
            engine_rpm.append(
                round(2500.0 + spd * 25.0 + rng.uniform(-100.0, 100.0), 1)
            )
            gps_time.append(round(len(gps_time) * dt, 6))
            gear.append(float(int(max(1.0, min(8.0, spd / 45.0 + 1.0)))))

    # --- G Force Long (g): из конечной разности Ground Speed (км/ч -> м/с -> g) ---
    g_long: list[float] = []
    for i in range(n_total):
        if 0 < i < n_total - 1:
            dv = (ground_speed[i + 1] - ground_speed[i - 1]) / (2.0 * dt)
        elif i == 0:
            dv = (ground_speed[1] - ground_speed[0]) / dt
        else:
            dv = (ground_speed[-1] - ground_speed[-2]) / dt
        g_long.append(round(dv / 3.6 / 9.81, 4))

    channels = [
        ChannelSeries("Ground Speed", "km/h", ground_speed, 100.0),
        ChannelSeries("Throttle Pos", "%", throttle_pos, 50.0),
        ChannelSeries("Brake Pos", "%", brake_pos, 50.0),
        ChannelSeries("Steering Pos", "%", steering_pos, 100.0),
        ChannelSeries("Engine RPM", "RPM", engine_rpm, 100.0),
        ChannelSeries("GPS Time", "s", gps_time, 100.0),
        ChannelSeries("G Force Lat", "G", g_lat, 10.0),
        ChannelSeries("G Force Long", "G", g_long, 10.0),
        ChannelSeries("Gear", "", gear, 0.0),  # event-канал (REAL_SCHEMA.md)
    ]
    for w in ("FL", "FR", "RL", "RR"):
        channels.append(ChannelSeries(f"Wheel Speed-{w}", "m/s", ws[w], 100.0))
    for w in ("FL", "FR", "RL", "RR"):
        channels.append(
            ChannelSeries(f"TyresTempLeft-{w}", "C", tyres_left[w], 100.0)
        )
    for w in ("FL", "FR", "RL", "RR"):
        channels.append(
            ChannelSeries(f"TyresTempRight-{w}", "C", tyres_right[w], 100.0)
        )

    return TelemetryData(
        channels=channels,
        samples=[],
        laps=[],
        metadata={
            "CarClass": "GT3",
            "DriverName": "Synthetic",
            "SessionType": "Practice",
            "TrackName": "Synthetic",
        },
        version="1",
    )


def generate_synthetic_svm(
    car: str = "Hypercar", track: str = "Le Mans"
) -> SetupFile:
    """Сгенерировать детерминированный синтетический .svm сетап.

    Legacy-схема (Шаг 2): 6 секций — Suspension, Aerodynamics,
    Differential, Brakes, Electronics, Tyres; значения — простые строки.
    setup.header остаётся ПУСТЫМ: при generate_svm сериализатор сам
    подставит '// Car: ...' / '// Track: ...', round-trip идемпотентен.

    Существующие тесты (test_synthetic.py, test_setup_advisor.py)
    опираются именно на эту legacy-схему.
    """
    setup = SetupFile(car=car, track=track)

    # Шапка НЕ генерируется: setup.header остаётся ПУСТЫМ; при
    # сериализации generate_svm сам подставит '// Car: ...' / '// Track: ...'.

    setup.sections.append(
        SetupSection(
            name="Suspension",
            params={
                "FrontARB": "5",
                "RearARB": "4",
                "FrontSpringRate": "3",    # = SpringSetting (FL)
                "RearSpringRate": "4",     # = SpringSetting (RL)
                "FrontRideHeight": "5.2",  # = RideHeightSetting (FL)
                "RearRideHeight": "7.0",   # = RideHeightSetting (RL)
            },
        )
    )
    setup.sections.append(
        SetupSection(
            name="Aerodynamics",
            params={
                "FrontRideHeight": "5.2",
                "RearRideHeight": "7.0",
                "RearWing": "23",  # = RWSetting (REARWING)
                "WingSetting": "Medium",
                "FrontSplitter": "4",
            },
        )
    )
    setup.sections.append(
        SetupSection(
            name="Differential",
            params={
                "DiffPower": "55",
                "DiffCoast": "0",    # = DiffCoastSetting (DRIVELINE)
                "DiffPreload": "3",  # = DiffPreloadSetting (DRIVELINE)
            },
        )
    )
    setup.sections.append(
        SetupSection(
            name="Brakes",
            params={
                "BrakeBias": "56",    # = RearBrakeSetting (CONTROLS)
                "BrakeMigration": "0",  # = BrakeMigrationSetting (CONTROLS)
                "BrakeDuctTape": "Front",  # = BrakeDuctSetting (BODYAERO)
            },
        )
    )
    setup.sections.append(
        SetupSection(
            name="Electronics",
            params={
                "TC": "4",     # = TractionControlMapSetting (CONTROLS)
                "TC2": "4",    # = TCPowerCutMapSetting (CONTROLS)
                "ABS": "6",    # = AntilockBrakeSystemMapSetting (CONTROLS)
                "EngineBrake": "0",  # = EngineBrakingMapSetting (ENGINE)
            },
        )
    )
    setup.sections.append(
        SetupSection(
            name="Tyres",
            params={
                "FrontCamber": "-2.20",  # = CamberSetting (FRONTLEFT)
                "RearCamber": "-1.90",   # = CamberSetting (REARLEFT)
                "FrontToe": "-0.117",    # = FrontToeInSetting (SUSPENSION)
                "RearToe": "0.234",      # = RearToeInSetting (SUSPENSION)
                "ColdPressureFL": "136",  # = PressureSetting (FRONTLEFT) kPa
                "ColdPressureFR": "136",
                "ColdPressureRL": "136",
                "ColdPressureRR": "136",
                "HotPressureFL": "150",   # (синтетика: холодные + ~10%)
                "HotPressureFR": "150",
                "HotPressureRL": "150",
                "HotPressureRR": "150",
            },
        )
    )

    return setup


def generate_synthetic_duckdb(path: str | Path, seed: int = DEFAULT_SEED) -> Path:
    """Записать РЕАЛЬНЫЙ .duckdb-файл синтетической сессии LMU.

    Схема — по docs/REAL_SCHEMA.md (валидировано на записи патча 1.5):
    - таблица `metadata` (key/value), 12 реальных ключей, включая
      Version='1' (версия СХЕМЫ .duckdb, не патча игры);
    - таблица `channelsList` (channelName/frequency/unit) — источник
      единиц и частот Continuous/Wheel-каналов;
    - таблица `eventsList` (eventName/unit) — источник единиц
      Event-каналов;
    - Continuous-таблицы с одним столбцом `value` ("Ground Speed" км/ч,
      "Engine RPM" RPM, "Throttle Pos" %, "Brake Pos" %);
    - Event-таблица "Gear" (столбцы ts/value, единицы пустые);
    - Wheel-таблицы "Wheel Speed" (м/с) и "TyresTempLeft" (C)
      (столбцы value1..value4 = FL/FR/RL/RR);
    - Wheel-event-таблица "TyresCompound" (столбцы ts + value1..value4,
      разворачивается в TyresCompound-FL/-FR/-RL/-RR).

    duckdb импортируется ЛЕНИВО внутри функции: модуль-генератор
    остаётся импорто-безопасным без установленной duckdb. Детерминизм:
    random.Random(seed); два вызова с одним seed дают идентичный файл.

    Возвращает путь к записанному файлу (тот же, что передан в path).
    """
    try:
        import duckdb  # type: ignore  # ленивый импорт
    except ImportError as exc:
        raise ImportError(
            "duckdb не установлен. Установка: pip install duckdb==2.0.1"
        ) from exc

    p = Path(path)
    rng = random.Random(seed)
    n = 200  # отсчётов на непрерывный канал (~4 c при 50 Гц)

    con = duckdb.connect(str(p))
    try:
        # --- metadata (key/value): 12 реальных ключей (REAL_SCHEMA.md) ---
        con.execute('CREATE TABLE "metadata" ("key" VARCHAR, "value" VARCHAR)')
        metadata_rows = [
            ("Version", "1"),  # версия СХЕМЫ .duckdb (не патча игры)
            ("RecordingTime", "2026-01-01T12_00_00Z"),
            ("SessionTime", "00:10:00"),
            ("SessionType", "Practice"),
            ("CarClass", "GT3"),
            ("CarName", "Ferrari 296 GT3"),
            ("DriverName", "Synthetic"),
            ("SteamID", "0"),
            ("TrackLayout", "Le Mans"),
            ("TrackName", "Le Mans"),
            ("WeatherConditions", "Dry"),
            ("CarSetup", "{}"),  # строка (JSON), как в реальном файле
        ]
        con.executemany(
            'INSERT INTO "metadata" ("key", "value") VALUES (?, ?)',
            metadata_rows,
        )

        # --- channelsList: источник единиц и частот каналов ---
        con.execute(
            'CREATE TABLE "channelsList" ('
            '"channelName" VARCHAR, "frequency" INTEGER, "unit" VARCHAR)'
        )
        channel_rows = [
            ("Ground Speed", 100, "km/h"),
            ("Engine RPM", 100, "RPM"),
            ("Throttle Pos", 50, "%"),
            ("Brake Pos", 50, "%"),
            ("Wheel Speed", 100, "m/s"),
            ("TyresTempLeft", 100, "C"),
        ]
        con.executemany(
            'INSERT INTO "channelsList" '
            '("channelName", "frequency", "unit") VALUES (?, ?, ?)',
            channel_rows,
        )

        # --- eventsList: источник единиц Event-каналов ---
        con.execute(
            'CREATE TABLE "eventsList" ("eventName" VARCHAR, "unit" VARCHAR)'
        )
        event_rows = [
            ("Gear", ""),
            ("TyresCompound", ""),
        ]
        con.executemany(
            'INSERT INTO "eventsList" ("eventName", "unit") VALUES (?, ?)',
            event_rows,
        )

        # --- Continuous-таблицы: один столбец `value` ---
        # Диапазоны — в КАНОНИЧЕСКИХ единицах (channelsList REAL_SCHEMA.md):
        # Ground Speed км/ч, Engine RPM RPM, Throttle/Brake Pos % (0..100).
        continuous = {
            "Ground Speed": (60.0, 300.0),
            "Engine RPM": (2500.0, 8000.0),
            "Throttle Pos": (0.0, 100.0),
            "Brake Pos": (0.0, 100.0),
        }
        for name, (lo, hi) in continuous.items():
            con.execute(f'CREATE TABLE "{name}" ("value" DOUBLE)')
            rows = [
                (round(lo + (hi - lo) * rng.random(), 4),) for _ in range(n)
            ]
            con.executemany(f'INSERT INTO "{name}" ("value") VALUES (?)', rows)

        # --- Event-таблица "Gear": ts/value ---
        con.execute('CREATE TABLE "Gear" ("ts" DOUBLE, "value" DOUBLE)')
        gear_rows = [
            (round(i * 0.5, 3), float(rng.randint(1, 8))) for i in range(20)
        ]
        con.executemany('INSERT INTO "Gear" ("ts", "value") VALUES (?, ?)', gear_rows)

        # --- Wheel-таблицы: value1..value4 = FL/FR/RL/RR ---
        # Wheel Speed — в м/с (0..100 м/с), TyresTempLeft — в C (70..110 C).
        wheel_ranges = {
            "Wheel Speed": (0.0, 100.0),
            "TyresTempLeft": (70.0, 110.0),
        }
        for name, (base_lo, base_hi) in wheel_ranges.items():
            con.execute(
                f'CREATE TABLE "{name}" ('
                '"value1" DOUBLE, "value2" DOUBLE, "value3" DOUBLE, "value4" DOUBLE)'
            )
            rows = []
            for _ in range(n):
                vals = [
                    round(base_lo + (base_hi - base_lo) * rng.random(), 3)
                    for _ in range(4)
                ]
                rows.append(tuple(vals))
            con.executemany(
                f'INSERT INTO "{name}" ("value1", "value2", "value3", "value4") '
                "VALUES (?, ?, ?, ?)",
                rows,
            )

        # --- Wheel-event-таблица "TyresCompound": ts + value1..value4 ---
        # 5-колоночная форма: разворачивается в TyresCompound-FL/-FR/-RL/-RR;
        # значение — номер состава резины (целое), единицы пустые (eventsList).
        con.execute(
            'CREATE TABLE "TyresCompound" ('
            '"ts" DOUBLE, "value1" INTEGER, "value2" INTEGER, '
            '"value3" INTEGER, "value4" INTEGER)'
        )
        compound_rows = [
            (
                round(i * 5.0, 3),
                rng.randint(1, 4),
                rng.randint(1, 4),
                rng.randint(1, 4),
                rng.randint(1, 4),
            )
            for i in range(10)
        ]
        con.executemany(
            'INSERT INTO "TyresCompound" '
            '("ts", "value1", "value2", "value3", "value4") VALUES (?, ?, ?, ?, ?)',
            compound_rows,
        )
    finally:
        con.close()

    return p
