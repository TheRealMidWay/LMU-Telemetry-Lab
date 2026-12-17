"""Live-цикл и HTTP-сервер оверлея (Phase 5e).

Три публичные части:

1. ``run_live_overlay(...)`` — блокирующий live-цикл: на каждом шаге
   ``LiveCoachEngine.tick()`` (Phase 5c) получает состояние кадра
   оверлея и, если задан ``output_path``, пишет HTML-кадр через
   ``write_overlay`` (Phase 5d). Пауза между тиками — ``rate_hz``;
   остановка по ``max_ticks`` либо по ``KeyboardInterrupt``
   (перехватывается, НЕ разваливается). Возвращает число выполненных
   тиков. Родительские каталоги ``output_path`` должен создать
   потребитель (контракт ``write_overlay``, Phase 5d).
2. ``OverlayRequestHandler`` — ``http.server.BaseHTTPRequestHandler``:
   ``do_GET`` делает один ``engine.tick()`` и отдаёт HTML-документ
   ``render_overlay`` с заголовками ``Content-Type: text/html;
   charset=utf-8`` и ``Cache-Control: no-cache``; ``log_message``
   заглушён (тихо, без спама по каждому запросу).
3. ``serve_overlay(engine, host, port, title)`` — поднимает
   ``ThreadingHTTPServer`` на (host, port) с обработчиком выше
   (engine/title передаются через атрибуты сервера), запускает
   ``serve_forever`` в daemon-потоке и ВОЗВРАЩАЕТ сервер (потребитель
   может вызвать ``server.shutdown()`` / ``server.server_close()``).
   При ``OSError`` (например, порт занят) печатает понятное сообщение
   в stderr и возвращает ``None`` — задокументированное решение:
   вызывающий не обязан ловить исключение, но обязан проверить None.

Phase 7 (автономный оверлей + лог сессии): ``serve_overlay`` дополнительно
принимает ``tick_rate_hz`` / ``refresh_s`` / ``logger``: при заданном
``tick_rate_hz`` поднимается daemon-поток ``lmu-overlay-ticker`` (кадры
производятся САМ, без GET-запросов; HTTP отдаёт ``OverlayStateHolder``
с meta refresh при ``refresh_s > 0``), а ``logger`` (``LiveSessionLogger``,
JSONL) пишет каждый тик. ``stop_overlay(server)`` останавливает тикер и
сервер целиком. ``run_live_overlay`` принимает ``log_path`` (JSONL-лог
сессии) и ``refresh_s`` (meta refresh в HTML-файле).

Phase 8 (оконный хост): ``OverlayRequestHandler.do_GET`` проверяет URL
запроса: если в нём есть ``window=1`` (CLI-режим ``--window`` открывает
``http://127.0.0.1:PORT/?window=1`` в окне Edge --app), оверлей
рендерится с ``opaque_bg=True`` (плотный фон вместо transparent).
Meta refresh перезагружает страницу с тем же query, поэтому стиль
сохраняется при авто-обновлении.

Плюс хелпер ``make_live_reader(mock=False)`` — фабрика ридера с
деградацией: при ``mock=True`` сразу ``MockLiveTelemetryReader``;
иначе пробуется реальный ``live_reader(mock=False)`` (shared memory,
Phase 5a), а при падении создания или ``available()`` -> False —
деградация на ``MockLiveTelemetryReader`` (live-цикл не падает из-за
отсутствия LMU). Только stdlib; всё тестируемо без реальной LMU.
"""

from __future__ import annotations

import http.server
import sys
import threading
import time
from typing import Optional, Union

from lmultra.adapters.shared_memory import (
    LiveTelemetryReader,
    MockLiveTelemetryReader,
    live_reader,
)
from lmultra.live_engine import LiveCoachEngine, LiveReader
from lmultra.live_log import LiveSessionLogger
from lmultra.live_overlay import OverlayState
from lmultra.overlay_render import render_overlay, write_overlay

# Заголовок по умолчанию для HTML-оверлея (конвенция Phase 5d).
DEFAULT_TITLE = "LMUltra"


def make_live_reader(mock: bool = False) -> Union[LiveTelemetryReader, MockLiveTelemetryReader]:
    """Фабрика live-ридера С деградацией (решение задокументировано).

    ``mock=True`` -> ``MockLiveTelemetryReader`` (тесты/демо).
    ``mock=False`` -> пробуется реальный ``live_reader(mock=False)``
    (shared memory, Phase 5a); если создание бросает исключение или
    ``available()`` возвращает False (LMU не запущена / нет shm) —
    деградация на ``MockLiveTelemetryReader``. Live-цикл не падает
    из-за отсутствия LMU.
    """
    if mock:
        return MockLiveTelemetryReader()
    try:
        reader = live_reader(mock=False)
        if reader.available():
            return reader
    except Exception:  # noqa: BLE001 — любое падение создания -> Mock
        pass
    return MockLiveTelemetryReader()


def run_live_overlay(
    reader: Optional[LiveReader] = None,
    output_path: Optional[str] = None,
    rate_hz: float = 20.0,
    max_ticks: Optional[int] = None,
    title: str = DEFAULT_TITLE,
    *,
    log_path: Optional[str] = None,
    refresh_s: Optional[float] = None,
) -> int:
    """Блокирующий live-цикл оверлея; возвращает число выполненных тиков.

    Цикл: ``state = engine.tick()`` (engine = ``LiveCoachEngine(reader)``);
    если ``output_path`` задан — ``write_overlay(output_path, state,
    title, auto_refresh_s=refresh_s)`` (HTML-кадр в файл utf-8); пауза
    ``1.0 / rate_hz`` между тиками. Остановка: ``max_ticks`` выполненных
    тиков (если не None) ЛИБО ``KeyboardInterrupt`` (Ctrl+C) —
    перехватывается мягко, цикл НЕ разваливается. При ``reader=None``
    ридер берётся через ``make_live_reader(mock=False)`` (реальный
    shared memory с деградацией на Mock). ``rate_hz <= 0`` деградирует
    в «без паузы» (интервал 0), не выдумывая частоту.

    Phase 7: если ``log_path`` задан — создаётся ``LiveSessionLogger``
    (JSONL) с meta-заголовком сессии (reader/mock/rate_hz/title/
    max_samples), на каждом тике пишется строка
    ``log_tick(tick_n, state, engine.last_sample, engine.last_error)``;
    логгер закрывается в ``finally`` (даже при KeyboardInterrupt).
    ``refresh_s`` прокидывается в write_overlay как auto_refresh_s
    (meta refresh в HTML-файле при значении > 0).
    """
    if reader is None:
        reader = make_live_reader(mock=False)
    engine = LiveCoachEngine(reader)
    interval = 1.0 / rate_hz if rate_hz > 0 else 0.0
    ticks = 0
    logger: Optional[LiveSessionLogger] = None
    if log_path is not None:
        logger = LiveSessionLogger(
            log_path,
            meta={
                "reader": type(reader).__name__,
                "mock": isinstance(reader, MockLiveTelemetryReader),
                "rate_hz": rate_hz,
                "title": title,
                "max_samples": max_ticks,
            },
        )
    try:
        while max_ticks is None or ticks < max_ticks:
            state = engine.tick()
            ticks += 1
            if output_path is not None:
                write_overlay(
                    output_path, state, title, auto_refresh_s=refresh_s
                )
            if logger is not None:
                logger.log_tick(
                    ticks, state, engine.last_sample, engine.last_error
                )
            if max_ticks is not None and ticks >= max_ticks:
                break
            if interval > 0:
                time.sleep(interval)
    except KeyboardInterrupt:
        pass  # Ctrl+C — штатная остановка live-цикла, не ошибка
    finally:
        if logger is not None:
            logger.close()
    return ticks


class OverlayStateHolder:
    """Потокобезопасный держатель последнего состояния оверлея (Phase 7).

    Фоновый тикер-поток вызывает ``set(state)`` на каждом тике; HTTP-
    обработчик читает ``get()`` — между потоками нет общих мутаций
    (доступ под ``threading.Lock``). По умолчанию — пустой
    ``OverlayState()``.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = OverlayState()

    def set(self, state: OverlayState) -> None:
        """Записать состояние кадра (вызывается тикер-потоком)."""
        with self._lock:
            self._state = state

    def get(self) -> OverlayState:
        """Получить последнее состояние кадра (вызывается HTTP-потоком)."""
        with self._lock:
            return self._state


class OverlayRequestHandler(http.server.BaseHTTPRequestHandler):
    """HTTP-обработчик оверлея.

    Два режима (определяется атрибутом ``server.holder``):
      - legacy (``tick_rate_hz is None``): один GET = один
        ``engine.tick()`` (поведение Phase 5e не изменено);
      - фоновый тикер (``tick_rate_hz`` задан): ``do_GET`` НЕ вызывает
        tick, а отдаёт ``holder.get()`` (кадры производит фоновый
        daemon-поток ``lmu-overlay-ticker``) и рендерит с
        ``auto_refresh_s=server.refresh_s`` (meta refresh, если задан).

    ``engine``/``title``/``holder``/``refresh_s`` читаются из атрибутов
    сервера (их выставляет ``serve_overlay``). При отсутствии атрибутов
    деградация мягкая: пустой ``OverlayState()`` и заголовок по
    умолчанию. Тело ответа — HTML-документ ``render_overlay`` (Phase 8:
    при ``window=1`` в URL — ``opaque_bg=True``);
    заголовки ``Content-Type: text/html; charset=utf-8``,
    ``Cache-Control: no-cache`` (browser source OBS всегда получает
    свежий кадр), ``Content-Length``. ``log_message`` — заглушка
    (тихо): live-сервер не спамит stderr по каждому запросу.
    """

    # HTTP/1.0: простая семантика «ответили — закрыли», без keep-alive;
    # статус-линия и заголовки стандартны для BaseHTTPRequestHandler.
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:  # noqa: N802 — контракт BaseHTTPRequestHandler
        holder = getattr(self.server, "holder", None)
        if holder is not None:
            # Режим фонового тикера: кадр уже лежит в holder.
            state = holder.get()
        else:
            engine = getattr(self.server, "engine", None)
            if engine is not None:
                try:
                    state = engine.tick()
                except Exception:  # noqa: BLE001 — кадр всё равно отдаём
                    state = OverlayState()
            else:
                state = OverlayState()
        title = getattr(self.server, "title", DEFAULT_TITLE)
        refresh_s = getattr(self.server, "refresh_s", None)
        # Phase 8 (оконный хост): при window=1 в URL — плотный фон
        # (окно Edge --app поверх игры красит собственный фон). Meta
        # refresh перезагружает страницу с тем же query, стиль
        # сохраняется при авто-обновлении.
        opaque_bg = "window=1" in (self.path or "")
        body = render_overlay(
            state, title, auto_refresh_s=refresh_s, opaque_bg=opaque_bg
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        """Тихая заглушка: не печатать лог по каждому GET-запросу."""


def serve_overlay(
    engine: LiveCoachEngine,
    host: str = "127.0.0.1",
    port: int = 8081,
    title: str = DEFAULT_TITLE,
    *,
    tick_rate_hz: Optional[float] = None,
    refresh_s: Optional[float] = None,
    logger: Optional[LiveSessionLogger] = None,
) -> Optional[http.server.ThreadingHTTPServer]:
    """Поднять HTTP-сервер оверлея в daemon-потоке; вернуть сервер или None.

    Создаёт ``ThreadingHTTPServer((host, port), OverlayRequestHandler)``;
    ``engine`` и ``title`` выставляются атрибутами сервера (их читает
    обработчик в ``do_GET``); ``serve_forever`` запускается в daemon-потоке
    (поток НЕ удерживает процесс при завершении). ВОЗВРАЩАЕТ объект
    сервера — потребитель ответственен за остановку (``stop_overlay``
    либо ``server.shutdown()`` + ``server.server_close()``).

    Phase 7 (автономный оверлей): если задан ``tick_rate_hz`` (> 0),
    поднимается дополнительный daemon-поток ``lmu-overlay-ticker``:
    цикл ``state = engine.tick()`` с периодом ``1/tick_rate_hz``
    (ожидание через ``stop_event.wait(interval)`` — остановка без
    залипания), каждый тик пишет состояние в ``holder``
    (``OverlayStateHolder``, привязан к серверу как ``server.holder``)
    и, если задан ``logger``, дублирует тик в JSONL-лог
    (``logger.log_tick(tick_n, state, engine.last_sample,
    engine.last_error)``). В этом режиме ``do_GET`` НЕ вызывает tick, а
    отдаёт ``holder.get()`` с ``auto_refresh_s=refresh_s`` (meta
    refresh страницы). При ``tick_rate_hz is None`` — СТАРОЕ поведение
    (1 GET = 1 tick, без meta refresh): старые потребители не сломаны.
    На сервере также выставляются ``refresh_s`` и
    ``_ticker_stop=threading.Event()`` (для ``stop_overlay``).

    Деградация при ``OSError`` (порт занят и т.п.): печатается понятное
    сообщение в stderr и возвращается ``None`` — вызывающий не обязан
    ловить исключение, но обязан проверить результат на None
    (задокументированное решение, Phase 5e).
    """
    try:
        server = http.server.ThreadingHTTPServer(
            (host, port), OverlayRequestHandler
        )
    except OSError as exc:
        print(
            f"[lmultra] cannot start overlay server on "
            f"{host}:{port}: {exc}",
            file=sys.stderr,
        )
        return None
    server.engine = engine  # type: ignore[attr-defined]
    server.title = title  # type: ignore[attr-defined]
    server.refresh_s = refresh_s  # type: ignore[attr-defined]
    server._ticker_stop = threading.Event()  # type: ignore[attr-defined]
    if tick_rate_hz is not None and tick_rate_hz > 0:
        # Режим фонового тикера: holder + daemon-поток кадров.
        holder = OverlayStateHolder()
        server.holder = holder  # type: ignore[attr-defined]

        def _ticker_loop() -> None:
            stop_event: threading.Event = server._ticker_stop  # type: ignore[attr-defined]
            interval = 1.0 / tick_rate_hz
            tick_n = 0
            while not stop_event.is_set():
                state = engine.tick()
                tick_n += 1
                holder.set(state)
                if logger is not None:
                    logger.log_tick(
                        tick_n, state, engine.last_sample, engine.last_error
                    )
                stop_event.wait(interval)

        thread = threading.Thread(
            target=_ticker_loop,
            name="lmu-overlay-ticker",
            daemon=True,
        )
        thread.start()
        server._ticker_thread = thread  # type: ignore[attr-defined]
    thread = threading.Thread(
        target=server.serve_forever,
        name="lmu-overlay-http",
        daemon=True,
    )
    thread.start()
    return server


def stop_overlay(server: Optional[http.server.ThreadingHTTPServer]) -> None:
    """Остановить сервер оверлея ЦЕЛИКОМ (Phase 7).

    Сначала сигнал фоновому тикеру (``server._ticker_stop.set()``, если
    атрибут есть — в legacy-режиме его роль играет Event, созданный в
    ``serve_overlay`` всегда), затем ``server.shutdown()`` +
    ``server.server_close()``. None-сервер (порт был занят) — тихий
    no-op. Идемпотентность не гарантируется: вызывать один раз.
    """
    if server is None:
        return
    stop_event = getattr(server, "_ticker_stop", None)
    if stop_event is not None:
        stop_event.set()
    server.shutdown()
    server.server_close()


__all__ = [
    "DEFAULT_TITLE",
    "make_live_reader",
    "run_live_overlay",
    "OverlayRequestHandler",
    "OverlayStateHolder",
    "serve_overlay",
    "stop_overlay",
]