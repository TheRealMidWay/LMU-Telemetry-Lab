"""Тесты синтетического генератора: длина каналов, диапазоны, детерминизм."""

from __future__ import annotations

from lmultra.synthetic.generator import (
    generate_lap_telemetry,
    generate_synthetic_svm,
)

EXPECTED_SVM_SECTIONS = [
    "Suspension",
    "Aerodynamics",
    "Differential",
    "Brakes",
    "Electronics",
    "Tyres",
]


def test_generate_lap_telemetry_channel_lengths(sample_telemetry):
    n = len(sample_telemetry.channels[0].data)
    assert n == 1000  # дефолт DEFAULT_N_SAMPLES
    for ch in sample_telemetry.channels:
        assert len(ch.data) == n, f"канал {ch.name} разной длины"
    assert sample_telemetry.n_samples == n


def test_generate_lap_telemetry_expected_channels(sample_telemetry):
    names = {ch.name for ch in sample_telemetry.channels}
    assert names == {"Speed", "Throttle", "Brake", "Steering", "YawRate", "RPM", "Gear"}


def test_generate_lap_telemetry_value_ranges(sample_telemetry):
    for ch in sample_telemetry.channels:
        for v in ch.data:
            if ch.name in ("Throttle", "Brake"):
                assert 0.0 <= v <= 1.0, f"{ch.name}: {v} вне 0..1"
            elif ch.name == "Speed":
                assert v >= 0.0, f"Speed отрицательна: {v}"
            elif ch.name == "RPM":
                assert v >= 0.0
            elif ch.name == "Gear":
                assert v >= 1.0


def test_generate_lap_telemetry_samples_consistent(sample_telemetry):
    """Строчная форма (samples) согласована с канальной по длине и speed."""
    assert len(sample_telemetry.samples) == len(sample_telemetry.channels[0].data)
    speed_ch = sample_telemetry.channel("Speed")
    assert speed_ch is not None
    for i, s in enumerate(sample_telemetry.samples):
        assert s.time is not None and s.speed is not None
        assert abs(s.speed - speed_ch.data[i]) < 1e-6


def test_generate_lap_telemetry_deterministic():
    a = generate_lap_telemetry(n_samples=200, seed=42)
    b = generate_lap_telemetry(n_samples=200, seed=42)
    for ca, cb in zip(a.channels, b.channels):
        assert ca.name == cb.name
        assert ca.data == cb.data


def test_generate_synthetic_svm_sections():
    setup = generate_synthetic_svm()
    names = [s.name for s in setup.sections]
    for expected in EXPECTED_SVM_SECTIONS:
        assert expected in names, f"секция {expected} отсутствует"
    assert setup.car == "Hypercar"
    assert setup.track == "Le Mans"


def test_generate_synthetic_svm_realistic_keys():
    """Проверяем присутствие ключевых фикстур в ожидаемых секциях."""
    setup = generate_synthetic_svm()
    checks = {
        "Suspension": ["FrontARB", "RearARB", "FrontSpringRate", "RearSpringRate",
                       "FrontRideHeight", "RearRideHeight"],
        "Aerodynamics": ["RearWing"],
        "Differential": ["DiffPower", "DiffCoast", "DiffPreload"],
        "Brakes": ["BrakeBias", "BrakeMigration"],
        "Electronics": ["TC", "TC2"],
        "Tyres": ["FrontCamber", "RearCamber", "FrontToe", "RearToe",
                  "ColdPressureFL", "HotPressureFL"],
    }
    for section_name, keys in checks.items():
        sec = setup.section(section_name)
        assert sec is not None
        for key in keys:
            assert key in sec.params, f"{section_name}.{key} отсутствует"


def test_generate_synthetic_svm_deterministic():
    a = generate_synthetic_svm()
    b = generate_synthetic_svm()
    assert [s.name for s in a.sections] == [s.name for s in b.sections]
    for sa, sb in zip(a.sections, b.sections):
        assert sa.params == sb.params
