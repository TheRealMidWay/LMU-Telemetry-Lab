"""Тесты live_log.py (Phase 7) — crash-safe JSONL-логгер сессии.

Детерминированные: каждая строка файла парсится как JSON; проверяются
заголовок сессии (meta), тики (12 полей OverlayState + ключевые поля
sample), события, close/контекстный менеджер, создание каталогов и
деградация при битом пути (логгер НЕ роняет live-цикл).
БЕЗ реальной LMU; только запись в tmp_path.
"""

from __future__ import annotations

import json

from lmultra.live_log import LiveSessionLogger
from lmultra.live_overlay import OverlayState
from lmultra.models import TelemetrySample


def _read_lines(path) -> list[dict]:
    """Каждая строка файла — валидный JSON (иначе тест падает)."""
    lines = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return lines


def _tick_state() -> OverlayState:
    return OverlayState(
        lap_number=7,
        sector=2,
        current_lap_time=105.68,
        current_sector_time=38.5,
        last_lap_time=104.9,
        best_lap_time=104.9,
        gap_last_lap=-0.12,
        gap_current_sector=0.35,
        in_pits=False,
        on_track=True,
        hint_text="S2: +0.35 с",
        hint_level="warn",
    )


def _tick_sample() -> TelemetrySample:
    return TelemetrySample(
        time=12.5,
        speed=180.0,
        rpm=6500.0,
        gear=4,
        throttle=0.8,
        brake=0.0,
        steering=-3.5,
        yaw_rate=15.0,
        lateral_accel=1.2,
        longitudinal_accel=-0.4,
        # Часть полей намеренно None (проверка null-деградации):
        wheel_speed_fl=None,
        tire_fl_inner=None,
    )


# --------------------------------------------------------------------------
# Заголовок сессии (meta)
# --------------------------------------------------------------------------


def test_session_header_with_meta(tmp_path):
    log = tmp_path / "session.jsonl"
    with LiveSessionLogger(log, meta={"reader": "MockLiveTelemetryReader",
                                      "mock": True}):
        pass
    rows = _read_lines(log)
    assert len(rows) == 1
    header = rows[0]
    assert header["type"] == "session"
    assert isinstance(header["ts"], float)
    assert "started" in header  # ISO-время локальное
    # started парсится как ISO (datetime.fromisoformat)
    from datetime import datetime

    datetime.fromisoformat(header["started"])
    assert header["reader"] == "MockLiveTelemetryReader"
    assert header["mock"] is True


def test_no_meta_no_header(tmp_path):
    """meta=None -> файл без заголовка, только то, что записали."""
    log = tmp_path / "bare.jsonl"
    with LiveSessionLogger(log) as lg:
        lg.log_event("hello", value=42)
    rows = _read_lines(log)
    assert len(rows) == 1
    ev = rows[0]
    assert ev["type"] == "event"
    assert ev["kind"] == "hello"
    assert ev["value"] == 42
    assert isinstance(ev["ts"], float)


# --------------------------------------------------------------------------
# Тики
# --------------------------------------------------------------------------


def test_log_tick_full(tmp_path):
    log = tmp_path / "ticks.jsonl"
    state = _tick_state()
    sample = _tick_sample()
    with LiveSessionLogger(log) as lg:
        lg.log_tick(1, state, sample=sample, error=None)
    rows = _read_lines(log)
    assert len(rows) == 1
    row = rows[0]
    assert row["type"] == "tick"
    assert row["n"] == 1
    assert isinstance(row["ts"], float)
    assert row["error"] is None
    # Все 12 полей OverlayState в state
    st = row["state"]
    assert st["lap_number"] == 7
    assert st["sector"] == 2
    assert st["current_lap_time"] == 105.68
    assert st["current_sector_time"] == 38.5
    assert st["last_lap_time"] == 104.9
    assert st["best_lap_time"] == 104.9
    assert st["gap_last_lap"] == -0.12
    assert st["gap_current_sector"] == 0.35
    assert st["in_pits"] is False
    assert st["on_track"] is True
    assert st["hint_text"] == "S2: +0.35 с"
    assert st["hint_level"] == "warn"
    assert len(st) == 12
    # Ключевые поля sample (None-поля не попадают в лог)
    sm = row["sample"]
    assert sm["time"] == 12.5
    assert sm["speed"] == 180.0
    assert sm["rpm"] == 6500.0
    assert sm["gear"] == 4
    assert sm["throttle"] == 0.8
    assert sm["brake"] == 0.0
    assert sm["steering"] == -3.5
    assert sm["yaw_rate"] == 15.0
    assert sm["lateral_accel"] == 1.2
    assert sm["longitudinal_accel"] == -0.4
    assert set(sm.keys()) == {
        "time", "speed", "rpm", "gear", "throttle", "brake",
        "steering", "yaw_rate", "lateral_accel", "longitudinal_accel",
    }


def test_log_tick_defaults_none(tmp_path):
    """sample=None -> "sample": null; error=None -> "error": null."""
    log = tmp_path / "defaults.jsonl"
    with LiveSessionLogger(log) as lg:
        lg.log_tick(0, OverlayState())
    row = _read_lines(log)[0]
    assert row["sample"] is None
    assert row["error"] is None
    # Пустое состояние: все 12 ключей на месте, значения дефолтные/None.
    assert set(row["state"].keys()) == {
        "lap_number", "sector", "current_lap_time", "current_sector_time",
        "last_lap_time", "best_lap_time", "gap_last_lap",
        "gap_current_sector", "in_pits", "on_track", "hint_text",
        "hint_level",
    }
    assert row["state"]["current_lap_time"] is None


def test_log_tick_with_error(tmp_path):
    log = tmp_path / "err.jsonl"
    with LiveSessionLogger(log) as lg:
        lg.log_tick(
            3,
            OverlayState(on_track=False, hint_text="Нет данных телеметрии"),
            sample=None,
            error="RuntimeError: shared memory недоступна",
        )
    row = _read_lines(log)[0]
    assert row["error"] == "RuntimeError: shared memory недоступна"
    assert row["sample"] is None


def test_log_tick_non_serializable_ok(tmp_path):
    """default=str: exotic-значение в meta/sample не роняет запись."""

    class _Weird:
        def __repr__(self) -> str:
            return "<weird>"

    log = tmp_path / "weird.jsonl"
    sample = TelemetrySample()
    object.__setattr__(sample, "gear", _Weird())  # не-int, не float
    with LiveSessionLogger(log) as lg:
        lg.log_tick(1, OverlayState(), sample=sample)
    row = _read_lines(log)[0]  # не упало; строка — валидный JSON
    assert row["type"] == "tick"


# --------------------------------------------------------------------------
# События
# --------------------------------------------------------------------------


def test_log_event(tmp_path):
    log = tmp_path / "events.jsonl"
    with LiveSessionLogger(log, meta={"k": 1}) as lg:
        lg.log_event("session_start", port=8081, note="тест")
    rows = _read_lines(log)
    assert rows[0]["type"] == "session"
    ev = rows[1]
    assert ev["type"] == "event"
    assert ev["kind"] == "session_start"
    assert ev["port"] == 8081
    assert ev["note"] == "тест"
    assert isinstance(ev["ts"], float)


# --------------------------------------------------------------------------
# close / контекстный менеджер / каталоги
# --------------------------------------------------------------------------


def test_close_idempotent(tmp_path):
    log = tmp_path / "close.jsonl"
    lg = LiveSessionLogger(log, meta={"a": 1})
    lg.log_event("x")
    lg.close()
    lg.close()  # второй вызов не падает
    assert len(_read_lines(log)) == 2


def test_context_manager_closes(tmp_path):
    log = tmp_path / "ctx.jsonl"
    with LiveSessionLogger(log, meta={"a": 1}) as lg:
        lg.log_event("x")
    # После выхода файл закрыт: повторная запись не роняет (молча).
    lg.log_event("after")
    assert len(_read_lines(log)) == 2  # 'after' пропущен (файл закрыт)


def test_creates_parent_dirs(tmp_path):
    log = tmp_path / "deep" / "nested" / "dir" / "s.jsonl"
    with LiveSessionLogger(log, meta={"a": 1}):
        pass
    assert log.exists()


def test_append_mode(tmp_path):
    """Повторное открытие того же пути — append (старые строки целы)."""
    log = tmp_path / "app.jsonl"
    with LiveSessionLogger(log, meta={"run": 1}):
        pass
    with LiveSessionLogger(log, meta={"run": 2}):
        pass
    rows = _read_lines(log)
    assert [r["run"] for r in rows] == [1, 2]


# --------------------------------------------------------------------------
# Деградация: битый путь НЕ роняет live-цикл
# --------------------------------------------------------------------------


def test_broken_path_does_not_crash(tmp_path, capsys):
    """Логгер с битым путём (файл вместо каталога в середине пути) не
    бросает исключений: log_tick/log_event/close молча деградируют."""
    # Создаём файл, который будет использоваться как «каталог».
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    log_path = blocker / "sub" / "s.jsonl"  # blocker — файл, mkdir падает
    lg = LiveSessionLogger(log_path, meta={"a": 1})  # не бросает
    lg.log_tick(1, OverlayState(), sample=None, error=None)  # не бросает
    lg.log_event("x")  # не бросает
    lg.close()  # не бросает
    err = capsys.readouterr().err
    assert "live log unavailable" in err  # одно предупреждение в stderr
    assert not log_path.exists()