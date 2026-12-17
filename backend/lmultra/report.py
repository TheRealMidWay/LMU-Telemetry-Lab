"""Отчёты LMUltra (Шаг 3): Markdown и JSON.

render_markdown_report — человекочитаемый отчёт (сводка стиля, симптомы,
таблица топ-5 рекомендаций, секторальные потери времени).
render_json_report — машиночитаемый JSON для интеграций.

Только stdlib (json); никаких внешних зависимостей.
"""

from __future__ import annotations

import json
from typing import Optional

from lmultra.models import SetupFile
from lmultra.sector_analysis import SectorLoss, SectorLossReport
from lmultra.setup_advisor import SetupRecommendation
from lmultra.telemetry_analyzer import DriverStyleProfile


def _fmt_s(value: Optional[float]) -> str:
    """Секунды с двумя знаками после запятой; None -> '—'."""
    return f"{value:.2f}" if value is not None else "—"


def _fmt_delta(value: Optional[float]) -> str:
    """Дельта со знаком; None -> '—'."""
    return f"{value:+.2f}" if value is not None else "—"


def _avg_deltas(per_lap: list[SectorLoss]) -> dict[str, Optional[float]]:
    """Средние дельты по секторам и итогу (None, если данных нет)."""
    out: dict[str, Optional[float]] = {}
    for key in ("s1_delta", "s2_delta", "s3_delta", "total_delta"):
        values = [
            getattr(loss, key)
            for loss in per_lap
            if getattr(loss, key) is not None
        ]
        out[key] = (sum(values) / len(values)) if values else None
    return out


def _sector_loss_is_empty(sl: Optional[SectorLossReport]) -> bool:
    """Пустой отчёт = None либо ни кругов, ни лучшего времени."""
    return sl is None or (not sl.per_lap and sl.best_total is None)


def render_markdown_report(
    profile: DriverStyleProfile,
    recs: list[SetupRecommendation],
    setup: SetupFile,
    tuned_setup: SetupFile,
    tuned_path: Optional[str],
    sector_loss: Optional[SectorLossReport] = None,
) -> str:
    """Собрать Markdown-отчёт по сетапу.

    Структура:
      # LMUltra — отчёт по сетапу
      ## Сводка стиля вождения        (profile.summary, как есть)
      ## Обнаруженные симптомы        (буллеты: баланс/блокировки/пробуксовки/разброс)
      ## Топ-5 рекомендаций           (markdown-таблица, первые 5 из recs)
        (или ## Рекомендации, если recs пусты)
      ## Потери времени по секторам   (таблица дельт, если sector_loss
        непустой; иначе прежняя заглушка TODO)

    sector_loss — необязательный SectorLossReport из
    lmultra.sector_analysis.sector_losses; при None или пустом
    отчёте секция остаётся заглушкой (обратная совместимость).
    """
    lines: list[str] = []
    lines.append("# LMUltra — отчёт по сетапу")
    lines.append("")
    lines.append(f"Car: {setup.car} · Track: {setup.track}")
    lines.append("")

    # --- Сводка стиля вождения ---
    lines.append("## Сводка стиля вождения")
    lines.append(profile.summary)
    lines.append("")

    # --- Обнаруженные симптомы ---
    lines.append("## Обнаруженные симптомы")
    lines.append(
        f"- Баланс: **{profile.cornering.balance}** "
        f"(understeer: {profile.cornering.understeer_count} / "
        f"oversteer: {profile.cornering.oversteer_count})"
    )
    lines.append(f"- Блокировок при торможении: {profile.braking.lockup_count}")
    lines.append(f"- Пробуксовок на выходе: {profile.exit.wheelspin_count}")
    lines.append(
        f"- Разброс температур шин (avg_spread): "
        f"{profile.tires.avg_spread:.1f}°C"
    )
    lines.append("")

    # --- Рекомендации ---
    if recs:
        lines.append("## Топ-5 рекомендаций")
        lines.append("")
        lines.append(
            "| # | Приоритет | Категория | Параметр | Было | Стало | Причина | Эффект |"
        )
        lines.append("|---|---|---|---|---|---|---|---|")
        for i, r in enumerate(recs[:5], 1):
            lines.append(
                f"| {i} | {r.priority} | {r.category} | {r.section}.{r.key} "
                f"| {r.before} | {r.after} | {r.reason} | {r.expected_effect} |"
            )
    else:
        lines.append("## Рекомендации")
        lines.append("")
        lines.append("Правок не требуется — симптомы в норме.")
    lines.append("")

    # --- Потери времени по секторам ---
    lines.append("## Потери времени по секторам")
    if _sector_loss_is_empty(sector_loss):
        lines.append("(нет данных — сегментация по кругам TODO)")
    else:
        assert sector_loss is not None
        best_lap = sector_loss.best_lap_number
        lines.append("")
        lines.append(
            f"Лучший круг: **#{best_lap}** — {_fmt_s(sector_loss.best_total)} с "
            f"(S1 {_fmt_s(sector_loss.best_s1)} / "
            f"S2 {_fmt_s(sector_loss.best_s2)} / "
            f"S3 {_fmt_s(sector_loss.best_s3)})"
        )
        lines.append("")
        lines.append(
            "| Круг | Δ S1, с | Δ S2, с | Δ S3, с | Δ итог, с |"
        )
        lines.append("|---|---|---|---|---|")
        for loss in sector_loss.per_lap:
            lines.append(
                f"| #{loss.lap_number} "
                f"| {_fmt_delta(loss.s1_delta)} "
                f"| {_fmt_delta(loss.s2_delta)} "
                f"| {_fmt_delta(loss.s3_delta)} "
                f"| {_fmt_delta(loss.total_delta)} |"
            )
        avgs = _avg_deltas(sector_loss.per_lap)
        lines.append("")
        lines.append(
            f"Средние дельты: S1 {_fmt_delta(avgs['s1_delta'])} · "
            f"S2 {_fmt_delta(avgs['s2_delta'])} · "
            f"S3 {_fmt_delta(avgs['s3_delta'])} · "
            f"итог {_fmt_delta(avgs['total_delta'])}"
        )
        if sector_loss.worst_sector:
            lines.append(
                f"Худший сектор: **S{sector_loss.worst_sector}** "
                f"(в среднем {_fmt_delta(sector_loss.worst_sector_avg_delta)} с)"
            )
        if sector_loss.summary:
            lines.append("")
            lines.append(f"Итог: {sector_loss.summary}")
    lines.append("")

    # --- Итоговый сетап ---
    n_params = sum(len(sec.params) for sec in tuned_setup.sections)
    if tuned_path:
        lines.append(f"Tuned setup сохранён: `{tuned_path}` ({n_params} параметров)")
    else:
        lines.append(f"Правки не применялись ({n_params} параметров в сетапе)")

    return "\n".join(lines)


def render_json_report(
    profile: DriverStyleProfile,
    recs: list[SetupRecommendation],
    setup: SetupFile,
    tuned_setup: SetupFile,
    tuned_path: Optional[str],
    sector_loss: Optional[SectorLossReport] = None,
) -> str:
    """Собрать JSON-отчёт (ensure_ascii=False, indent=2).

    Ключи: summary, symptoms, recommendations, tuned_setup_path и,
    если sector_loss непустой, — sector_loss (best_total, worst_sector,
    per_lap, summary и лучшие времена секторов). При None/пустом
    sector_loss ключ не добавляется (обратная совместимость).
    """
    payload = {
        "summary": profile.summary,
        "symptoms": {
            "balance": profile.cornering.balance,
            "understeer_count": profile.cornering.understeer_count,
            "oversteer_count": profile.cornering.oversteer_count,
            "lockup_count": profile.braking.lockup_count,
            "wheelspin_count": profile.exit.wheelspin_count,
            "avg_spread": profile.tires.avg_spread,
        },
        "recommendations": [
            {
                "category": r.category,
                "section": r.section,
                "key": r.key,
                "before": r.before,
                "after": r.after,
                "delta": r.delta,
                "reason": r.reason,
                "priority": r.priority,
                "expected_effect": r.expected_effect,
            }
            for r in recs
        ],
        "tuned_setup_path": tuned_path,
    }
    if not _sector_loss_is_empty(sector_loss):
        assert sector_loss is not None
        payload["sector_loss"] = {
            "best_lap_number": sector_loss.best_lap_number,
            "best_total": sector_loss.best_total,
            "best_s1": sector_loss.best_s1,
            "best_s2": sector_loss.best_s2,
            "best_s3": sector_loss.best_s3,
            "worst_sector": sector_loss.worst_sector,
            "worst_sector_avg_delta": sector_loss.worst_sector_avg_delta,
            "summary": sector_loss.summary,
            "per_lap": [
                {
                    "lap_number": loss.lap_number,
                    "s1_delta": loss.s1_delta,
                    "s2_delta": loss.s2_delta,
                    "s3_delta": loss.s3_delta,
                    "total_delta": loss.total_delta,
                }
                for loss in sector_loss.per_lap
            ],
        }
    return json.dumps(payload, ensure_ascii=False, indent=2)
