"""Тесты адаптера нативной .duckdb записи LMU.

Покрывают: MockDuckDBReader (детерминизм, каналы, канонические единицы,
metadata, версия схемы), round-trip generate_synthetic_duckdb ->
DuckDBReader.read на реальном .duckdb-файле (фикстура tmp_path),
wheel-event таблицы, служебные таблицы (channelsList/eventsList),
определение версии схемы через detect_version и фабрику duckdb_reader.
Реальная библиотека duckdb при этом уже установлена.
"""

from __future__ import annotations

from lmultra.adapters.duckdb import (
    DuckDBReader,
    MockDuckDBReader,
    detect_version,
    duckdb_reader,
)
from lmultra.synthetic.generator import generate_synthetic_duckdb

WHEEL_POSITIONS = ("FL", "FR", "RL", "RR")


def test_mock_reader_channels_names_and_lengths():
    data = MockDuckDBReader(n_samples=100).read("session.duckdb")

    names = {ch.name for ch in data.channels}
    assert data.n_channels > 0
    assert "Speed" in names
    assert "Throttle" in names
    assert "Brake" in names
    assert "Steering" in names
    assert "RPM" in names
    for pos in WHEEL_POSITIONS:
        assert f"Wheel Speed-{pos}" in names
        assert f"TyresTempLeft-{pos}" in names

    lengths = {len(ch.data) for ch in data.channels}
    assert lengths == {100}, "все каналы должны быть одинаковой длины"


def test_mock_reader_units_canonical():
    """Канонические единицы (docs/REAL_SCHEMA.md): % для положений педалей
    и руля, м/с для скоростей колёс, C для температур."""
    data = MockDuckDBReader(n_samples=10).read("session.duckdb")
    units = {ch.name: ch.unit for ch in data.channels}
    assert units["Speed"] == "km/h"
    assert units["Throttle"] == "%"
    assert units["Brake"] == "%"
    assert units["Steering"] == "%"
    assert units["RPM"] == "RPM"
    for pos in WHEEL_POSITIONS:
        assert units[f"Wheel Speed-{pos}"] == "m/s"
        assert units[f"TyresTempLeft-{pos}"] == "C"


def test_mock_reader_metadata_and_version():
    data = MockDuckDBReader().read("session.duckdb")
    assert data.version == "1"  # версия СХЕМЫ (не патча игры)
    assert data.metadata["Version"] == "1"
    assert "TrackName" in data.metadata
    assert data.metadata["TrackName"] == "Le Mans"
    assert data.metadata["CarClass"] == "Hypercar"


def test_mock_reader_is_deterministic():
    """Два вызова с одним seed -> идентичные данные."""
    a = MockDuckDBReader(n_samples=100, seed=42).read("x.duckdb")
    b = MockDuckDBReader(n_samples=100, seed=42).read("x.duckdb")
    for ca, cb in zip(a.channels, b.channels):
        assert ca.name == cb.name
        assert ca.unit == cb.unit
        assert ca.data == cb.data
    assert a.metadata == b.metadata
    assert a.version == b.version == "1"


def test_synthetic_duckdb_roundtrip(tmp_path):
    """generate_synthetic_duckdb -> DuckDBReader.read на реальном файле."""
    path = tmp_path / "session.duckdb"
    generate_synthetic_duckdb(path)

    data = DuckDBReader().read(path)
    assert data.n_channels > 0
    # metadata: реальные ключи, Version — версия схемы.
    assert data.metadata["TrackName"] == "Le Mans"
    assert data.metadata["Version"] == "1"
    assert data.metadata["SessionType"] == "Practice"
    assert data.version == "1"  # версия схемы из metadata

    # Continuous-каналы: канонические единицы и реальные частоты
    # из channelsList.
    gs = data.channel("Ground Speed")
    assert gs is not None
    assert gs.unit == "km/h"
    assert gs.frequency_hz == 100.0
    assert len(gs.data) > 0
    rpm = data.channel("Engine RPM")
    assert rpm is not None
    assert rpm.unit == "RPM"
    assert rpm.frequency_hz == 100.0
    thr = data.channel("Throttle Pos")
    assert thr is not None
    assert thr.unit == "%"
    assert thr.frequency_hz == 50.0
    brk = data.channel("Brake Pos")
    assert brk is not None
    assert brk.unit == "%"
    assert brk.frequency_hz == 50.0

    # Wheel-таблицы развёрнуты в 4 канала в порядке FL/FR/RL/RR,
    # единицы/частоты — из channelsList.
    for pos in WHEEL_POSITIONS:
        ws = data.channel(f"Wheel Speed-{pos}")
        assert ws is not None, f"Wheel Speed-{pos} должен быть развёрнут"
        assert ws.unit == "m/s"
        assert ws.frequency_hz == 100.0
        assert len(ws.data) > 0
        tt = data.channel(f"TyresTempLeft-{pos}")
        assert tt is not None
        assert tt.unit == "C"
        assert tt.frequency_hz == 100.0

    # Event-таблицы стали каналами: frequency_hz = 0.0 (без фикс. частоты).
    gear = data.channel("Gear")
    assert gear is not None
    assert gear.frequency_hz == 0.0
    assert len(gear.data) > 0


def test_wheel_event_table_expanded(tmp_path):
    """Wheel-event-таблица (ts + value1..value4, например TyresCompound)
    разворачивается в 4 канала -FL/-FR/-RL/-RR."""
    path = tmp_path / "session.duckdb"
    generate_synthetic_duckdb(path)

    data = DuckDBReader().read(path)
    for pos in WHEEL_POSITIONS:
        ch = data.channel(f"TyresCompound-{pos}")
        assert ch is not None, (
            f"TyresCompound-{pos} должен быть развёрнут из wheel-event таблицы"
        )
        assert len(ch.data) > 0
        assert ch.frequency_hz == 0.0  # wheel-event: без фикс. частоты


def test_service_tables_not_channels(tmp_path):
    """Служебные таблицы metadata/channelsList/eventsList не становятся
    каналами, но читаются (metadata -> TelemetryData.metadata, остальные
    две — как источник единиц/частот)."""
    path = tmp_path / "session.duckdb"
    generate_synthetic_duckdb(path)

    data = DuckDBReader().read(path)
    names = {ch.name for ch in data.channels}
    assert "channelsList" not in names
    assert "eventsList" not in names
    assert "metadata" not in names
    # channelsList действительно использован: частота взята оттуда.
    gs = data.channel("Ground Speed")
    assert gs is not None and gs.frequency_hz > 0


def test_detect_version_schema():
    """Версия = версия схемы из metadata['Version'] ('1' в реальном
    файле); при отсутствии ключа — ''."""
    assert detect_version({"Version": "1"}, ["Ground Speed", "Gear"]) == "1"
    assert detect_version({}, ["Ground Speed", "Brake Pos"]) == ""


def test_factory_returns_reader():
    assert isinstance(duckdb_reader(mock=True), MockDuckDBReader)
    assert isinstance(duckdb_reader(path="session.duckdb"), DuckDBReader)
    assert isinstance(duckdb_reader(), DuckDBReader)
    assert not isinstance(duckdb_reader(), MockDuckDBReader)