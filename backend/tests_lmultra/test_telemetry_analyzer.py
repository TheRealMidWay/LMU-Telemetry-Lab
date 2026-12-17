"""Тесты анализатора телеметрии на детерминированной «поворотной» телеметрии.

Шаг 2. Все тесты работают на синтетических данных generate_corner_telemetry
(random.Random(seed), фиксированный seed) — без реальных файлов и запущенной
игры. Проверяются: форма каналов, тормозные зоны, баланс поворотов
understeer/oversteer, блокировки, пробуксовки, разброс температур шин,
полный профиль драйвера и детерминизм генератора.
"""

from __future__ import annotations

from lmultra.models import ChannelSeries, TelemetryData
from lmultra.synthetic.generator import generate_corner_telemetry
from lmultra.telemetry_analyzer import (
    DriverStyleProfile,
    analyze_braking,
    analyze_cornering,
    analyze_driver_style,
    analyze_exit,
    analyze_tires,
    detect_braking_zones,
    detect_corners,
)

EXPECTED_CORNER_CHANNELS = (
    "Time", "Speed", "Throttle", "Brake", "Steering", "YawRate", "RPM",
    "Gear", "WheelSpeedFL", "WheelSpeedFR", "WheelSpeedRL", "WheelSpeedRR",
    "LateralAccel", "LongitudinalAccel", "TireTempFL_I", "TireTempRR_O",
    "SuspensionTravelFL",
)


def test_corner_telemetry_channel_shape():
    """Все каналы согласованы по длине n_corners * samples_per_corner."""
    td = generate_corner_telemetry(n_corners=3, samples_per_corner=200)
    n = 3 * 200
    assert len(td.channels) > 0
    names = {ch.name for ch in td.channels}
    for expected in EXPECTED_CORNER_CHANNELS:
        assert expected in names, f"канал {expected} отсутствует"
    for ch in td.channels:
        assert len(ch.data) == n, f"канал {ch.name} разной длины"
    assert td.n_samples == n


def test_detect_braking_zones_finds_n_corners():
    """По одной тормозной зоне на поворот (Brake > 0.05)."""
    td = generate_corner_telemetry()
    zones = detect_braking_zones(td)
    assert len(zones) == 3
    for z in zones:
        assert z.end_idx >= z.start_idx
        assert z.peak_brake > 0.5  # пик торможения ~0.7-0.9 по модели
        assert z.min_speed >= 0.0


def test_braking_zone_onset_and_trail_rate():
    """Регрессия бага _fill_zone: двойной счёт индекса пика.

    При peak_idx = start + brake.index(...) (баг) пик «уезжает» за пределы
    зоны: steps_to_peak завышается на start, brake_onset_rate занижается
    (~в 120 раз на реальном файле), а steps_from_peak < 0 -> trail_release
    slope остаётся 0. После фикса у каждой зоны: накат положительный и
    отпускание (trail-brake) отрицательное.
    """
    td = generate_corner_telemetry()
    zones = detect_braking_zones(td)
    assert len(zones) > 0
    for z in zones:
        # Пик внутри зоны (индекс уже абсолютный, без +start).
        assert z.start_idx <= z.end_idx
        # Границы подобраны так, чтобы тест ПАДАЛ на старом коде:
        # при баге (peak_idx = start + абсолютный индекс) onset занижается
        # до ~0.23-0.44 ratio/s, а steps_from_peak < 0 для средних/быстрых
        # зон -> trail_release_slope остаётся 0. После фикса: onset
        # ~0.75-1.0, slope ~ -0.4.
        assert z.brake_onset_rate > 0.5   # было бы 0.23-0.44 при баге
        assert z.trail_release_slope < -0.1  # было бы 0.0 при баге


def test_analyze_braking_peak_and_no_lockup():
    """Агрегат торможения: пик > 0.5; без инъекций блокировок нет."""
    td = generate_corner_telemetry()
    m = analyze_braking(td)
    assert m.n_zones == 3
    assert m.peak_brake_max > 0.5
    assert m.lockup_count == 0


def test_analyze_braking_lockup_injected():
    """При inject_lockup скорости колёс проседают -> события блокировки."""
    td = generate_corner_telemetry(inject_lockup=True)
    m = analyze_braking(td)
    assert m.lockup_count > 0


def test_detect_corners_count():
    """Детект поворотов по Steering: один поворот на блок модели."""
    td = generate_corner_telemetry()
    corners = detect_corners(td)
    assert len(corners) == 3
    for c in corners:
        assert c.steering_peak > 30.0  # пороги/пики подобраны > 30 deg
        assert c.apex_idx >= c.entry_idx
        assert c.exit_idx >= c.apex_idx


def test_analyze_cornering_neutral():
    """Без смещений баланс нейтральный (упрощённая yaw-модель)."""
    td = generate_corner_telemetry()
    m = analyze_cornering(td)
    assert m.n_corners == 3
    assert m.understeer_count == 0
    assert m.oversteer_count == 0
    assert m.balance == "neutral"


def test_analyze_cornering_understeer():
    """understeer_bias=15.0 -> недоповорот в поворотах (THRESH=8.0 deg/s)."""
    td = generate_corner_telemetry(understeer_bias=15.0)
    m = analyze_cornering(td)
    assert m.understeer_count > 0
    assert m.balance == "understeer"


def test_analyze_cornering_oversteer():
    """oversteer_bias=15.0 -> избыток поворота (THRESH=8.0 deg/s)."""
    td = generate_corner_telemetry(oversteer_bias=15.0)
    m = analyze_cornering(td)
    assert m.oversteer_count > 0
    assert m.balance == "oversteer"


def _steer_td(steering: list) -> TelemetryData:
    """Ручная телеметрия только каналом Steering (+ Time для dt), 50 Гц.

    Структура как в synthetic/generator.py: ChannelSeries('Steering','deg',
    ...) + канал 'Time' (шаг 0.02 с), из которого _dt берёт dt.
    """
    n = len(steering)
    return TelemetryData(channels=[
        ChannelSeries("Time", "s", [i * 0.02 for i in range(n)], 50.0),
        ChannelSeries("Steering", "deg", steering, 50.0),
    ])


def test_detect_corners_ignores_short_spike():
    """Короткий шумовой всплеск (<300 мс) НЕ засчитывается как поворот.

    Одиночный пик 50 deg длительностью 10 отсчётов при 50 Гц (200 мс):
    пик превышает порог входа 40 deg, но минимальная длительность 300 мс
    (min_samples = round(0.3/0.02) = 15 отсчётов) отсекает всплеск.
    """
    steering = [0.0] * 20 + [50.0] * 10 + [0.0] * 20
    td = _steer_td(steering)
    assert len(detect_corners(td)) == 0


def test_detect_corners_hysteresis_no_fragmentation():
    """Гистерезис (вход 40 / выход 20) схлопывает колебания в ОДИН поворот.

    Руль поднимается >40 deg, затем колеблется в зоне 25-45 deg (НЕ опускаясь
    ниже порога выхода 20 deg), затем спадает к 0. При едином пороге 30 deg
    колебания вокруг него дробили бы поворот на фрагменты; с гистерезисом —
    ровно 1 поворот.
    """
    steering = (
        [0.0] * 20                      # прямоая
        + [45.0, 50.0, 48.0]            # подъём выше порога входа 40
        + [30.0, 42.0, 28.0, 45.0, 33.0, 38.0,
           25.0, 44.0, 30.0, 41.0, 27.0, 36.0]  # колебания 25-45 (>20 = выход)
        + [15.0, 5.0, 0.0]              # спад ниже порога выхода 20
        + [0.0] * 20                    # прямоая
    )
    td = _steer_td(steering)
    corners = detect_corners(td)
    assert len(corners) == 1
    # Длительность поворота покрывает всю зону руления (>> 300 мс = 15 отсчётов).
    assert corners[0].exit_idx - corners[0].entry_idx + 1 >= 15


def test_detect_corners_counts_long_corner():
    """Один длинный поворот (>300 мс выше порога входа) = ровно 1 поворот.

    40 отсчётов при 50 Гц (800 мс) удержания 90 deg: длительность превышает
    min_samples = 15 отсчётов (300 мс) — поворот засчитывается.
    """
    steering = [0.0] * 20 + [90.0] * 40 + [0.0] * 20
    td = _steer_td(steering)
    corners = detect_corners(td)
    assert len(corners) == 1
    assert corners[0].steering_peak == 90.0
    assert corners[0].exit_idx - corners[0].entry_idx == 39


def test_analyze_exit_no_wheelspin():
    """Без инъекций пробуксовок нет; дроссель открывается на выходе."""
    td = generate_corner_telemetry()
    m = analyze_exit(td)
    assert m.wheelspin_count == 0
    assert m.throttle_onset_rate_peak > 0.0


def test_analyze_exit_wheelspin_injected():
    """При inject_wheelspin задние колёса быстрее машины -> события."""
    td = generate_corner_telemetry(inject_wheelspin=True)
    m = analyze_exit(td)
    assert m.wheelspin_count > 0


def _exit_td(yaw_val: float, n: int = 40) -> TelemetryData:
    """Ручная телеметрия фазы выхода: канонические имена, 50 Гц.

    Speed=100 км/ч, Throttle: ступенька 0->1 на 10-м отсчёте,
    Steering=+40 deg (постоянный поворот), YawRate=yaw_val (постоянный).
    """
    return TelemetryData(channels=[
        ChannelSeries("Time", "s", [i * 0.02 for i in range(n)], 50.0),
        ChannelSeries("Speed", "km/h", [100.0] * n, 50.0),
        ChannelSeries("Throttle", "ratio",
                      [0.0] * 10 + [1.0] * (n - 10), 50.0),
        ChannelSeries("Steering", "deg", [40.0] * n, 50.0),
        ChannelSeries("YawRate", "deg/s", [yaw_val] * n, 50.0),
    ])


def test_counter_steer_ignores_low_yaw():
    """|yaw| <= COUNTER_STEER_MIN_YAW (15.0 deg/s) — шум НЕ засчитывается.

    Знаки противоположны (steering +40, yaw -10.0), скорость и дроссель
    в зоне выхода, но угловая скорость мала — порог |yaw| > 15 (физичный
    занос GT3) отсекает переходные фазы выхода (распрямление руля;
    median шума 4.28 deg/s на эталоне Algarve).
    """
    m = analyze_exit(_exit_td(yaw_val=-10.0))
    assert m.counter_steer_count == 0


def test_counter_steer_counts_above_yaw_threshold():
    """|yaw| > 15.0 deg/s при противоположных знаках — ЗАСЧИТЫВАЕТСЯ."""
    m = analyze_exit(_exit_td(yaw_val=-20.0))
    # Один непрерывный прогон контр-руления = одно событие.
    assert m.counter_steer_count == 1


def test_throttle_onset_rate_windowed():
    """Оконный rate: ΔThrottle за окно / длительность окна.

    Ступенька 0->1 при 50 Гц: W = round(0.2/0.02) = 10 отсчётов,
    rate = 1.0 / (10 * 0.02) = 5.0 ratio/s. Попарная разность дала бы
    1.0/0.02 = 50/s (нефизично) — тест различает подходы.
    """
    m = analyze_exit(_exit_td(yaw_val=0.0))
    assert 4.9 <= m.throttle_onset_rate_peak <= 5.1


def test_analyze_tires_spread_nonzero():
    """Температуры Inner < Middle < Outer по построению -> spread > 0."""
    td = generate_corner_telemetry()
    m = analyze_tires(td)
    assert len(m.per_wheel) == 4
    for w, spread in m.per_wheel.items():
        assert spread > 0.0, f"колесо {w}: spread должен быть положительным"
    assert m.avg_spread != 0.0


def test_analyze_driver_style_profile():
    """Полный профиль: summary непустой, под-объекты заполнены."""
    td = generate_corner_telemetry()
    p = analyze_driver_style(td)
    assert isinstance(p, DriverStyleProfile)
    assert p.summary  # текстовое summary непустое
    assert p.braking.n_zones == 3
    assert p.cornering.n_corners == 3
    assert p.braking.peak_brake_max > 0.0
    assert p.exit.throttle_onset_rate_peak > 0.0
    assert p.tires.avg_spread != 0.0


def test_corner_telemetry_deterministic():
    """Два вызова с одним seed дают идентичные данные."""
    a = generate_corner_telemetry(n_corners=3, samples_per_corner=200, seed=42)
    b = generate_corner_telemetry(n_corners=3, samples_per_corner=200, seed=42)
    assert [ch.name for ch in a.channels] == [ch.name for ch in b.channels]
    for ca, cb in zip(a.channels, b.channels):
        assert ca.data == cb.data