"""Адаптеры ввода LMUltra.

Четыре источника данных, все с паттерном «интерфейс + ленивая реальная
библиотека + mock-fallback для тестов»:

- svm            — текстовые .svm сетапы (парсер/генератор, stdlib);
- motec          — логи MoTeC .ld/.ldx (шов к gotzl/ldparser + mock);
- shared_memory  — live-телеметрия через shared memory
                   (вендоренный pyRfactor2SharedMemory + mock, Phase 5a);
- duckdb         — нативная запись LMU .duckdb (шов к duckdb + mock),
                   с version-awareness (detect_version).
"""

from lmultra.adapters.duckdb import (
    DuckDBReader,
    MockDuckDBReader,
    duckdb_reader,
)
from lmultra.adapters.motec import (
    MockMotecReader,
    MotecReader,
    motec_reader,
)
from lmultra.adapters.shared_memory import (
    LiveTelemetryReader,
    MockLiveTelemetryReader,
    live_reader,
)
from lmultra.adapters.svm import (
    generate_svm,
    get_param,
    load_svm,
    parse_svm,
    save_svm,
    set_param,
)

# Phase 5a: реэкспорт модели скоринга live-адаптера (определена в models.py)
from lmultra.models import LiveScoring

__all__ = [
    "DuckDBReader",
    "MockDuckDBReader",
    "duckdb_reader",
    "MockMotecReader",
    "MotecReader",
    "motec_reader",
    "LiveTelemetryReader",
    "MockLiveTelemetryReader",
    "live_reader",
    "LiveScoring",
    "generate_svm",
    "get_param",
    "load_svm",
    "parse_svm",
    "save_svm",
    "set_param",
]
