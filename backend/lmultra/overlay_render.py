"""Графический рендер live-оверлея в стиле GO Fast (Phase 5d).

ЧИСТЫЙ рендер: ``format_lap_time`` / ``format_delta`` / ``render_overlay``
— FUNCTIONS без побочных эффектов (только str на выходе, НИКАКОЙ записи
на диск). Запись — отдельная ``write_overlay`` (единственная функция
с побочным эффектом: пишет HTML в файл utf-8).

Стиль оверлея — из CSS-токенов GO Fast (извлечены из
newui-variables.css / overlay-elements.css / overlay-fullscreen.css,
захардкожены как константы модуля):

- акцент ``_ACCENT`` = ``#27E88D`` (--c-primary-200);
- фон оверлея ``_BG`` = ``#06070a`` (фон fullscreen-режима GO Fast)
  с панелями ``rgba(12, 14, 19, .92)`` (стекло .gf-fs-panel);
- текст ``_FG`` = ``#e6e9ef`` (текст панелей GO Fast);
- good/warn/info — из палитры GO Fast:
  good = ``#4DE99C`` (--c-overlay-good, зелёный),
  warn = ``#FF3C22`` (--c-overlay-bad, красный),
  info = ``#C4C4C4`` (--c-neutral-50, нейтральный серый; подобрано —
  отдельного «overlay-info» в CSS GO Fast нет).
- шрифты: sans-стек GO Fast (``'Satoshi'`` + системный fallback) и
  моноширинный стек для времён (``tabular-nums``).

Компоновка: компактный оверлей в НИЖНЕМ углу (position: fixed,
bottom-left), минимализм: title (мелко) → номер круга и сектор →
БОЛЬШОЕ current_lap_time → current_sector_time → дельта + hint
(окрашиваются классом hint_level: good/info/warn). in_pits/on_track
отражаются подписями «ПИТ» / «НЕТ ДАННЫХ» в статус-чипе.

Все динамические строки (title, hint_text) HTML-эскейпятся
(``html.escape``) — рендер безопасен к injection. Детерминизм:
одинаковый вход -> одинаковый вывод (без времени/рандома).

Phase 8 (оконный хост): ``render_overlay``/``write_overlay`` принимают
``opaque_bg`` — плотный фон (#06070a) для безрамочного topmost окна
поверх игры (Edge --app) вместо transparent; дефолт False сохраняет
HTML байт-в-байт как в Phase 5d/7.

Только stdlib (html, dataclasses из live_overlay).
"""

from __future__ import annotations

import html
from typing import Optional

from lmultra.live_overlay import OverlayState

# ── Токены дизайна GO Fast (извлечены из CSS, захардкожены) ────────────────
# newui-variables.css: --c-primary-200 / --c-overlay-good / --c-overlay-bad /
# --c-neutral-50; overlay-fullscreen.css: фон #06070a, панель
# rgba(12, 14, 19, .92), текст #e6e9ef.
_ACCENT = "#27E88D"  # --c-primary-200 (акцент GO Fast)
_BG = "#06070a"  # фон fullscreen-оверлея GO Fast
_PANEL_BG = "rgba(12, 14, 19, .92)"  # «тёмное стекло» панелей GO Fast
_FG = "#e6e9ef"  # текст панелей GO Fast
_GOOD = "#4DE99C"  # --c-overlay-good (good = зелёный)
_WARN = "#FF3C22"  # --c-overlay-bad (warn = красный)
_INFO = "#C4C4C4"  # --c-neutral-50 (info = нейтральный; ПОДБРАНО из палитры)
_BORDER = "rgba(255, 255, 255, .10)"  # рамки панелей GO Fast
# Шрифты GO Fast: sans — Satoshi (brand-шрифт GO Fast) + системный fallback
# (language.css); mono — моноширинный стек для временных значений.
_FONT_SANS = "'Satoshi', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif"
_FONT_MONO = "'SFMono-Regular', 'Cascadia Mono', Consolas, 'Liberation Mono', Menlo, monospace"

# Допустимые hint_level (contract OverlayState, Phase 5c).
_LEVELS = ("good", "info", "warn")

# Встроенный CSS оверлея (стекло + моноширинные времена, стиль GO Fast).
_STYLE = f"""
    :root {{
      --accent: {_ACCENT};
      --bg: {_BG};
      --panel: {_PANEL_BG};
      --fg: {_FG};
      --good: {_GOOD};
      --warn: {_WARN};
      --info: {_INFO};
      --border: {_BORDER};
      --font-sans: {_FONT_SANS};
      --font-mono: {_FONT_MONO};
    }}
    html, body {{
      margin: 0;
      padding: 0;
      background: transparent;
      font-family: var(--font-sans);
      color: var(--fg);
    }}
    /* Компактный оверлей в нижнем левом углу (стиль GO Fast: минимализм,
       тёмное стекло, акцентный зелёный). */
    .lmu-overlay {{
      position: fixed;
      left: 24px;
      bottom: 24px;
      min-width: 260px;
      padding: 14px 18px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      box-shadow: 0 18px 50px rgba(0, 0, 0, .55);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      user-select: none;
    }}
    .lmu-title {{
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: .08em;
      opacity: .72;
      margin-bottom: 6px;
    }}
    .lmu-row {{
      display: flex;
      align-items: baseline;
      gap: 10px;
      margin-bottom: 4px;
    }}
    .lmu-lap {{
      font-size: 13px;
      font-weight: 600;
      color: var(--accent);
      letter-spacing: .04em;
    }}
    .lmu-sector {{
      font-size: 12px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: .08em;
      opacity: .85;
    }}
    .lmu-status {{
      margin-left: auto;
      font-size: 10px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: .08em;
      padding: 2px 8px;
      border-radius: 7px;
      border: 1px solid var(--border);
      opacity: .9;
    }}
    .lmu-status.pits {{ color: var(--accent); }}
    .lmu-status.off {{ color: var(--info); }}
    /* БОЛЬШОЕ время круга — моноширинный шрифт (tabular-nums). */
    .lmu-time {{
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 34px;
      font-weight: 600;
      line-height: 1.1;
      letter-spacing: .01em;
    }}
    .lmu-sub {{
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      font-size: 14px;
      opacity: .85;
      margin-bottom: 8px;
    }}
    .lmu-hint {{
      font-size: 13px;
      font-weight: 600;
      border-left: 3px solid var(--info);
      padding: 4px 0 4px 10px;
    }}
    .lmu-hint.good {{ border-left-color: var(--good); color: var(--good); }}
    .lmu-hint.info {{ border-left-color: var(--info); color: var(--info); }}
    .lmu-hint.warn {{ border-left-color: var(--warn); color: var(--warn); }}
""".strip()

# Phase 8: вариант CSS для оконного хоста (opaque_bg=True) — правило
# html,body получает плотный фон панели GO Fast (#06070a) вместо
# transparent: безрамочное topmost-окно поверх игры красит собственный
# фон. Дефолтный _STYLE (transparent) не изменён.
_STYLE_OPAQUE = _STYLE.replace(
    "background: transparent;",
    f"background: {_BG};",
    1,
)


def format_lap_time(seconds: Optional[float]) -> str:
    """Формат времени круга ``M:SS.mmm``; None -> ``--:--.---``.

    Минуты БЕЗ ведущего нуля, секунды 2 цифры, миллисекунды 3 цифры.
    Отрицательные значения берутся по abs (для времён круга не бывает,
    но деградируем мягко, не выдумывая формат). Округление до ms —
    round-half-even (stdlib ``round``), например 59.9995 -> 60.000 ->
    "1:00.000" (перенос в минуты корректен).

    Примеры: 0 -> "0:00.000"; 59.999 -> "0:59.999";
    105.68 -> "1:45.680"; 3599.9 -> "59:59.900".
    """
    if seconds is None:
        return "--:--.---"
    total_ms = round(abs(float(seconds)) * 1000)
    minutes, rest_ms = divmod(total_ms, 60_000)
    secs, ms = divmod(rest_ms, 1000)
    return f"{minutes}:{secs:02d}.{ms:03d}"


def format_delta(seconds: Optional[float]) -> str:
    """Формат дельты: None/0 -> ""; иначе знак + 2 знака + « с».

    Примеры: +0.35 -> "+0.35 с"; -0.2 -> "-0.20 с" (ASCII минус).
    Знак «+» явный; ноль (в т.ч. -0.0) считается «дельты нет» -> "".
    """
    if seconds is None:
        return ""
    value = float(seconds)
    if value == 0:
        return ""
    return f"{value:+.2f} с"


def render_overlay(
    state: OverlayState,
    title: str = "LMUltra",
    *,
    auto_refresh_s: float | None = None,
    opaque_bg: bool = False,
) -> str:
    """OverlayState -> полный HTML-документ оверлея. ЧИСТАЯ функция.

    Структура (стиль GO Fast, нижний левый угол): DOCTYPE + meta
    charset utf-8 + встроенный <style> (токены GO Fast); title
    (мелко, uppercase); номер круга + сектор (S1/S2/S3) + статус-чип
    («ПИТ» при in_pits, «НЕТ ДАННЫХ» при not on_track); БОЛЬШОЕ
    current_lap_time (моноширинный); current_sector_time; дельта
    (gap_current_sector при sector != 0, иначе gap_last_lap) и
    hint_text — окрашиваются классом hint_level (good/info/warn;
    неизвестный уровень деградирует в info). Все динамические строки
    (title, hint_text) HTML-эскейпятся. Детерминированно: одинаковый
    вход -> побайтово одинаковый вывод. НИКАКОЙ записи на диск.

    Phase 7: если ``auto_refresh_s`` задан и > 0 — в <head> сразу после
    ``<meta charset>`` вставляется
    ``<meta http-equiv="refresh" content="{auto_refresh_s:g}">``
    (страница перезагружается сама, без действий человека). При None
    тег отсутствует — HTML байт-в-байт как раньше.

    Phase 8 (оконный хост): ``opaque_bg=True`` — в CSS-правиле html,body
    ``background: #06070a`` (фон панели GO Fast) вместо ``transparent``:
    для безрамочного topmost click-through окна поверх игры (Edge --app)
    страница красит собственный плотный фон. Дефолт False — HTML
    байт-в-байт как в Phase 5d/7.
    """
    lap = format_lap_time(state.current_lap_time)
    sector_label = f"S{state.sector}" if state.sector in (1, 2, 3) else "S?"

    # Статус-чип: приоритет — состояние on_track, затем in_pits.
    if not state.on_track:
        status_chip = '<span class="lmu-status off">НЕТ ДАННЫХ</span>'
    elif state.in_pits:
        status_chip = '<span class="lmu-status pits">ПИТ</span>'
    else:
        status_chip = ""

    # Дельта: gap текущего сектора при sector != 0, иначе gap круга.
    if state.sector != 0 and state.gap_current_sector is not None:
        delta = format_delta(state.gap_current_sector)
    else:
        delta = format_delta(state.gap_last_lap)

    # hint_level -> css-класс (деградация неизвестного уровня в info).
    level = state.hint_level if state.hint_level in _LEVELS else "info"
    hint = html.escape(state.hint_text) if state.hint_text else "&nbsp;"

    sector_time = format_lap_time(state.current_sector_time)
    delta_html = f'<span class="lmu-delta">{delta}</span>' if delta else ""

    # Phase 7: авто-перезагрузка страницы (meta refresh) — только при
    # auto_refresh_s > 0; при None документ байт-в-байт как раньше.
    refresh_tag = ""
    if auto_refresh_s is not None and auto_refresh_s > 0:
        refresh_tag = (
            f'\n<meta http-equiv="refresh" content="{auto_refresh_s:g}">'
        )

    # Phase 8: фон для оконного хоста — при opaque_bg=True плотный фон
    # панели GO Fast (#06070a) вместо transparent; дефолтный вариант
    # байт-в-байт как в Phase 5d.
    style = _STYLE_OPAQUE if opaque_bg else _STYLE

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">{refresh_tag}
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
{style}
</style>
</head>
<body>
<div class="lmu-overlay" role="status">
  <div class="lmu-title">{html.escape(title)}</div>
  <div class="lmu-row">
    <span class="lmu-lap">LAP {state.lap_number}</span>
    <span class="lmu-sector">{sector_label}</span>
    {status_chip}
  </div>
  <div class="lmu-time">{lap}</div>
  <div class="lmu-sub">СЕКТОР {sector_time}{(' &nbsp;' + delta_html) if delta_html else ''}</div>
  <div class="lmu-hint {level}">{hint}</div>
</div>
</body>
</html>
"""


def write_overlay(
    path: str,
    state: OverlayState,
    title: str = "LMUltra",
    *,
    auto_refresh_s: float | None = None,
    opaque_bg: bool = False,
) -> None:
    """Записать render_overlay(state, title) в файл ``path`` (utf-8).

    ЕДИНСТВЕННАЯ функция модуля с побочным эффектом (запись на диск);
    render_overlay остаётся чистой. Родительские каталоги path должны
    существовать (создание каталогов — ответственность вызывающего).

    Phase 7: ``auto_refresh_s`` прокидывается в render_overlay (meta
    refresh в <head> при значении > 0; None — как раньше).

    Phase 8: ``opaque_bg`` прокидывается в render_overlay (плотный фон
    для оконного хоста; False — как раньше).
    """
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(
            render_overlay(
                state,
                title,
                auto_refresh_s=auto_refresh_s,
                opaque_bg=opaque_bg,
            )
        )


__all__ = [
    "format_lap_time",
    "format_delta",
    "render_overlay",
    "write_overlay",
]
