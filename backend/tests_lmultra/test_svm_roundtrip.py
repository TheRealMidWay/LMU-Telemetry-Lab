"""Регрессионные тесты round-trip .svm на РЕАЛЬНЫХ фикстурах LMU (Phase 3).

Проверяем идемпотентность: parse(generate(parse(text))) == parse(text)
на живых файлах fixtures/setup_1.2.svm и setup_1.4.svm:
  - сохранение шапки (VehicleClassSetting/UpgradeSetting/комментарии);
  - сохранение 15 секций реального формата LMU в правильном порядке;
  - сохранение значений 'value//stringValue' ЦЕЛИКОМ (// — разделитель);
  - идентичная структура секций/ключей у 1.2 и 1.4 (различаются только значения).
"""

from __future__ import annotations

from pathlib import Path

from lmultra.adapters.svm import (
    SECTION_ORDER,
    generate_svm,
    get_param,
    load_svm,
    parse_svm,
    set_param,
)


def test_real_svm_12_roundtrip_idempotent():
    """load_svm(setup_1.2.svm) → generate_svm() → parse_svm() == оригинал.

    Проверяем ВСЕ секции/ключи/значения, включая '//' разделитель.
    """
    # Читаем фикстуру 1.2
    path_12 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.2.svm"
    assert path_12.exists(), f"фикстура не найдена: {path_12}"
    setup_orig = load_svm(path_12)

    # Round-trip: serialize -> parse
    text = generate_svm(setup_orig)
    setup_rt = parse_svm(text)

    # Сравниваем шапку (если есть)
    assert setup_rt.header == setup_orig.header, "шапка не совпала после round-trip"

    # Сравниваем секции (имена и порядок)
    assert [s.name for s in setup_rt.sections] == [
        s.name for s in setup_orig.sections
    ], "порядок секций изменился"

    # Сравниваем параметры каждой секции (ключи и значения ЦЕЛИКОМ)
    for orig_sec, rt_sec in zip(setup_orig.sections, setup_rt.sections):
        assert rt_sec.name == orig_sec.name
        # Ключи в исходном порядке (dict сохраняет порядок вставки)
        assert list(rt_sec.params.keys()) == list(
            orig_sec.params.keys()
        ), f"ключи секции {orig_sec.name} изменились"
        # Значения ЦЕЛИКОМ (включая 'value//stringValue')
        assert rt_sec.params == orig_sec.params, (
            f"значения секции {orig_sec.name} изменились после round-trip"
        )


def test_real_svm_14_roundtrip_idempotent():
    """То же для фикстуры 1.4: load_svm → generate_svm → parse_svm == оригинал."""
    path_14 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.4.svm"
    assert path_14.exists(), f"фикстура не найдена: {path_14}"
    setup_orig = load_svm(path_14)

    text = generate_svm(setup_orig)
    setup_rt = parse_svm(text)

    # Шапка
    assert setup_rt.header == setup_orig.header

    # Секции (имена и порядок)
    assert [s.name for s in setup_rt.sections] == [
        s.name for s in setup_orig.sections
    ]

    # Параметры (ключи и значения)
    for orig_sec, rt_sec in zip(setup_orig.sections, setup_rt.sections):
        assert rt_sec.name == orig_sec.name
        assert list(rt_sec.params.keys()) == list(orig_sec.params.keys())
        assert rt_sec.params == orig_sec.params


def test_real_svm_preserves_stringvalue():
    """Значения 'value//stringValue' сохраняются ЦЕЛИКОМ (// — разделитель).

    Проверяем конкретные примеры из фикстур 1.4:
      RearBrakeSetting == "56//43.0:57.0"
      RWSetting == "23//8.8 deg"
      CamberSetting (FL) == "12//-2.20 deg"
    """
    path_14 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.4.svm"
    setup = load_svm(path_14)

    # CONTROLS.RearBrakeSetting
    assert get_param(setup, "CONTROLS", "RearBrakeSetting") == "56//43.0:57.0"

    # REARWING.RWSetting
    assert get_param(setup, "REARWING", "RWSetting") == "23//8.8 deg"

    # FRONTLEFT.CamberSetting
    assert get_param(setup, "FRONTLEFT", "CamberSetting") == "12//-2.20 deg"

    # GENERAL.FuelSetting
    assert get_param(setup, "GENERAL", "FuelSetting") == "84//0.85"

    # SUSPENSION.FrontAntiSwaySetting
    assert get_param(setup, "SUSPENSION", "FrontAntiSwaySetting") == "7//P3 20x2mm"


def test_real_svm_15_sections():
    """Оба файла (1.2 и 1.4) имеют ровно 15 секций в эталонном порядке.

    Эталонный порядок из FORMAT_MAP.md §4.2 / SVM_MAPPING:
    GENERAL, LEFTFENDER, RIGHTFENDER, FRONTWING, REARWING, BODYAERO,
    SUSPENSION, CONTROLS, ENGINE, DRIVELINE, FRONTLEFT, FRONTRIGHT,
    REARLEFT, REARRIGHT, BASIC.
    """
    # Фикстура 1.2
    path_12 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.2.svm"
    setup_12 = load_svm(path_12)
    names_12 = [s.name for s in setup_12.sections]
    assert len(names_12) == 15, f"setup_1.2.svm: ожидалось 15 секций, получено {len(names_12)}"
    assert names_12 == SECTION_ORDER, (
        f"setup_1.2.svm: порядок секций не совпал с эталонным {SECTION_ORDER}"
    )

    # Фикстура 1.4
    path_14 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.4.svm"
    setup_14 = load_svm(path_14)
    names_14 = [s.name for s in setup_14.sections]
    assert len(names_14) == 15, f"setup_1.4.svm: ожидалось 15 секций, получено {len(names_14)}"
    assert names_14 == SECTION_ORDER, (
        f"setup_1.4.svm: порядок секций не совпал с эталонным {SECTION_ORDER}"
    )


def test_real_svm_header_preserved():
    """Шапка обоих файлов содержит VehicleClassSetting и UpgradeSetting
    и строку '//Note: settings commented out if using the default'."""
    # 1.2
    path_12 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.2.svm"
    setup_12 = load_svm(path_12)
    header_12 = "\n".join(setup_12.header)
    assert "VehicleClassSetting" in header_12
    assert "UpgradeSetting" in header_12
    assert "//Note: settings commented out if using the default" in header_12

    # 1.4
    path_14 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.4.svm"
    setup_14 = load_svm(path_14)
    header_14 = "\n".join(setup_14.header)
    assert "VehicleClassSetting" in header_14
    assert "UpgradeSetting" in header_14
    assert "//Note: settings commented out if using the default" in header_14


def test_svm_12_vs_14_same_structure():
    """Оба файла парсятся в идентичный набор секций/ключей.

    Различаться могут только ЗНАЧЕНИЯ параметров; структура (имена секций,
    порядок секций, имена ключей в каждой секции) — идентична.
    """
    path_12 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.2.svm"
    path_14 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.4.svm"
    setup_12 = load_svm(path_12)
    setup_14 = load_svm(path_14)

    # Одинаковое количество секций
    assert len(setup_12.sections) == len(setup_14.sections)

    # Одинаковые имена секций в одинаковом порядке
    names_12 = [s.name for s in setup_12.sections]
    names_14 = [s.name for s in setup_14.sections]
    assert names_12 == names_14, f"имена секций различаются: {names_12} vs {names_14}"

    # Для каждой секции — одинаковые ключи (порядок может отличаться,
    # но набор ключей должен совпадать)
    for sec_12, sec_14 in zip(setup_12.sections, setup_14.sections):
        assert sec_12.name == sec_14.name
        keys_12 = set(sec_12.params.keys())
        keys_14 = set(sec_14.params.keys())
        assert keys_12 == keys_14, (
            f"набор ключей секции {sec_12.name} различается: "
            f"{sorted(keys_12)} vs {sorted(keys_14)}"
        )


def test_svm_set_param_preserves_stringvalue():
    """set_param сохраняет значение ЦЕЛИКОМ (включая '//' хвост).

    Проверяем, что set_param не ломает 'value//stringValue' формат.
    """
    path_14 = Path(__file__).resolve().parents[1] / "fixtures" / "setup_1.4.svm"
    setup = load_svm(path_14)

    # Устанавливаем новое значение с '//' разделителем
    set_param(setup, "REARWING", "RWSetting", "25//9.2 deg")
    assert get_param(setup, "REARWING", "RWSetting") == "25//9.2 deg"

    # Round-trip после изменения
    text = generate_svm(setup)
    setup_rt = parse_svm(text)
    assert get_param(setup_rt, "REARWING", "RWSetting") == "25//9.2 deg"


def test_svm_generate_from_scratch():
    """generate_svm на пустом SetupFile produces минимальный валидный .svm.

    Проверяем, что генератор корректно обрабатывает случай без шапки.
    """
    from lmultra.models import SetupFile, SetupSection

    setup = SetupFile(
        car="Test Car",
        track="Test Track",
        sections=[
            SetupSection(name="GENERAL", params={"Notes": '"test"'}),
            SetupSection(name="SUSPENSION", params={"FrontAntiSwaySetting": "7//stiff"}),
        ],
    )

    text = generate_svm(setup)

    # Проверяем наличие основных элементов
    assert "// Car: Test Car" in text
    assert "// Track: Test Track" in text
    assert "[GENERAL]" in text
    assert "[SUSPENSION]" in text
    assert 'Notes="test"' in text
    assert "FrontAntiSwaySetting=7//stiff" in text

    # Round-trip
    setup_rt = parse_svm(text)
    assert setup_rt.car == "Test Car"
    assert setup_rt.track == "Test Track"
    assert len(setup_rt.sections) == 2
    assert get_param(setup_rt, "SUSPENSION", "FrontAntiSwaySetting") == "7//stiff"