"""Тесты live_runner.py (Phase 5e).

Детерминированные: live-цикл и HTTP-сервер оверлея на
MockLiveTelemetryReader; БЕЗ реальной LMU. Покрыто:
run_live_overlay (файл + тики + деградация ридера + KeyboardInterrupt),
make_live_reader (fallback), OverlayRequestHandler/serve_overlay
(один GET через http.client на свободном порту, порт занят -> None),
CLI-подкоманда 'live' (file-mode и serve-mode с monkeypatch).
"""

from __future__ import annotations

import http.client
import json
import socket
import time

import pytest

import lmultra.cli as cli_mod
from lmultra.adapters.shared_memory import (
    LiveTelemetryReader,
    MockLiveTelemetryReader,
    live_reader,
)
from lmultra.live_engine import LiveCoachEngine
from lmultra.live_overlay import OverlayState
from lmultra.live_runner import (
    DEFAULT_TITLE,
    OverlayStateHolder,
    make_live_reader,
    run_live_overlay,
    serve_overlay,
    stop_overlay,
)
from lmultra.models import LiveScoring, TelemetrySample


class _KiReader:
    """Ридер, бросающий KeyboardInterrupt после N успешных тиков."""

    def __init__(self, fail_after: int = 2) -> None:
        self._n = 0
        self._fail_after = fail_after

    def available(self) -> bool:
        return True

    def read_sample(self) -> TelemetrySample:
        self._n += 1
        if self._n > self._fail_after:
            raise KeyboardInterrupt
        return TelemetrySample(time=0.02 * self._n, speed=120.0)

    def read_scoring(self) -> LiveScoring:
        return LiveScoring()


class _FakeServer:
    """Заглушка ThreadingHTTPServer для CLI-теста serve-mode."""

    def __init__(self) -> None:
        self.shutdown_called = False
        self.closed = False

    def shutdown(self) -> None:
        self.shutdown_called = True

    def server_close(self) -> None:
        self.closed = True


class _CountingReader:
    """Ридер со счётчиком вызовов read_sample (тест фонового тикера)."""

    def __init__(self) -> None:
        self.count = 0

    def available(self) -> bool:
        return True

    def read_sample(self) -> TelemetrySample:
        self.count += 1
        return TelemetrySample(time=0.02 * self.count, speed=100.0 + self.count)

    def read_scoring(self) -> LiveScoring:
        return LiveScoring()


def _wait_until(predicate, timeout: float = 2.0, poll: float = 0.02) -> bool:
    """Поллинг predicate() до timeout (для асинхронного тикера)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll)
    return predicate()


# --------------------------------------------------------------------------
# run_live_overlay
# --------------------------------------------------------------------------


def test_run_live_overlay_mock_writes_file(tmp_path):
    """Mock-ридер + max_ticks=3 -> возврат 3, HTML-файл с оверлеем."""
    out = tmp_path / "overlay.html"
    ticks = run_live_overlay(
        reader=MockLiveTelemetryReader(),
        output_path=str(out),
        rate_hz=1000.0,  # паузы ~1 мс, тест быстрый
        max_ticks=3,
    )
    assert ticks == 3
    assert out.exists()
    html = out.read_text(encoding="utf-8")
    assert DEFAULT_TITLE in html
    assert "<!DOCTYPE html>" in html
    assert 'class="lmu-overlay"' in html


def test_run_live_overlay_no_output_path(tmp_path):
    """output_path=None -> тики без записи файла, без исключения."""
    ticks = run_live_overlay(
        reader=MockLiveTelemetryReader(),
        output_path=None,
        rate_hz=1000.0,
        max_ticks=2,
    )
    assert ticks == 2
    assert list(tmp_path.iterdir()) == []


def test_run_live_overlay_reader_factory_failure_degrades(monkeypatch):
    """live_reader() падает при создании -> деградация на Mock, цикл жив."""

    def _boom(mock: bool = False) -> LiveTelemetryReader:
        raise RuntimeError("shared memory недоступна")

    monkeypatch.setattr("lmultra.live_runner.live_reader", _boom)
    ticks = run_live_overlay(
        reader=None,  # форсировать путь фабрики
        output_path=None,
        rate_hz=1000.0,
        max_ticks=2,
    )
    assert ticks == 2  # не упало, вернул max_ticks


def test_run_live_overlay_keyboard_interrupt_graceful():
    """KeyboardInterrupt на тике -> мягкий возврат числа выполненных тиков."""
    ticks = run_live_overlay(
        reader=_KiReader(fail_after=2),
        output_path=None,
        rate_hz=1000.0,
        max_ticks=None,  # стоп только по KeyboardInterrupt
    )
    assert ticks == 2  # 2 успешных тика, 3-й прерван и перехвачен


def test_run_live_overlay_zero_rate_no_sleep():
    """rate_hz <= 0 -> интервал 0 (без паузы), цикл всё равно работает."""
    ticks = run_live_overlay(
        reader=MockLiveTelemetryReader(),
        output_path=None,
        rate_hz=0.0,
        max_ticks=2,
    )
    assert ticks == 2


# --------------------------------------------------------------------------
# make_live_reader (деградация)
# --------------------------------------------------------------------------


def test_make_live_reader_mock_true():
    assert isinstance(make_live_reader(mock=True), MockLiveTelemetryReader)


def test_make_live_reader_factory_raises_falls_back(monkeypatch):
    def _boom(mock: bool = False) -> LiveTelemetryReader:
        raise RuntimeError("нет shm")

    monkeypatch.setattr("lmultra.live_runner.live_reader", _boom)
    assert isinstance(make_live_reader(mock=False), MockLiveTelemetryReader)


def test_make_live_reader_unavailable_falls_back(monkeypatch):
    class _Unavailable(LiveTelemetryReader):
        def available(self) -> bool:
            return False

        def read_sample(self) -> TelemetrySample:
            return TelemetrySample()

        def read_scoring(self) -> LiveScoring:
            return LiveScoring()

    monkeypatch.setattr(
        "lmultra.live_runner.live_reader",
        lambda mock=False: _Unavailable(),
    )
    assert isinstance(make_live_reader(mock=False), MockLiveTelemetryReader)


def test_make_live_reader_real_available_kept(monkeypatch):
    """Ридер с available()=True сохраняется (не подменяется на Mock)."""
    real = MockLiveTelemetryReader()
    monkeypatch.setattr(
        "lmultra.live_runner.live_reader", lambda mock=False: real
    )
    assert make_live_reader(mock=False) is real


# --------------------------------------------------------------------------
# serve_overlay + OverlayRequestHandler (один GET через http.client)
# --------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_serve_overlay_get_returns_html():
    """serve_overlay(port=0) -> один GET -> 200 + HTML + заголовки."""
    engine = LiveCoachEngine(MockLiveTelemetryReader())
    server = serve_overlay(engine, port=0, title=DEFAULT_TITLE)
    assert server is not None
    try:
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert resp.getheader("Content-Type") == "text/html; charset=utf-8"
        assert resp.getheader("Cache-Control") == "no-cache"
        assert "<!DOCTYPE html>" in body
        assert DEFAULT_TITLE in body
        conn.close()
        # каждый GET = один engine.tick(): буфер должен наполниться
        assert len(engine.buffer) >= 1
    finally:
        server.shutdown()
        server.server_close()


def test_serve_overlay_custom_title():
    """Нестандартный title доходит до HTML-кадра."""
    engine = LiveCoachEngine(MockLiveTelemetryReader())
    server = serve_overlay(engine, port=0, title="Мой оверлей")
    assert server is not None
    try:
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "Мой оверлей" in body
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_serve_overlay_port_busy_returns_none():
    """Порт занят -> понятная деградация: None (без исключения)."""
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    port = blocker.getsockname()[1]
    blocker.listen(1)
    try:
        engine = LiveCoachEngine(MockLiveTelemetryReader())
        server = serve_overlay(engine, port=port)
        assert server is None
    finally:
        blocker.close()


# --------------------------------------------------------------------------
# CLI-подкоманда 'live' (без блокировки: run/serve monkeypatch'нуты)
# --------------------------------------------------------------------------


def test_cli_live_file_mode(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)  # авто-путь лога logs/ — в tmp_path
    captured = {}

    def _fake_run(reader=None, output_path=None, rate_hz=20.0,
                  max_ticks=None, title=DEFAULT_TITLE, log_path=None,
                  refresh_s=None):
        captured.update(
            reader=reader, output_path=output_path,
            rate_hz=rate_hz, max_ticks=max_ticks, title=title,
            log_path=log_path, refresh_s=refresh_s,
        )
        return 3

    monkeypatch.setattr(cli_mod, "run_live_overlay", _fake_run)
    out_file = tmp_path / "o.html"
    rc = cli_mod.main(
        [
            "live",
            "--mock",
            "--output", str(out_file),
            "--rate", "5",
            "--title", "T",
        ]
    )
    assert rc == 0
    assert isinstance(captured["reader"], MockLiveTelemetryReader)
    assert captured["output_path"] == str(out_file)
    assert captured["rate_hz"] == 5.0
    assert captured["title"] == "T"
    # Phase 7: лог и авто-рефреш прокинуты (default refresh = 0.5).
    assert captured["log_path"] is not None
    assert captured["log_path"].endswith(".jsonl")
    assert captured["refresh_s"] == 0.5
    printed = capsys.readouterr().out
    assert "o.html" in printed  # инфо-лайн: куда пишет
    assert ".jsonl" in printed  # инфо-лайн: путь лога


def test_cli_live_serve_mode(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)  # авто-путь лога (если не --log) — в tmp
    fake = _FakeServer()
    captured = {}

    def _fake_serve(engine, host="127.0.0.1", port=8081, title=DEFAULT_TITLE,
                    tick_rate_hz=None, refresh_s=None, logger=None):
        captured.update(
            engine=engine, host=host, port=port, title=title,
            tick_rate_hz=tick_rate_hz, refresh_s=refresh_s, logger=logger,
        )
        return fake

    def _ki_sleep(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_mod, "serve_overlay", _fake_serve)
    monkeypatch.setattr(cli_mod.time, "sleep", _ki_sleep)
    log_file = tmp_path / "sess.jsonl"
    rc = cli_mod.main(
        ["live", "--serve", "9123", "--mock", "--log", str(log_file),
         "--refresh", "0.25"]
    )
    assert rc == 0
    assert captured["port"] == 9123
    assert isinstance(captured["engine"], LiveCoachEngine)
    # Phase 7: фоновый тикер + meta refresh + логгер.
    assert captured["tick_rate_hz"] == 20.0  # default rate
    assert captured["refresh_s"] == 0.25
    assert captured["logger"] is not None
    assert fake.shutdown_called and fake.closed  # Ctrl+C -> stop_overlay
    # Лог сессии создан (заголовок + предупреждение при закрытии).
    assert log_file.exists()
    printed = capsys.readouterr().out
    assert "9123" in printed  # инфо-лайн: порт
    assert "sess.jsonl" in printed  # инфо-лайн: путь лога


def test_cli_live_serve_busy_returns_1(monkeypatch, tmp_path):
    """serve_overlay вернул None (порт занят) -> rc=1 из CLI."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli_mod, "serve_overlay",
        lambda engine, host="127.0.0.1", port=8081, title=DEFAULT_TITLE,
        tick_rate_hz=None, refresh_s=None, logger=None: None,
    )
    rc = cli_mod.main(["live", "--serve", "8081", "--mock"])
    assert rc == 1


def test_cli_report_flow_untouched(tmp_path):
    """Субкоманды не сломали существующий отчётный поток (rc=0, отчёты)."""
    rc = cli_mod.main(["--style", "understeer", "--out", str(tmp_path)])
    assert rc == 0
    assert (tmp_path / "report.md").exists()
    assert (tmp_path / "report.json").exists()
    assert len(list(tmp_path.glob("*_tuned.svm"))) == 1


# --------------------------------------------------------------------------
# Phase 7: фоновый тикер, meta refresh, stop_overlay, лог сессии
# --------------------------------------------------------------------------


def test_overlay_state_holder_default_and_set():
    """Holder по умолчанию пуст; set/get потокобезопасны."""
    holder = OverlayStateHolder()
    state = holder.get()
    assert isinstance(state, OverlayState)
    assert state.lap_number == 0  # пустой OverlayState()
    new_state = OverlayState(lap_number=5, on_track=True)
    holder.set(new_state)
    assert holder.get() is new_state


def test_serve_overlay_ticker_mode_no_get_needed():
    """tick_rate_hz задан -> тикер тикает БЕЗ GET; GET отдаёт последний
    state и содержит meta refresh."""
    reader = _CountingReader()
    engine = LiveCoachEngine(reader)
    server = serve_overlay(
        engine, port=0, tick_rate_hz=20.0, refresh_s=0.5, title=DEFAULT_TITLE
    )
    assert server is not None
    try:
        # Тикер крутится сам: буфер растёт БЕЗ каких-либо GET-запросов.
        assert _wait_until(lambda: len(engine.buffer) >= 3, timeout=2.0)
        count_before = reader.count
        # GET отдаёт ПОСЛЕДНИЙ state из holder и meta refresh.
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "<!DOCTYPE html>" in body
        assert DEFAULT_TITLE in body
        # Meta refresh присутствует (refresh_s=0.5 задан).
        assert '<meta http-equiv="refresh" content="0.5">' in body
        conn.close()
        # Тикер продолжает тикаТЬ БЕЗ GET-запросов: за ~0.2 с при
        # 20 Гц счётчик ридера обязан вырасти (кадры без HTTP).
        time.sleep(0.2)
        assert reader.count > count_before  # тик автономлен от GET
    finally:
        stop_overlay(server)


def test_serve_overlay_legacy_mode_no_meta_refresh():
    """tick_rate_hz=None -> СТАРОЕ поведение: 1 GET = 1 tick, БЕЗ refresh."""
    engine = LiveCoachEngine(MockLiveTelemetryReader())
    server = serve_overlay(engine, port=0)
    assert server is not None
    try:
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        # Legacy: meta refresh отсутствует.
        assert "http-equiv" not in body
        # GET сделал тик: буфер наполнен.
        assert len(engine.buffer) >= 1
        conn.close()
    finally:
        stop_overlay(server)


def test_stop_overlay_stops_ticker_and_server():
    """stop_overlay: тикер остановлен (Event set), сервер закрыт."""
    reader = _CountingReader()
    engine = LiveCoachEngine(reader)
    server = serve_overlay(engine, port=0, tick_rate_hz=50.0)
    assert server is not None
    assert _wait_until(lambda: len(engine.buffer) >= 1, timeout=2.0)
    stop_overlay(server)
    # Тикер-поток получил сигнал остановки.
    assert server._ticker_stop.is_set()
    # Даём тикеру завершиться, потом фиксируем счётчик и проверяем,
    # что тикер БОЛЬШЕ не тикает (без гонки: пауза до замера).
    time.sleep(0.15)
    count_at_stop = reader.count
    time.sleep(0.15)
    assert reader.count == count_at_stop  # тикер не тикает дальше
    # Сервер закрыт: повторный bind на тот же порт свободен (после
    # server_close сокет освобождён), а shutdown отработал без ошибок.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", server.server_address[1]))  # не занятой


def test_run_live_overlay_log_path(tmp_path):
    """log_path -> JSONL: header-сессия + ровно max_ticks тик-строк."""
    log_file = tmp_path / "logs" / "s.jsonl"
    ticks = run_live_overlay(
        reader=MockLiveTelemetryReader(),
        output_path=None,
        rate_hz=1000.0,
        max_ticks=4,
        log_path=str(log_file),
        title="T",
    )
    assert ticks == 4
    rows = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    # Первая строка — заголовок сессии с meta.
    header = rows[0]
    assert header["type"] == "session"
    assert header["title"] == "T"
    assert header["mock"] is True
    assert header["reader"] == "MockLiveTelemetryReader"
    assert "rate_hz" in header and "max_samples" in header
    # Ровно max_ticks тик-строк, нумерация 1..4.
    tick_rows = [r for r in rows[1:] if r["type"] == "tick"]
    assert len(tick_rows) == 4
    assert [r["n"] for r in tick_rows] == [1, 2, 3, 4]
    # Каждая строка валидна и содержит state + sample + error.
    for r in tick_rows:
        assert isinstance(r["ts"], float)
        assert len(r["state"]) == 12
        assert "error" in r


def test_run_live_overlay_refresh_s_in_html(tmp_path):
    """refresh_s прокидывается в HTML-файл (meta refresh)."""
    out = tmp_path / "o.html"
    run_live_overlay(
        reader=MockLiveTelemetryReader(),
        output_path=str(out),
        rate_hz=1000.0,
        max_ticks=1,
        refresh_s=0.5,
    )
    html = out.read_text(encoding="utf-8")
    assert '<meta http-equiv="refresh" content="0.5">' in html


def test_run_live_overlay_no_log_no_refresh_backward_compatible(tmp_path):
    """Без log_path/refresh_s поведение Phase 5e не изменилось."""
    out = tmp_path / "o.html"
    ticks = run_live_overlay(
        reader=MockLiveTelemetryReader(),
        output_path=str(out),
        rate_hz=1000.0,
        max_ticks=2,
    )
    assert ticks == 2
    html = out.read_text(encoding="utf-8")
    assert "http-equiv" not in html  # без meta refresh
    # Файлов в tmp_path ровно один (HTML, без логов).
    assert [p.name for p in tmp_path.iterdir()] == ["o.html"]
