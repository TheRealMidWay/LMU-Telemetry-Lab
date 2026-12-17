"""Тесты рендера live-оверлея (Phase 5d) — детерминированные.

Форматирование времени/дельты + полный HTML-рендер оверлея в стиле
GO Fast (DOCTYPE/charset, время/сектор/дельта/hint, css-классы
hint_level, html-escape, детерминизм) + запись write_overlay.
Только stdlib; без записи вне tmp_path/scratch.
"""

from __future__ import annotations

from lmultra.live_overlay import OverlayState
from lmultra.overlay_render import (
    format_delta,
    format_lap_time,
    render_overlay,
    write_overlay,
)

# ── format_lap_time ────────────────────────────────────────────────────────


def test_format_lap_time_examples():
    assert format_lap_time(0) == "0:00.000"
    assert format_lap_time(59.999) == "0:59.999"
    assert format_lap_time(105.68) == "1:45.680"
    assert format_lap_time(3599.9) == "59:59.900"


def test_format_lap_time_none():
    assert format_lap_time(None) == "--:--.---"


def test_format_lap_time_boundaries():
    # Перенос в минуты при округлении до ms.
    assert format_lap_time(59.9995) == "1:00.000"
    # Ровно минута.
    assert format_lap_time(60.0) == "1:00.000"
    # Миллисекунды всегда 3 цифры.
    assert format_lap_time(1.5) == "0:01.500"
    # Субмиллисекундное округление.
    assert format_lap_time(0.0004) == "0:00.000"
    # Часы: > 1 часа.
    assert format_lap_time(3661.0) == "61:01.000"
    # Отрицательное — по abs (деградация, не падение).
    assert format_lap_time(-105.68) == "1:45.680"


# ── format_delta ───────────────────────────────────────────────────────────


def test_format_delta_positive():
    assert format_delta(0.35) == "+0.35 с"


def test_format_delta_negative_ascii_minus():
    assert format_delta(-0.2) == "-0.20 с"
    assert format_delta(-0.2).startswith("-")
    assert "-" in format_delta(-0.2)  # ASCII минус, не Unicode


def test_format_delta_zero_and_none():
    assert format_delta(0) == ""
    assert format_delta(0.0) == ""
    assert format_delta(None) == ""


def test_format_delta_two_digits():
    assert format_delta(2.5) == "+2.50 с"
    assert format_delta(-0.005) == "-0.01 с"
    assert format_delta(12.3456) == "+12.35 с"


# ── render_overlay ─────────────────────────────────────────────────────────


def _state(**kw) -> OverlayState:
    base = dict(
        lap_number=12,
        sector=2,
        current_lap_time=105.68,
        current_sector_time=38.5,
        gap_current_sector=0.35,
        on_track=True,
        hint_text="S2: +0.35 с",
        hint_level="warn",
    )
    base.update(kw)
    return OverlayState(**base)


def test_render_overlay_document_structure():
    html_doc = render_overlay(_state())
    assert html_doc.startswith("<!DOCTYPE html>")
    assert 'charset="utf-8"' in html_doc or "charset=utf-8" in html_doc
    assert "<style>" in html_doc
    assert "</html>" in html_doc


def test_render_overlay_contains_data():
    html_doc = render_overlay(_state())
    # Время круга БОЛЬШОЕ (formат 1:45.680), сектор S2, дельта, hint.
    assert "1:45.680" in html_doc
    assert "S2" in html_doc
    assert "+0.35 с" in html_doc
    assert "S2: +0.35 с" in html_doc
    # Липа/номер круга.
    assert "LAP 12" in html_doc
    # Время сектора отформатировано (38.5 -> 0:38.500).
    assert "0:38.500" in html_doc


def test_render_overlay_none_times():
    html_doc = render_overlay(OverlayState())
    assert "--:--.---" in html_doc  # current_lap_time=None
    # Пустое состояние не падает; hint пустой -> &nbsp;.
    assert "&nbsp;" in html_doc


def test_render_overlay_hint_level_classes():
    for level, cls in (
        ("good", "lmu-hint good"),
        ("info", "lmu-hint info"),
        ("warn", "lmu-hint warn"),
    ):
        html_doc = render_overlay(_state(hint_level=level))
        assert cls in html_doc, f"hint_level={level} -> класс {cls}"


def test_render_overlay_unknown_level_degrades_to_info():
    html_doc = render_overlay(_state(hint_level="bogus"))
    assert "lmu-hint info" in html_doc


def test_render_overlay_html_escape():
    html_doc = render_overlay(_state(hint_text="<script>alert('x')</script>"))
    assert "<script>" not in html_doc
    assert "&lt;script&gt;" in html_doc
    # title тоже эскейпится.
    html_doc2 = render_overlay(_state(), title="A & B <Coaching>")
    assert "A &amp; B &lt;Coaching&gt;" in html_doc2


def test_render_overlay_pits_and_offtrack_chips():
    # in_pits -> чип «ПИТ».
    doc_pits = render_overlay(_state(in_pits=True))
    assert "ПИТ" in doc_pits
    # not on_track -> чип «НЕТ ДАННЫХ».
    doc_off = render_overlay(_state(on_track=False))
    assert "НЕТ ДАННЫХ" in doc_off


def test_render_overlay_delta_selection():
    # sector != 0 и gap_current_sector есть -> дельта СЕКТОРА.
    doc = render_overlay(
        _state(gap_current_sector=0.35, gap_last_lap=1.20)
    )
    assert "+0.35 с" in doc
    assert "+1.20 с" not in doc
    # sector == 0 -> дельта КРУГА (gap_last_lap).
    doc2 = render_overlay(
        _state(sector=0, gap_current_sector=0.35, gap_last_lap=1.20)
    )
    assert "+1.20 с" in doc2


def test_render_overlay_determinism():
    state = _state()
    assert render_overlay(state) == render_overlay(state)
    # Два разных объекта с равными полями -> равный вывод.
    assert render_overlay(_state()) == render_overlay(_state())


def test_render_overlay_purity():
    # render_overlay НЕ пишет на диск: вызов не создаёт файлов
    # (проверяем косвенно — отсутствие побочных путей в выводе и
    # повторный вызов без исключений; файл создаёт только write_overlay).
    state = _state()
    before = render_overlay(state)
    render_overlay(state)
    assert before == render_overlay(state)


# ── write_overlay ──────────────────────────────────────────────────────────


def test_write_overlay_writes_file(tmp_path):
    out = tmp_path / "overlay.html"
    state = _state()
    write_overlay(str(out), state)
    assert out.exists()
    content = out.read_text(encoding="utf-8")
    assert content == render_overlay(state)


def test_write_overlay_custom_title(tmp_path):
    out = tmp_path / "overlay_t.html"
    state = _state()
    write_overlay(str(out), state, title="My Coach")
    content = out.read_text(encoding="utf-8")
    assert content == render_overlay(state, title="My Coach")
    assert "My Coach" in content


def test_write_overlay_utf8_cyrillic(tmp_path):
    out = tmp_path / "overlay_ru.html"
    write_overlay(str(out), _state(hint_text="Пит-лейн"))
    content = out.read_text(encoding="utf-8")
    assert "Пит-лейн" in content


# ── Phase 7: meta refresh (авто-обновление страницы) ────────────────────────


def test_render_overlay_meta_refresh_present():
    """auto_refresh_s задан и > 0 -> тег <meta http-equiv="refresh">."""
    html_doc = render_overlay(_state(), auto_refresh_s=0.5)
    assert '<meta http-equiv="refresh" content="0.5">' in html_doc
    # Тег стоит в <head> сразу после <meta charset>.
    assert (
        '<meta charset="utf-8">\n'
        '<meta http-equiv="refresh" content="0.5">'
    ) in html_doc


def test_render_overlay_meta_refresh_absent_by_default():
    """По умолчанию (auto_refresh_s=None) meta refresh ОТСУТСТВУЕТ —
    HTML байт-в-байт как раньше."""
    html_doc = render_overlay(_state())
    assert "http-equiv" not in html_doc
    assert "refresh" not in html_doc


def test_render_overlay_meta_refresh_zero_absent():
    """auto_refresh_s=0 (не > 0) -> тега нет (деградация, не 0 секунд)."""
    html_doc = render_overlay(_state(), auto_refresh_s=0)
    assert "http-equiv" not in html_doc


def test_render_overlay_meta_refresh_format_g():
    """Формат :g — без хвостовых нулей (2.0 -> "2", 0.25 -> "0.25")."""
    assert 'content="2">' in render_overlay(_state(), auto_refresh_s=2.0)
    assert 'content="0.25">' in render_overlay(
        _state(), auto_refresh_s=0.25
    )


def test_write_overlay_meta_refresh_passthrough(tmp_path):
    """write_overlay прокидывает auto_refresh_s в render_overlay."""
    out = tmp_path / "overlay_refresh.html"
    state = _state()
    write_overlay(str(out), state, auto_refresh_s=1.5)
    content = out.read_text(encoding="utf-8")
    assert content == render_overlay(state, auto_refresh_s=1.5)
    assert '<meta http-equiv="refresh" content="1.5">' in content
