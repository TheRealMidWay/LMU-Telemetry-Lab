"""Синтетические данные LMUltra (детерминированные)."""

from lmultra.synthetic.generator import (
    generate_corner_telemetry,
    generate_lap_telemetry,
    generate_synthetic_duckdb,
    generate_synthetic_svm,
)

__all__ = [
    "generate_corner_telemetry",
    "generate_lap_telemetry",
    "generate_synthetic_duckdb",
    "generate_synthetic_svm",
]
