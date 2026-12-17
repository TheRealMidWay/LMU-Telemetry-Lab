"""Live-движок коуча (Phase 5c).

``LiveCoachEngine`` — live-цикл БЕЗ графики: на каждом ``tick()``
читает отсчёт телеметрии и скоринг из ридера (адаптер Phase 5a),
накапливает отсчёты в ``RollingTelemetryBuffer`` (Phase 5b),
вычисляет ``LiveTiming`` (Phase 5b), прогоняет его через трекер
сплитов ``LiveSplitsTracker`` (Phase 10: реальное время текущего
сектора, реальный таймер круга и дельта к лучшему на сплитах) и
строит состояние кадра оверлея ``OverlayState`` (Phase 5c). ЧИСТЫЙ
КОД: класс без глобального состояния, только stdlib. Графический
рендер оверлея — отдельный шаг (Phase 5d).

Graceful-деградация: при любом исключении чтения / отсутствии shared
memory ``tick()`` НЕ падает, а возвращает резервное состояние
``OverlayState(on_track=False, hint_text="Нет данных телеметрии",
hint_level="info")``.
"""

from __future__ import annotations

import dataclasses
import time
from typing import Iterator, Protocol

from lmultra.live_buffer import RollingTelemetryBuffer
from lmultra.live_overlay import OverlayState, build_overlay_state
from lmultra.live_splits import LiveSplitsTracker
from lmultra.live_timing import compute_live_timing
from lmultra.models import LiveScoring, TelemetrySample


class LiveReader(Protocol):
    """Контракт live-ридера (адаптер Phase 5a, duck-typing).

    Любой объект с ``read_sample()`` / ``read_scoring()`` — например
    LiveTelemetryReader или MockLiveTelemetryReader. Реализация НЕ
    бросает при отсутствии shared memory (пустые dataclass'ы), но
    движок всё равно страхован try/except на случай кастомных ридеров.
    """

    def read_sample(self) -> TelemetrySample: ...

    def read_scoring(self) -> LiveScoring: ...


class LiveCoachEngine:
    """Live-движок: tick = read -> buffer -> timing -> splits -> overlay.

    ``reader`` — объект-ридер live-телеметрии (контракт LiveReader);
    ``max_samples`` — ёмкость кольцевого буфера отсчётов (по умолчанию
    1500 ≈ 30 с при 50 Гц; конвенция RollingTelemetryBuffer, Phase 5b).

    Публичный API:
      - ``tick() -> OverlayState`` — один цикл движка (ОБЯЗАТЕЛЬНЫЙ);
      - ``buffer`` — свойство: RollingTelemetryBuffer отсчётов;
      - ``last_sample`` — свойство: последний успешный TelemetrySample
        или None (Phase 7);
      - ``last_error`` — свойство: строка последней ошибки тика
        ("{TypeName}: {exc}") или None (Phase 7);
      - ``splits`` — свойство: трекер сплитов LiveSplitsTracker
        (Phase 10, только чтение — диагностика/лог);
      - ``reset()`` — очистить буфер И сбросить трекер сплитов
        (окно сбрасывается, ёмкость сохраняется);
      - ``run(interval_s=0.05)`` — генератор OverlayState: по одному
        кадру на tick с паузой interval_s (бесконечный; опциональное
        удобство для цикла отображения, tick() — основной контракт).
    """

    def __init__(self, reader: LiveReader, max_samples: int = 1500) -> None:
        self._reader = reader
        self._buffer = RollingTelemetryBuffer(max_samples)
        # Phase 10: трекер сплитов (реальное время текущего сектора,
        # реальный таймер круга и дельта к лучшему по переходам sector
        # и точному времени sample.time).
        self._splits = LiveSplitsTracker()
        # Phase 7: диагностика последнего тика для лога/HTTP-оверлея.
        self._last_sample: TelemetrySample | None = None
        self._last_error: str | None = None

    @property
    def buffer(self) -> RollingTelemetryBuffer:
        """Кольцевой буфер live-отсчётов (Phase 5b), только чтение."""
        return self._buffer

    @property
    def last_sample(self) -> TelemetrySample | None:
        """Последний успешный отсчёт телеметрии (или None), только чтение."""
        return self._last_sample

    @property
    def last_error(self) -> str | None:
        """Строка последней ошибки тика ("{TypeName}: {exc}") или None.

        После успешного тика сбрасывается в None; после неудачного
        ``last_sample`` тоже обнуляется (данных нет).
        """
        return self._last_error

    @property
    def splits(self) -> LiveSplitsTracker:
        """Треккер сплитов (Phase 10), только чтение (диагностика/лог)."""
        return self._splits

    def tick(self) -> OverlayState:
        """Один цикл движка -> состояние кадра оверлея.

        read_sample() + read_scoring() -> append отсчёта в буфер ->
        compute_live_timing(scoring) -> LiveSplitsTracker.update
        (Phase 10: реальный таймер круга, реальное время текущего
        сектора и дельта к лучшему на последнем сплите перекрывают
        fallback-поля timing) -> build_overlay_state(timing).
        При любом исключении (включая отсутствие shared memory) —
        НЕ падает: возвращает резервный
        OverlayState(on_track=False, hint_text="Нет данных телеметрии",
        hint_level="info") и запоминает ошибку в ``last_error``.

        Phase 7: при успехе ``last_sample`` = прочитанный отсчёт,
        ``last_error`` = None; при исключении ``last_sample`` = None,
        ``last_error`` = "{TypeName}: {exc}".
        """
        try:
            sample = self._reader.read_sample()
            scoring = self._reader.read_scoring()
            self._buffer.append(sample)
            timing = compute_live_timing(scoring)
            # Phase 10: трекер сплитов — реальное время текущего
            # сектора, реальный таймер круга (session_time − lap_start,
            # а НЕ mTimeIntoLap) и дельта к лучшему на последнем
            # сплите (по переходам sector и точному sample.time).
            splits = self._splits.update(timing, sample.time)
            timing = dataclasses.replace(
                timing,
                current_lap_time=splits.current_lap_time,
                current_sector_time=splits.current_sector_time,
                gap_current_sector=splits.delta_to_best,
            )
            self._last_sample = sample
            self._last_error = None
            return build_overlay_state(timing)
        except Exception as exc:  # noqa: BLE001 — live-цикл не должен падать
            self._last_sample = None
            self._last_error = f"{type(exc).__name__}: {exc}"
            return OverlayState(
                on_track=False,
                hint_text="Нет данных телеметрии",
                hint_level="info",
            )

    def reset(self) -> None:
        """Очистить буфер отсчётов И сбросить трекер сплитов (Phase 10).

        Окно сбрасывается, ёмкость сохраняется; трекер сплитов
        переходит в исходное состояние (следующий тик — сид).
        """
        self._buffer.clear()
        self._splits.reset()

    def run(self, interval_s: float = 0.05) -> Iterator[OverlayState]:
        """Генератор состояний оверлея: по кадру на tick.

        Бесконечный генератор: каждый шаг — ``tick()`` с паузой
        ``interval_s`` секунд между кадрами. Потребитель (будущий
        рендер Phase 5d или тест) управляет циклом сам; ``tick()``
        остаётся основным контрактом.
        """
        while True:
            yield self.tick()
            time.sleep(interval_s)


__all__ = ["LiveCoachEngine", "LiveReader"]
