"""Тесты адаптера MoTeC (mock-путь): каналы, длины, детерминизм."""

from __future__ import annotations

from lmultra.adapters.motec import (
    MockMotecReader,
    MotecReader,
    motec_reader,
)

EXPECTED_CHANNELS = {"Speed", "Throttle", "Brake", "Steering", "RPM", "Gear"}


def test_mock_reader_channels_names_and_lengths():
    reader = MockMotecReader(n_samples=200)
    data = reader.read("some_session.ld")

    names = {ch.name for ch in data.channels}
    assert names == EXPECTED_CHANNELS

    lengths = {len(ch.data) for ch in data.channels}
    assert lengths == {200}, "все каналы должны быть одинаковой длины"
    assert data.n_channels == len(EXPECTED_CHANNELS)


def test_mock_reader_is_deterministic():
    """Два вызова с одним seed -> идентичные данные."""
    a = MockMotecReader(n_samples=100, seed=42).read("x.ld")
    b = MockMotecReader(n_samples=100, seed=42).read("x.ld")
    for ca, cb in zip(a.channels, b.channels):
        assert ca.name == cb.name
        assert ca.data == cb.data
    assert a.n_samples == b.n_samples == 100


def test_mock_reader_different_seed_differs():
    a = MockMotecReader(n_samples=100, seed=1).read("x.ld")
    b = MockMotecReader(n_samples=100, seed=2).read("x.ld")
    ch_a = a.channel("Speed")
    ch_b = b.channel("Speed")
    assert ch_a is not None and ch_b is not None
    assert ch_a.data != ch_b.data


def test_ldx_extension_supported():
    """.ldx — легкая вариация .ld: detect_format определяет по расширению."""
    reader = MotecReader()
    assert reader.detect_format("session.ld") == "ld"
    assert reader.detect_format("session.ldx") == "ldx"
    assert reader.detect_format("session.LDX") == "ldx"
    # Неклонское расширение не ломает определение (best-effort -> ld).
    assert reader.detect_format("session.dat") == "ld"


def test_factory_returns_reader():
    assert isinstance(motec_reader(mock=True), MockMotecReader)
    assert isinstance(motec_reader(), MotecReader)
    assert isinstance(motec_reader(path="x.ldx"), MotecReader)
