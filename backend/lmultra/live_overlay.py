"""Состояние оверлея live-отображения (Phase 5c).

ЧИСТЫЙ КОД, БЕЗ ГРАФИКИ: ``OverlayState`` — снимок данных для одного
кадра оверлея (круг/сектор/времена/gap-ы + короткая подсказка на
русском), ``build_overlay_state`` — ЧИСТАЯ функция (только чтение
аргумента, без побочных эффектов), преобразующая ``LiveTiming``
(Phase 5b) в ``OverlayState``. Графический рендер оверлея — отдельный
шаг (Phase 5d). Только stdlib; никакого глобального состояния.

Поля OverlayState (ВСЕ с дефолтами — обратная совместимость
конструктора OverlayState()):
  lap_number, sector, current_lap_time, current_sector_time,
  last_lap_time, best_lap_time, gap_last_lap, gap_current_sector,
  in_pits, on_track, hint_text, hint_level
  (допустимые hint_level: "good" | "info" | "warn").

Правила hint_text (короткая строка на РУССКОМ, 2 знака после запятой,
знак явно + / -):
  - not on_track -> "Нет данных телеметрии" (hint_level="info");
  - in_pits -> "Пит-лейн" (hint_level="info");
  - иначе если gap_current_sector не None И sector 2/3:
    f"S{sector-1}: {gap:+.2f} с" — дельта на ПОСЛЕДНЕМ СПЛИТЕ
    (Phase 10, трекер live_splits): в секторе 2 висит дельта S1,
    в секторе 3 — накопленная S1+S2;
  - иначе если gap_last_lap не None: f"Круг: {gap:+.2f} с";
  - иначе если gap_current_sector не None (sector == 1 — прямой вызов/
    старые тесты): f"S1: {gap:+.2f} с";
  - иначе "Сектор {sector}" (sector 1..3), иначе пустая строка "".

Правила hint_level (по gap, который ИСПОЛЬЗОВАН в hint_text — текущий
сектор или круг):
  - gap <= HINT_GOOD_DELTA -> "good";
  - gap > HINT_WARN_DELTA -> "warn";
  - иначе "info".
Случаи без gap (нет телеметрии / пит-лейн / только номер сектора) ->
hint_level="info". Пороги — константы вверху модуля.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from lmultra.live_timing import LiveTiming

# Пороги hint_level для gap (секунды): быстрее/равно HINT_GOOD_DELTA —
# "good"; медленнее чем на HINT_WARN_DELTA и больше — "warn"; между —
# "info".
HINT_GOOD_DELTA = -0.05
HINT_WARN_DELTA = 0.30


@dataclass
class OverlayState:
    """Снимок одного кадра live-оверлея.

    Все поля с дефолтами (любой конструктор OverlayState() обратно
    совместим). None в числовых полях означает «данных нет» (не
    выдумываем значения). hint_level ∈ {"good", "info", "warn"}.
    """

    lap_number: int = 0
    sector: int = 0
    current_lap_time: Optional[float] = None
    current_sector_time: Optional[float] = None
    last_lap_time: Optional[float] = None
    best_lap_time: Optional[float] = None
    gap_last_lap: Optional[float] = None
    gap_current_sector: Optional[float] = None
    in_pits: bool = False
    on_track: bool = False
    hint_text: str = ""
    hint_level: str = "info"


def _hint_level(gap: float) -> str:
    """hint_level по gap, использованному в hint_text.

    <= HINT_GOOD_DELTA -> "good"; > HINT_WARN_DELTA -> "warn";
    иначе "info" (пороги — константы модуля).
    """
    if gap <= HINT_GOOD_DELTA:
        return "good"
    if gap > HINT_WARN_DELTA:
        return "warn"
    return "info"


def build_overlay_state(timing: LiveTiming) -> OverlayState:
    """LiveTiming -> OverlayState. ЧИСТАЯ функция (только чтение arg).

    Прокидывает lap_number/sector/времена/gap-ы/in_pits/on_track как
    есть (LiveTiming.lap_number=None деградирует в 0: OverlayState
    .lap_number — int, не Optional), и строит короткую русскую
    подсказку hint_text/hint_level по правилам модульного docstring:
    приоритет — доступность телеметрии, пит-лейн, дельта последнего
    сплита для sector 2/3 (метка S{sector-1}, Phase 10), gap круга,
    дельта S1 (sector == 1), номер сектора.
    """
    state = OverlayState(
        lap_number=0 if timing.lap_number is None else timing.lap_number,
        sector=timing.sector,
        current_lap_time=timing.current_lap_time,
        current_sector_time=timing.current_sector_time,
        last_lap_time=timing.last_lap_time,
        best_lap_time=timing.best_lap_time,
        gap_last_lap=timing.gap_last_lap,
        gap_current_sector=timing.gap_current_sector,
        in_pits=timing.in_pits,
        on_track=timing.on_track,
    )
    if not timing.on_track:
        state.hint_text = "Нет данных телеметрии"
        state.hint_level = "info"
    elif timing.in_pits:
        state.hint_text = "Пит-лейн"
        state.hint_level = "info"
    elif (timing.gap_current_sector is not None
            and timing.sector in (2, 3)):
        # Phase 10: дельта на ПОСЛЕДНЕМ СПЛИТЕ — в секторе 2 висит
        # дельта S1, в секторе 3 — накопленная S1+S2 (метка S{sector-1}).
        state.hint_text = (
            f"S{timing.sector - 1}: {timing.gap_current_sector:+.2f} с"
        )
        state.hint_level = _hint_level(timing.gap_current_sector)
    elif timing.gap_last_lap is not None:
        state.hint_text = f"Круг: {timing.gap_last_lap:+.2f} с"
        state.hint_level = _hint_level(timing.gap_last_lap)
    elif timing.gap_current_sector is not None:
        # sector == 1 (или прямой вызов с sector 0): дельта S1-сплита.
        state.hint_text = f"S1: {timing.gap_current_sector:+.2f} с"
        state.hint_level = _hint_level(timing.gap_current_sector)
    elif timing.sector in (1, 2, 3):
        state.hint_text = f"Сектор {timing.sector}"
        state.hint_level = "info"
    else:
        # sector 0 (неизвестен) и нет gap-ов — пустая подсказка
        # (деградация, не выдумываем текст).
        state.hint_text = ""
        state.hint_level = "info"
    return state


__all__ = [
    "OverlayState",
    "build_overlay_state",
    "HINT_GOOD_DELTA",
    "HINT_WARN_DELTA",
]
