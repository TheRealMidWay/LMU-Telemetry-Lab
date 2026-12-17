"""Аналитический слой LMUltra: метрики стиля вождения по телеметрии.

Шаг 2. Разбирает колоночную ``TelemetryData`` (каналы MoTeC/синтетики) на
фазы поворота (торможение / поворот / выход) и извлекает метрики драйверского
профиля:

* торможение  — зоны, пик педали, скорость наката/отпускания, блокировки;
* поворот     — вход/апекс/выход, пик и скорость поворота руля, баланс
                understeer/oversteer (упрощённая yaw-модель);
* выход       — скорость открытия дросселя, пробуксовки, контр-руление;
* шины        — разброс температур Inner/Outer по каждому колесу.

Все formulas упрощены и задокументированы в соответствующих функциях:
модель намеренно не является физической симуляцией — её задача дать
детерминированные, интерпретируемые метрики для профиля драйвера.
Пороговые константы (пороги SlipRate, THRESH и т.п.) — фикстуры, которые
уточняются при валидации против реальных логов.

Вход допускает КАНОНИЧЕСКИЕ имена каналов (Speed, Throttle, Brake,
Steering, YawRate, RPM, Gear, Time, WheelSpeedFL/FR/RL/RR,
TireTempFL_I/O..., LateralAccel, LongitudinalAccel) и РЕАЛЬНЫЕ имена LMU
(Ground Speed, Throttle Pos, Brake Pos, Steering Pos, Engine RPM,
GPS Time, Wheel Speed-*, TyresTempLeft/Right-*, G Force Lat/Long).
Единицы нормализуются через channel_mapping.canonicalize_telemetry
(Steering Pos % -> deg, Throttle/Brake Pos % -> ratio 0..1,
Wheel Speed м/с -> км/ч), затем все непрерывные каналы ресемпливятся
к оси времени канала Time (resample_to_master). При отсутствии канала
Yaw Rate строится физический yaw-прокси из G Force Lat + Speed:
yaw_degps = lat_g * 9.81 / max(v_mps, 1.0) * 180/pi.

Только stdlib (dataclasses/typing); никаких внешних зависимостей.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from lmultra.channel_mapping import canonicalize_telemetry
from lmultra.models import TelemetryData

# ---------------------------------------------------------------------------
# Пороговые константы (упрощённая модель; значения — фикстуры для настройки)
# ---------------------------------------------------------------------------

# Коэффициент упрощённой yaw-модели (deg/s на deg руля).
# ДОЛЖЕН совпадать с YAW_GAIN в synthetic/generator.py — иначе expected_yaw
# в апексе не соответствует сгенерированному yaw_rate.
# 0.3: калибровка по реальному файлу Spa 1.5 (yaw ~ 0.3 * угол руля).
YAW_GAIN = 0.3

# Порог классификации understeer/oversteer, deg/s.
# 8.0: калибровка по реальному файлу (шум yaw-прокси ~ до 5-7 deg/s).
BALANCE_THRESH = 8.0

# Slip-порог и минимальная длительность события блокировки.
LOCKUP_SLIP = 0.25
LOCKUP_MIN_RUN = 3

# Порог пробуксовки: колесо крутится быстрее машины на 10%.
WHEELSPIN_RATIO = 1.10
# Порог открытия дросселя для учёта выхода из поворота.
THROTTLE_ONSET = 0.3
# Оконный rate открытия дросселя (сек). Оконный rate (ΔThrottle за окно /
# длительность окна) вместо MA(3)+попарной разности: 200 мс — физичный темп
# нажатия педали; попарная разность при квантовании Throttle Pos на 50 Гц
# даёт нефизичные пики (~33/s).
THROTTLE_RATE_WINDOW_S = 0.2
# Минимальный угол руля для события контр-руления, deg.
# 20.0: калибровка по реальному файлу (меньшие отклонения = шум).
COUNTER_STEER_MIN = 20.0
# Минимальная скорость для события контр-руления, km/h.
# 10.0: ниже — yaw-прокси усиливает шум lat (деление на max(v,1.0)=1.0),
# порождая ложные контр-руления на старте/пит-лейне (speed ~ 0).
COUNTER_STEER_MIN_SPEED = 10.0
# Минимальный |yaw| для события контр-руления, deg/s. Порог физичного
# заноса GT3 (~15 deg/s): значения ниже — переходные фазы выхода
# (распрямление руля на выходе; median шума |yaw| 4.28 deg/s на эталоне
# Algarve). Порог 15 даёт ~34 контр-руления за 4 круга Race вместо 224
# при 3.0 (sweep порога: >5 -> 175, >8 -> 106, >10 -> 77, >20 -> 21).
COUNTER_STEER_MIN_YAW = 15.0

# Детекция поворотов (detect_corners): двухпороговый гистерезис + минимальная
# длительность. Калибровка по эталону Algarve (Portimao) LMGT3, файл
# `Algarve International Circuit_R_2026-11-29T21_00_59Z.duckdb`
# (McLaren 720S GT3 Evo, лучший круг 1:45.68). Sweep показал: 40 deg / 20 deg /
# 300 мс даёт ~14 поворотов на лучшем круге (физично для Portimao — 15
# официальных поворотов) и ~133 на всю запись против 248 при едином пороге
# 30 deg без гистерезиса/минимальной длительности. Гистерезис (вход 40 /
# выход 20) схлопывает дробление одного поворота при колебаниях руля в зоне
# 20-40 deg; минимальная длительность отсекает шумовые всплески < 300 мс.
STEER_ENTRY_THRESHOLD = 40.0    # deg — порог ВХОДА в поворот
STEER_EXIT_THRESHOLD = 20.0     # deg — порог ВЫХОДА из поворота (ниже входа)
CORNER_MIN_DURATION_MS = 300.0  # мс — минимальная длительность поворота

# Значения по умолчанию, недостающие каналы считаем "тихими" (нули).
_ZERO_DEFAULTS = {
    "Time": 0.0,
    "Speed": 0.0,
    "Throttle": 0.0,
    "Brake": 0.0,
    "Steering": 0.0,
    "YawRate": 0.0,
    "RPM": 0.0,
    "Gear": 1.0,
}


# ---------------------------------------------------------------------------
# Dataclass-ы результатов
# ---------------------------------------------------------------------------


@dataclass
class BrakingZone:
    """Одна непрерывная зона торможения (Brake > порога)."""

    start_idx: int = 0
    end_idx: int = 0
    peak_brake: float = 0.0
    brake_onset_rate: float = 0.0      # накат педали, ratio/s
    trail_release_slope: float = 0.0   # отпускание (trail-brake), ratio/s (<0)
    min_speed: float = 0.0             # мин. скорость в зоне, km/h


@dataclass
class BrakingMetrics:
    """Агрегаты по всем тормозным зонам."""

    n_zones: int = 0
    peak_brake_max: float = 0.0
    avg_brake_onset_rate: float = 0.0
    avg_trail_release_slope: float = 0.0
    lockup_count: int = 0


@dataclass
class Corner:
    """Один поворот: вход -> апекс -> выход."""

    entry_idx: int = 0
    apex_idx: int = 0
    exit_idx: int = 0
    steering_peak: float = 0.0        # |steering| в апексе, deg
    steering_rate_peak: float = 0.0   # макс. |Δsteering|/dt на turn-in, deg/s
    yaw_rate_peak: float = 0.0        # макс. |yaw| на повороте, deg/s
    understeer_score: float = 0.0     # expected_yaw - yaw_apex, deg/s (>0 = недоповорот)
    oversteer_score: float = 0.0      # yaw_apex - expected_yaw, deg/s (>0 = переизбыток)


@dataclass
class CorneringMetrics:
    """Агрегаты по всем поворотам."""

    n_corners: int = 0
    avg_steering_rate_peak: float = 0.0
    understeer_count: int = 0
    oversteer_count: int = 0
    balance: str = "neutral"  # 'understeer' | 'oversteer' | 'neutral'


@dataclass
class ExitMetrics:
    """Агрегаты по фазам выхода из поворотов."""

    throttle_onset_rate_peak: float = 0.0  # макс. скорость открытия дросселя, ratio/s
    wheelspin_count: int = 0               # событий пробуксовки
    counter_steer_count: int = 0           # событий контр-руления


@dataclass
class TireMetrics:
    """Разброс температур шин по колесам.

    per_wheel: temp_spread = outer - inner для каждого колеса (FL/FR/RL/RR);
    avg_spread — среднее по 4 колесам.
    spread = outer - inner; ОТРИЦАТЕЛЬНЫЙ spread = внутренняя кромка
    горячее внешней (физически корректен, напр. разгруженное правое
    колесо на трассе с правыми поворотами греется внутренней кромкой
    из-за отрицательного развала).
    """

    per_wheel: dict = field(default_factory=dict)
    avg_spread: float = 0.0


@dataclass
class DriverStyleProfile:
    """Полный профиль стиля вождения + человекочитаемое summary."""

    braking: BrakingMetrics = field(default_factory=BrakingMetrics)
    cornering: CorneringMetrics = field(default_factory=CorneringMetrics)
    exit: ExitMetrics = field(default_factory=ExitMetrics)
    tires: TireMetrics = field(default_factory=TireMetrics)
    summary: str = ""


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def _get_channel(td: TelemetryData, name: str) -> Optional[list]:
    """Данные канала по имени или None (через td.channel())."""
    ch = td.channel(name)
    if ch is None:
        return None
    return list(ch.data)


def _channel_or_zero(td: TelemetryData, name: str) -> list:
    """Данные канала; если канал отсутствует — нулевая последовательность."""
    data = _get_channel(td, name)
    if data is None:
        zero = _ZERO_DEFAULTS.get(name, 0.0)
        n = td.n_samples
        return [zero] * n
    return data


def _dt(td: TelemetryData) -> float:
    """Шаг дискретизации, с.

    Берётся из канала Time (средний шаг); при его отсутствии — из
    frequency_hz первого канала; крайний случай — 0.02 с (50 Гц).
    """
    time_ch = _get_channel(td, "Time")
    if time_ch and len(time_ch) >= 2:
        diffs = [time_ch[i + 1] - time_ch[i] for i in range(len(time_ch) - 1)]
        mean_dt = sum(diffs) / len(diffs)
        if mean_dt > 0:
            return mean_dt
    if td.channels:
        freq = td.channels[0].frequency_hz
        if freq and freq > 0:
            return 1.0 / freq
    return 0.02


def _moving_average(data: list, window: int) -> list:
    """Скользящее среднее (окно window); края без полного окна усредняются по доступным элементам."""
    if window <= 1 or len(data) < window:
        return list(data)
    half = window // 2
    out: list = []
    for i in range(len(data)):
        lo = max(0, i - half)
        hi = min(len(data), i + half + 1)
        out.append(sum(data[lo:hi]) / (hi - lo))
    return out


# ---------------------------------------------------------------------------
# Торможение
# ---------------------------------------------------------------------------


def detect_braking_zones(
    td: TelemetryData, brake_threshold: float = 0.05
) -> list:
    """Непрерывные участки, где Brake > brake_threshold.

    Для каждой зоны заполняются peak_brake / brake_onset_rate /
    trail_release_slope / min_speed по упрощённым формулам:

    * brake_onset_rate = (peak_brake - brake_at_start) / (dt * steps_to_peak);
      если steps_to_peak == 0 -> 0.0;
    * trail_release_slope = (brake_at_end_of_zone - peak_brake) /
      (dt * steps_from_peak_to_end) — отрицателен при отпускании педали.
    """
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    brake = _channel_or_zero(td, "Brake")
    speed = _channel_or_zero(td, "Speed")
    dt = _dt(td)
    n = len(brake)

    zones: list = []
    in_zone = False
    start = 0
    for i in range(n):
        if not in_zone and brake[i] > brake_threshold:
            in_zone = True
            start = i
        elif in_zone and brake[i] <= brake_threshold:
            zones.append(_fill_zone(td, brake, speed, dt, start, i - 1))
            in_zone = False
    if in_zone:  # зона до самого конца выборки
        zones.append(_fill_zone(td, brake, speed, dt, start, n - 1))
    return zones


def _fill_zone(
    td: TelemetryData,
    brake: list,
    speed: list,
    dt: float,
    start: int,
    end: int,
) -> BrakingZone:
    """Заполняет метрики одной зоны торможения [start..end]."""
    z = BrakingZone(start_idx=start, end_idx=end)
    if end < start:
        return z

    # Пик торможения и его позиция.
    z.peak_brake = max(brake[start:end + 1])
    # brake.index(...) возвращает УЖЕ АБСОЛЮТНЫЙ индекс (поиск по всему
    # списку brake с ограничением start/end), поэтому +start не прибавляем.
    peak_idx = brake.index(z.peak_brake, start, end + 1)

    # Скорость в зоне (мин. скорость на торможении).
    if speed:
        z.min_speed = min(speed[start:end + 1])

    if dt <= 0:
        return z

    steps_to_peak = peak_idx - start
    if steps_to_peak > 0:
        z.brake_onset_rate = (z.peak_brake - brake[start]) / (dt * steps_to_peak)
    # trail_release_slope: отпускание от пика до конца зоны.
    steps_from_peak = end - peak_idx
    if steps_from_peak > 0:
        z.trail_release_slope = (brake[end] - z.peak_brake) / (dt * steps_from_peak)
    return z


def analyze_braking(td: TelemetryData) -> BrakingMetrics:
    """Агрегат торможения по всем зонам + детект блокировок.

    LOCKUP: slip = (Speed - WheelSpeed) / max(Speed, 1e-6) — берётся ХУДШЕЕ
    значение по 4 колесам (max slip). В тормозной зоне, если slip > 0.25 и
    держится >= 3 отсчётов подряд — одно событие блокировки. Считаем события
    по всем зонам (каждый непрерывный "прогон" считается один раз).
    """
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    zones = detect_braking_zones(td)
    m = BrakingMetrics(n_zones=len(zones))
    if not zones:
        return m

    m.peak_brake_max = max(z.peak_brake for z in zones)
    m.avg_brake_onset_rate = sum(z.brake_onset_rate for z in zones) / len(zones)
    m.avg_trail_release_slope = sum(z.trail_release_slope for z in zones) / len(zones)

    # Слип-профиль по 4 колесам ( худший = max slip по осям ).
    speed = _channel_or_zero(td, "Speed")
    ws_channels = [_get_channel(td, name) for name in
                   ("WheelSpeedFL", "WheelSpeedFR", "WheelSpeedRL", "WheelSpeedRR")]
    n = len(speed)
    worst_slip = [0.0] * n
    for ws in ws_channels:
        if ws is None:
            continue
        for i in range(min(n, len(ws))):
            slip = (speed[i] - ws[i]) / max(speed[i], 1e-6)
            if slip > worst_slip[i]:
                worst_slip[i] = slip

    # Считаем события блокировки внутри тормозных зон: непрерывный
    # «прогон» slip > порога длительностью >= MIN_RUN отсчётов = одно событие.
    for z in zones:
        run = 0
        for i in range(z.start_idx, z.end_idx + 1):
            if worst_slip[i] > LOCKUP_SLIP:
                run += 1
            else:
                if run >= LOCKUP_MIN_RUN:
                    m.lockup_count += 1
                run = 0
        if run >= LOCKUP_MIN_RUN:  # прогон до конца зоны
            m.lockup_count += 1
    return m


# ---------------------------------------------------------------------------
# Повороты (cornering)
# ---------------------------------------------------------------------------


def detect_corners(
    td: TelemetryData,
    steer_entry_threshold: float = STEER_ENTRY_THRESHOLD,
    steer_exit_threshold: float = STEER_EXIT_THRESHOLD,
    min_duration_ms: float = CORNER_MIN_DURATION_MS,
) -> list:
    """Детект поворотов по каналу Steering: гистерезис + минимальная длительность.

    Двухпороговый гистерезис (калибровка по эталону Algarve / Portimao
    LMGT3, НЕ Spa):
    * entry = момент, когда |steering| пересекает порог ВХОДА
      (steer_entry_threshold, дефолт 40 deg) снизу вверх;
    * exit  = возврат |steering| ниже порога ВЫХОДА
      (steer_exit_threshold, дефолт 20 deg — НИЖЕ порога входа): колебания
      руля в зоне 20-40 deg не рвут поворот на фрагменты;
    * apex  = индекс пика |steering| внутри поворота.

    Минимальная длительность: поворот добавляется в список только если его
    длительность (в отсчётах, exit_idx - entry_idx + 1) >= min_samples, где
    min_samples = max(1, round(min_duration_ms / 1000 / dt)) при dt > 0,
    иначе 1 (дефолт 300 мс отсекает шумовые всплески; на эталоне Algarve
    40/20/300мс даёт ~14 поворотов на лучшем круге при 15 официальных для
    Portimao, ~133 на всю запись против 248 при 30 deg без гистерезиса).
    Поворот, длящийся до конца выборки, тоже проверяется на min_samples.

    Метрики (упрощённая yaw-модель, см. константы вверху модуля):
    * steering_rate_peak = max|Δsteering|/dt на участке turn-in (entry..apex);
    * yaw_rate_peak = max|yaw_rate| на повороте (entry..exit);
    * expected_yaw = YAW_GAIN * steering_apex (steering_apex — знаковое
      значение руля в апексе);
    * understeer_score = expected_yaw - yaw_rate_apex (>0 = недоповорот),
      oversteer_score = yaw_rate_apex - expected_yaw (>0 = переизбыток);
      yaw_rate_apex берётся по модулю (знак поворота не учитываем).
    """
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    steering = _channel_or_zero(td, "Steering")
    yaw = _channel_or_zero(td, "YawRate")
    dt = _dt(td)
    n = len(steering)

    # Минимальное число отсчётов поворота: мс -> отсчёты при шаге dt.
    if dt > 0:
        min_samples = max(1, round(min_duration_ms / 1000.0 / dt))
    else:
        min_samples = 1

    corners: list = []
    in_corner = False
    entry = 0
    for i in range(n):
        if not in_corner and abs(steering[i]) > steer_entry_threshold:
            in_corner = True
            entry = i
        elif in_corner and abs(steering[i]) <= steer_exit_threshold:
            # Выход из поворота: проверяем минимальную длительность.
            if i - entry >= min_samples:
                corners.append(_fill_corner(steering, yaw, dt, entry, i - 1))
            in_corner = False
    if in_corner:  # поворот до конца выборки — тоже проверяем длительность
        if n - entry >= min_samples:
            corners.append(_fill_corner(steering, yaw, dt, entry, n - 1))
    return corners


def _fill_corner(
    steering: list, yaw: list, dt: float, entry: int, exit_idx: int
) -> Corner:
    """Заполняет метрики одного поворота [entry..exit_idx]."""
    c = Corner(entry_idx=entry, exit_idx=exit_idx)
    if exit_idx < entry:
        return c

    # Апекс = пик |steering| внутри поворота.
    abs_steering = [abs(steering[i]) for i in range(entry, exit_idx + 1)]
    c.steering_peak = max(abs_steering)
    apex_idx = entry + abs_steering.index(c.steering_peak)
    c.apex_idx = apex_idx

    # Скорость поворота руля на участке turn-in (entry..apex).
    if dt > 0 and apex_idx > entry:
        rates = [abs(steering[i + 1] - steering[i]) / dt
                 for i in range(entry, apex_idx)]
        c.steering_rate_peak = max(rates)

    # Пик yaw на повороте.
    c.yaw_rate_peak = max(abs(yaw[i]) for i in range(entry, exit_idx + 1))

    # Упрощённая yaw-модель: expected_yaw = YAW_GAIN * |steering_apex|.
    # Знак steer не влияет на magnitude-сравнение с yaw.
    expected_yaw = YAW_GAIN * c.steering_peak
    yaw_apex_abs = abs(yaw[apex_idx])
    c.understeer_score = expected_yaw - yaw_apex_abs
    c.oversteer_score = yaw_apex_abs - expected_yaw
    return c


def analyze_cornering(td: TelemetryData) -> CorneringMetrics:
    """Агрегат поворотов + классификация баланса understeer/oversteer.

    Порог THRESH = 8.0 deg/s: understeer_score > THRESH -> недоповорот
    (understeer); oversteer_score > THRESH -> переизбыток (oversteer).
    balance: 'understeer' если understeer_count > oversteer_count,
    'oversteer' если наоборот, иначе 'neutral'.
    """
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    corners = detect_corners(td)
    m = CorneringMetrics(n_corners=len(corners))
    if not corners:
        return m

    m.avg_steering_rate_peak = sum(c.steering_rate_peak for c in corners) / len(corners)
    m.understeer_count = sum(1 for c in corners if c.understeer_score > BALANCE_THRESH)
    m.oversteer_count = sum(1 for c in corners if c.oversteer_score > BALANCE_THRESH)

    if m.understeer_count > m.oversteer_count:
        m.balance = "understeer"
    elif m.oversteer_count > m.understeer_count:
        m.balance = "oversteer"
    else:
        m.balance = "neutral"
    return m


# ---------------------------------------------------------------------------
# Выход из поворота (exit)
# ---------------------------------------------------------------------------


def analyze_exit(td: TelemetryData) -> ExitMetrics:
    """Метрики фазы выхода: открытие дросселя, пробуксовка, контр-руление.

    Упрощённые правила (пороги — фикстуры):
    * throttle_onset_rate_peak = ОКОННЫЙ rate открытия дросселя:
      max ((Throttle[i] - Throttle[i-W]) / (W * dt)) на участках набора
      газа, где W = round(THROTTLE_RATE_WINDOW_S / dt) (~200 мс — физичный
      темп нажатия педали; considered "onset" при переходе через
      THROTTLE_ONSET). Оконный rate вместо MA(3)+попарной разности:
      квантование Throttle Pos на 50 Гц даёт нефизичные пики попарных
      разностей (~33/s), окно 200 мс усредняет темп до физичного ~5/s;
    * WHEELSPIN: в фазе выхода (Throttle > 0.3), если
      (WheelSpeedRL или WheelSpeedRR) > Speed * 1.10 — событие пробуксовки
      (непрерывный прогон считается одним событием);
    * COUNTER-STEER: на выходе, если sign(steering) != sign(yaw_rate) и
      |steering| > COUNTER_STEER_MIN (20.0) и |yaw_rate| >
      COUNTER_STEER_MIN_YAW (15.0 deg/s) — событие контр-руления
      (непрерывный прогон — одно событие); порог |yaw| > 15 — физичный
      занос GT3, значения ниже — переходные фазы выхода (распрямление
      руля на выходе; median шума 4.28 deg/s на эталоне Algarve),
      порог 15 отсекает шум yaw-прокси (~34 контр-руления за 4 круга
      Race вместо 224 при 3.0);
      учитывается только при speed > COUNTER_STEER_MIN_SPEED (10.0 km/h),
      чтобы yaw-прокси не порождал ложные события на низких скоростях.
    """
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    throttle = _channel_or_zero(td, "Throttle")
    speed = _channel_or_zero(td, "Speed")
    steering = _channel_or_zero(td, "Steering")
    yaw = _channel_or_zero(td, "YawRate")
    ws_rl = _get_channel(td, "WheelSpeedRL")
    ws_rr = _get_channel(td, "WheelSpeedRR")
    dt = _dt(td)
    n = len(throttle)

    m = ExitMetrics()

    # --- Скорость открытия дросселя (onset rate), ОКОННЫЙ rate ---
    # ΔThrottle за окно W отсчётов / длительность окна W*dt, где
    # W = round(THROTTLE_RATE_WINDOW_S / dt) (~200 мс — физичный темп
    # нажатия педали). Попарная разность при квантовании Throttle Pos на
    # 50 Гц даёт нефизичные пики (~33/s), окно их усредняет.
    if dt > 0 and n > 0:
        w = max(1, round(THROTTLE_RATE_WINDOW_S / dt))
        for i in range(w, n):
            delta = throttle[i] - throttle[i - w]
            if delta > 0:  # набор газа
                rate = delta / (w * dt)
                if rate > m.throttle_onset_rate_peak:
                    m.throttle_onset_rate_peak = rate

    # --- Пробуксовка и контр-руление: непрерывные прогоны = события ---
    wheelspin_run = False
    counter_run = False
    for i in range(n):
        on_exit = throttle[i] > THROTTLE_ONSET

        # WHEELSPIN: задняя ось крутится быстрее машины на >10%.
        ws_event = False
        if on_exit and speed[i] > 0:
            if ws_rl is not None and i < len(ws_rl):
                if ws_rl[i] > speed[i] * WHEELSPIN_RATIO:
                    ws_event = True
            if ws_rr is not None and i < len(ws_rr):
                if ws_rr[i] > speed[i] * WHEELSPIN_RATIO:
                    ws_event = True
        if ws_event and not wheelspin_run:
            m.wheelspin_count += 1
        wheelspin_run = ws_event

        # COUNTER-STEER: руль и yaw в разных знаках при |steering| > 20.0,
        # скорости > 10 km/h (низкие скорости — шум yaw-прокси) и
        # |yaw| > 3.0 deg/s (порог отсекает шум yaw-прокси: median |yaw|
        # в ложных событиях ~3.4 deg/s).
        cs_event = False
        if (on_exit and speed[i] > COUNTER_STEER_MIN_SPEED
                and abs(steering[i]) > COUNTER_STEER_MIN
                and abs(yaw[i]) > COUNTER_STEER_MIN_YAW):
            if steering[i] * yaw[i] < 0:
                cs_event = True
        if cs_event and not counter_run:
            m.counter_steer_count += 1
        counter_run = cs_event

    return m


# ---------------------------------------------------------------------------
# Шины
# ---------------------------------------------------------------------------


def analyze_tires(td: TelemetryData) -> TireMetrics:
    """Разброс температур Inner/Outer по каждому колесу.

    temp_spread = TireTempXX_O - TireTempXX_I (outer - inner);
    avg_spread — среднее по 4 колесам. Колесо без полной тройки каналов
    в расчёте участвует не будет; при полном отсутствии данных spread=0.
    """
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    wheels = ("FL", "FR", "RL", "RR")
    per_wheel: dict = {}
    spreads: list = []
    for w in wheels:
        inner = _get_channel(td, f"TireTemp{w}_I")
        outer = _get_channel(td, f"TireTemp{w}_O")
        if inner is None or outer is None:
            continue
        # Усредняем по всей сессии: среднее(outer) - среднее(inner).
        n = min(len(inner), len(outer))
        if n == 0:
            per_wheel[w] = 0.0
            continue
        avg_inner = sum(inner[:n]) / n
        avg_outer = sum(outer[:n]) / n
        spread = avg_outer - avg_inner
        per_wheel[w] = spread
        spreads.append(spread)

    avg_spread = sum(spreads) / len(spreads) if spreads else 0.0
    return TireMetrics(per_wheel=per_wheel, avg_spread=avg_spread)


# ---------------------------------------------------------------------------
# Полный профиль драйвера
# ---------------------------------------------------------------------------


def analyze_driver_style(td: TelemetryData) -> DriverStyleProfile:
    """Агрегирует все метрики в единый профиль + текстовое summary."""
    td = canonicalize_telemetry(td)  # реальные имена LMU -> канонические
    profile = DriverStyleProfile()
    profile.braking = analyze_braking(td)
    profile.cornering = analyze_cornering(td)
    profile.exit = analyze_exit(td)
    profile.tires = analyze_tires(td)

    b, c, e, t = profile.braking, profile.cornering, profile.exit, profile.tires
    lines = [
        "Профиль стиля вождения (упрощённая модель):",
        (f"Торможение: зон {b.n_zones}, пик {b.peak_brake_max:.2f}, "
         f"накат {b.avg_brake_onset_rate:.2f}/s, "
         f"отпускание {b.avg_trail_release_slope:.2f}/s, "
         f"блокировок {b.lockup_count}."),
        (f"Повороты: {c.n_corners}, пик скорости руля "
         f"{c.avg_steering_rate_peak:.1f} deg/s, баланс: {c.balance} "
         f"(under {c.understeer_count} / over {c.oversteer_count})."),
        (f"Выход: открытие дросселя {e.throttle_onset_rate_peak:.2f}/s, "
         f"пробуксовок {e.wheelspin_count}, контр-рулений "
         f"{e.counter_steer_count}."),
        (f"Шины: ΔT кромок (внеш−внутр) avg {t.avg_spread:+.2f}°C "
         f"({', '.join(f'{w}:{v:+.2f}' for w, v in t.per_wheel.items())})."),
    ]
    profile.summary = "\n".join(lines)
    return profile