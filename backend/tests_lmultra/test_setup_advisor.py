"""Тесты Setup Recommendation Engine (Шаг 3).

Детерминированные: профиль стиля вождения строится ВРУЧНУЮ через
dataclass-ы telemetry_analyzer, сетап — через generate_synthetic_svm().
Тестируют матрицу правил, патчер, форматирование дельт, отчёты и CLI.
"""

from __future__ import annotations

import json

from lmultra.adapters.svm import generate_svm, get_param, parse_svm
from lmultra.cli import main
from lmultra.report import render_json_report, render_markdown_report
from lmultra.setup_advisor import (
    _apply_delta,
    _to_float,
    apply_and_save_tuned,
    patch_setup,
    recommend_setup,
)
from lmultra.synthetic.generator import generate_synthetic_svm
from lmultra.telemetry_analyzer import (
    BrakingMetrics,
    CorneringMetrics,
    DriverStyleProfile,
    ExitMetrics,
    TireMetrics,
)


# ---------------------------------------------------------------------------
# Хелпер: ручной профиль стиля вождения
# ---------------------------------------------------------------------------


def _make_profile(
    balance: str = "neutral",
    lockup_count: int = 0,
    wheelspin_count: int = 0,
    avg_spread: float = 0.0,
    understeer_count: int = 0,
    oversteer_count: int = 0,
) -> DriverStyleProfile:
    """DriverStyleProfile с заданными симптомами (остальное — дефолты)."""
    return DriverStyleProfile(
        braking=BrakingMetrics(lockup_count=lockup_count),
        cornering=CorneringMetrics(
            balance=balance,
            understeer_count=understeer_count,
            oversteer_count=oversteer_count,
        ),
        exit=ExitMetrics(wheelspin_count=wheelspin_count),
        tires=TireMetrics(avg_spread=avg_spread),
    )


# ---------------------------------------------------------------------------
# A) balance == 'understeer'
# ---------------------------------------------------------------------------


def test_understeer_triggers_rear_arb_up():
    profile = _make_profile(balance="understeer", understeer_count=2)
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)

    rear_arb = [r for r in recs if r.section == "Suspension" and r.key == "RearARB"]
    assert len(rear_arb) == 1
    r = rear_arb[0]
    assert r.delta == "+1"
    assert r.priority == 10
    assert r.category == "balance"
    assert r.before == "4"   # синтетика: RearARB=4
    assert r.after == "5"    # 4 + 1


# ---------------------------------------------------------------------------
# B) balance == 'oversteer'
# ---------------------------------------------------------------------------


def test_oversteer_triggers_rear_arb_down():
    profile = _make_profile(balance="oversteer", oversteer_count=2)
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)

    rear_arb = [r for r in recs if r.section == "Suspension" and r.key == "RearARB"]
    assert len(rear_arb) == 1
    assert rear_arb[0].delta == "-1"
    assert rear_arb[0].priority == 10
    assert rear_arb[0].before == "4"
    assert rear_arb[0].after == "3"


# ---------------------------------------------------------------------------
# C) braking.lockup_count > 0
# ---------------------------------------------------------------------------


def test_lockup_moves_brake_bias_rearward():
    profile = _make_profile(balance="neutral", lockup_count=3)
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)

    bias = [r for r in recs if r.section == "Brakes" and r.key == "BrakeBias"]
    assert len(bias) == 1
    r = bias[0]
    assert r.category == "braking"
    assert r.priority == 20
    assert r.before == "56"  # синтетика: BrakeBias=56
    assert r.after == "54"   # 56 - 2


# ---------------------------------------------------------------------------
# D) exit.wheelspin_count > 0
# ---------------------------------------------------------------------------


def test_wheelspin_reduces_diff_power():
    profile = _make_profile(balance="neutral", wheelspin_count=2)
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)

    diff = [r for r in recs if r.section == "Differential" and r.key == "DiffPower"]
    assert len(diff) == 1
    assert diff[0].delta == "-5"
    assert diff[0].category == "exit"
    assert diff[0].priority == 30
    assert diff[0].before == "55"  # синтетика: DiffPower=55
    assert diff[0].after == "50"   # 55 - 5


# ---------------------------------------------------------------------------
# Сортировка по приоритету
# ---------------------------------------------------------------------------


def test_priority_sorted():
    profile = _make_profile(
        balance="understeer",
        lockup_count=1,
        wheelspin_count=1,
    )
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)

    assert len(recs) > 0
    # первый rec — balance (priority 10)
    assert recs[0].priority == 10
    assert recs[0].category == "balance"
    # список отсортирован по приоритету (возрастание)
    priorities = [r.priority for r in recs]
    assert priorities == sorted(priorities)


# ---------------------------------------------------------------------------
# нейтральный профиль -> пусто
# ---------------------------------------------------------------------------


def test_neutral_returns_empty():
    profile = _make_profile(
        balance="neutral",
        lockup_count=0,
        wheelspin_count=0,
        avg_spread=0.0,
    )
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)
    assert recs == []


# ---------------------------------------------------------------------------
# patch_setup не мутирует оригинал
# ---------------------------------------------------------------------------


def test_patch_does_not_mutate_original():
    setup = generate_synthetic_svm()
    profile = _make_profile(balance="understeer", understeer_count=2)
    recs = recommend_setup(profile, setup)
    tuned = patch_setup(setup, recs)

    # оригинальный setup не изменён
    assert get_param(setup, "Suspension", "FrontARB") == "5"
    # копия изменена (understeer: FrontARB delta -1 -> 4)
    assert get_param(tuned, "Suspension", "FrontARB") == "4"
    # это разные объекты
    assert tuned is not setup


# ---------------------------------------------------------------------------
# round-trip: patched -> generate_svm -> parse_svm
# ---------------------------------------------------------------------------


def test_patch_round_trip():
    setup = generate_synthetic_svm()
    profile = _make_profile(balance="oversteer", oversteer_count=2)
    recs = recommend_setup(profile, setup)
    tuned = patch_setup(setup, recs)

    text = generate_svm(tuned)
    reparsed = parse_svm(text)

    for rec in recs:
        assert get_param(reparsed, rec.section, rec.key) == rec.after


# ---------------------------------------------------------------------------
# форматирование дельт
# ---------------------------------------------------------------------------


def test_numeric_formatting():
    assert _apply_delta("56", -2) == "54"
    assert _apply_delta("-3.2", -0.3) == "-3.5"
    assert _apply_delta("0.10", 0.05) == "0.15"
    assert _apply_delta("Medium", 1) == "Medium"

    # _to_float
    assert _to_float("56") == 56.0
    assert _to_float("-3.2") == -3.2
    assert _to_float("Medium") is None


# ---------------------------------------------------------------------------
# отчёты
# ---------------------------------------------------------------------------


def test_report_top5_and_before_after():
    profile = _make_profile(
        balance="understeer",
        understeer_count=2,
        lockup_count=1,
        wheelspin_count=1,
    )
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)
    tuned = patch_setup(setup, recs)
    tuned_path = "out/Hypercar_Le_Mans_tuned.svm"

    md = render_markdown_report(profile, recs, setup, tuned, tuned_path)
    assert "Топ-5" in md
    assert "Было" in md
    assert "Стало" in md

    json_s = render_json_report(profile, recs, setup, tuned, tuned_path)
    data = json.loads(json_s)
    assert "recommendations" in data
    assert isinstance(data["recommendations"], list)
    assert len(data["recommendations"]) == len(recs)


def test_report_empty_recs():
    profile = _make_profile(balance="neutral")
    setup = generate_synthetic_svm()
    recs = recommend_setup(profile, setup)
    tuned = patch_setup(setup, recs)

    md = render_markdown_report(profile, recs, setup, tuned, None)
    assert "Рекомендации" in md
    assert "Правок не требуется" in md

    json_s = render_json_report(profile, recs, setup, tuned, None)
    data = json.loads(json_s)
    assert data["recommendations"] == []
    assert data["tuned_setup_path"] is None


# ---------------------------------------------------------------------------
# apply_and_save_tuned
# ---------------------------------------------------------------------------


def test_apply_and_save_tuned(tmp_path):
    setup = generate_synthetic_svm()
    profile = _make_profile(balance="understeer", understeer_count=2)
    recs = recommend_setup(profile, setup)
    out_path = tmp_path / "tuned.svm"

    result = apply_and_save_tuned(setup, recs, out_path)
    assert result == str(out_path)
    assert out_path.exists()

    # прочитанный файл совпадает с patched-сетапом
    loaded = parse_svm(out_path.read_text(encoding="utf-8"))
    assert get_param(loaded, "Suspension", "RearARB") == "5"


# ---------------------------------------------------------------------------
# CLI (прямой вызов main, НЕ subprocess)
# ---------------------------------------------------------------------------


def test_cli_main_mock_neutral(tmp_path):
    rc = main(["--out", str(tmp_path)])
    assert rc == 0
    assert (tmp_path / "report.md").exists()
    assert (tmp_path / "report.json").exists()
    # neutral без правок -> _tuned.svm НЕ создан
    assert list(tmp_path.glob("*_tuned.svm")) == []


def test_cli_main_understeer_creates_tuned(tmp_path):
    rc = main(["--style", "understeer", "--out", str(tmp_path)])
    assert rc == 0
    assert (tmp_path / "report.md").exists()
    assert (tmp_path / "report.json").exists()
    # understeer -> есть правки -> создан tuned-файл
    tuned_files = list(tmp_path.glob("*_tuned.svm"))
    assert len(tuned_files) == 1
    assert tuned_files[0].name == "Hypercar_Le_Mans_tuned.svm"
