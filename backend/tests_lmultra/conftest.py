"""Общие фикстуры pytest для LMUltra.

Добавляет корень проекта в sys.path, чтобы пакет lmultra
импортировался из любого cwd.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Корень проекта (папка, содержащая пакет lmultra).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest

from lmultra.adapters.shared_memory import MockLiveTelemetryReader
from lmultra.synthetic.generator import (
    generate_lap_telemetry,
    generate_synthetic_svm,
)


@pytest.fixture
def sample_setup():
    """Синтетический SetupFile (детерминированный, seed=42 по умолчанию)."""
    return generate_synthetic_svm()


@pytest.fixture
def sample_telemetry():
    """Синтетическая канальная телеметрия одного круга."""
    return generate_lap_telemetry()


@pytest.fixture
def mock_live_reader():
    """Mock live-ридер shared memory (детерминированный)."""
    return MockLiveTelemetryReader()
