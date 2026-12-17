"""Crash-safe JSONL-логгер live-сессии (Phase 7).

``LiveSessionLogger`` — минимальный логгер для оффлайн-разбора live-
заездов: каждая строка файла — отдельный JSON-объект (JSON Lines).
Только stdlib (json / time / datetime / threading / os / pathlib).

Формат строк:
  - заголовок сессии (только если передан ``meta``):
    ``{"type":"session","ts":<epoch>,"started":<ISO local>,**meta}``;
  - тик кадра: ``{"type":"tick","n":<tick_index>,"ts":<epoch>,
    "state":{...12 полей OverlayState...},"sample":{...}|null,
    "error":null|строка}`` — в ``sample`` только ключевые поля
    телеметрии (time, speed, rpm, gear, throttle, brake, steering,
    yaw_rate, lateral_accel, longitudinal_accel); ``None`` -> JSON null;
  - произвольное событие: ``{"type":"event","kind":kind,"ts":...,**fields}``.

Crash-safe: ЛЮБАЯ ошибка записи лога НЕ роняет live-цикл — логгер ловит
``OSError`` (а также любые прочие исключения сериализации/записи), один
раз печатает предупреждение в stderr и дальше молчит (файл может быть
недоступен — сессия всё равно идёт). Потокобезопасность: write+flush под
``threading.Lock`` (tick-поток + HTTP-поток могут писать параллельно).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from lmultra.live_overlay import OverlayState
from lmultra.models import TelemetrySample

# Ключевые поля TelemetrySample, попадающие в лог тика (полный список
# полей телеметрии в JSONL раздувает лог; здесь — только ключевые).
_SAMPLE_KEYS = (
    "time",
    "speed",
    "rpm",
    "gear",
    "throttle",
    "brake",
    "steering",
    "yaw_rate",
    "lateral_accel",
    "longitudinal_accel",
)

# 12 полей OverlayState (контракт live_overlay, Phase 5c).
_STATE_FIELDS = (
    "lap_number",
    "sector",
    "current_lap_time",
    "current_sector_time",
    "last_lap_time",
    "best_lap_time",
    "gap_last_lap",
    "gap_current_sector",
    "in_pits",
    "on_track",
    "hint_text",
    "hint_level",
)


def _sample_to_dict(sample: Optional[TelemetrySample]) -> Optional[dict]:
    """TelemetrySample -> dict ключевых полей (None как null); None -> None."""
    if sample is None:
        return None
    return {key: getattr(sample, key, None) for key in _SAMPLE_KEYS}


def _state_to_dict(state: OverlayState) -> dict:
    """OverlayState -> dict всех 12 полей (для JSONL)."""
    return {key: getattr(state, key, None) for key in _STATE_FIELDS}


class LiveSessionLogger:
    """JSONL-логгер live-сессии; ошибки записи НЕ роняют live-цикл.

    ``path`` — путь к файлу лога; родительские каталоги создаются
    автоматически. Файл открывается utf-8 в режиме append с line
    buffering (каждая строка — сразу на диск). Если передан ``meta``
    (dict), в начало файла пишется строка-заголовок сессии с полями
    ``type="session"``, ``ts`` (epoch) и ``started`` (ISO-время
    локального времени) плюс все поля ``meta``.

    Публичный API:
      - ``log_tick(tick_index, state, sample=None, error=None)`` —
        строка тика кадра оверлея;
      - ``log_event(kind, **fields)`` — произвольное событие;
      - ``close()`` — закрыть файл (идемпотентно);
      - контекстный менеджер ``with ... as log:``.

    Деградация: при любой ошибке записи (OSError и прочие) логгер один
    раз печатает предупреждение в stderr и продолжает работать «вхолостую»
    (без повторного спама) — live-цикл не падает из-за логов.
    """

    def __init__(self, path: str | os.PathLike, *, meta: Optional[dict] = None) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._broken = False  # True после ошибки записи (логгер «вхолостую»)
        self._warned = False  # предупреждение в stderr напечатано один раз
        self._fh = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self._path, "a", encoding="utf-8", buffering=1)
        except OSError:
            self._fh = None
            self._broken = True
            self._warn_once()
            return
        if meta:
            header = {
                "type": "session",
                "ts": time.time(),
                "started": datetime.now().isoformat(),
                **meta,
            }
            self._write_line(header)

    # ── публичный API ──────────────────────────────────────────────────────

    def log_tick(
        self,
        tick_index: int,
        state: OverlayState,
        sample: Optional[TelemetrySample] = None,
        error: Optional[str] = None,
    ) -> None:
        """Записать тик кадра: n, ts, state (12 полей), sample, error.

        ``sample=None`` -> ``"sample":null``; ``error=None`` ->
        ``"error":null``. Ошибки записи глотаются (см. docstring класса).
        """
        self._write_line(
            {
                "type": "tick",
                "n": tick_index,
                "ts": time.time(),
                "state": _state_to_dict(state),
                "sample": _sample_to_dict(sample),
                "error": error,
            }
        )

    def log_event(self, kind: str, **fields) -> None:
        """Записать событие ``{"type":"event","kind":kind,"ts":...,**fields}``."""
        self._write_line({"type": "event", "kind": kind, "ts": time.time(), **fields})

    def close(self) -> None:
        """Закрыть файл лога (идемпотентно; ошибки глотаются)."""
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                except OSError:
                    pass
                finally:
                    self._fh = None

    # ── контекстный менеджер ───────────────────────────────────────────────

    def __enter__(self) -> "LiveSessionLogger":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False  # исключения не глотаем

    # ── внутреннее ─────────────────────────────────────────────────────────

    def _write_line(self, obj: dict) -> None:
        """Одна строка JSON под lock;flush после каждой строки.

        Любая ошибка (в т.ч. OSError при записи в битый/закрытый файл)
        НЕ пробрасывается: одно предупреждение в stderr, дальше тишина.
        """
        with self._lock:
            if self._fh is None:
                return  # логгер уже «сломан»/закрыт — молча пропускаем
            try:
                self._fh.write(
                    json.dumps(obj, ensure_ascii=False, default=str) + "\n"
                )
                self._fh.flush()
            except (OSError, ValueError, TypeError):
                self._broken = True
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
                self._warn_once()

    def _warn_once(self) -> None:
        """Одно предупреждение в stderr за всё время (без спама на тик)."""
        if self._warned:
            return
        self._warned = True
        try:
            print(
                f"[lmultra] live log unavailable ({self._path}); "
                f"session continues without logging",
                file=sys.stderr,
            )
        except Exception:  # noqa: BLE001 — stderr тоже может быть бит
            pass


__all__ = ["LiveSessionLogger"]