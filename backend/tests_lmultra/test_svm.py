"""Тесты адаптера .svm: round-trip, set/get, толерантность парсера.

Phase 3: адаптированы под РЕАЛЬНЫЙ формат LMU (value//stringValue).
"""

from __future__ import annotations

from lmultra.adapters.svm import (
    generate_svm,
    get_param,
    parse_svm,
    set_param,
)
from lmultra.models import SetupFile, SetupSection
from lmultra.synthetic.generator import generate_synthetic_svm


def test_round_trip_preserves_structure(sample_setup):
    """parse_svm(generate_svm(x)) == x: секции, ключи, значения, порядок.

    Phase 3: проверяем ВСЕ элементы, включая шапку (header) и значения
    с '//' разделителем (value//stringValue).
    """
    text = generate_svm(sample_setup)
    parsed = parse_svm(text)

    assert parsed.car == sample_setup.car
    assert parsed.track == sample_setup.track
    # Phase 3: шапка тоже должна сохраняться
    assert parsed.header == sample_setup.header

    assert [s.name for s in parsed.sections] == [
        s.name for s in sample_setup.sections
    ]
    for orig, rt in zip(sample_setup.sections, parsed.sections):
        assert rt.name == orig.name
        # dict сохраняет порядок вставки — сравниваем и ключи, и значения
        assert list(rt.params.keys()) == list(orig.params.keys())
        # Значения ЦЕЛИКОМ (включая 'value//stringValue')
        assert rt.params == orig.params


def test_set_param_creates_and_updates(sample_setup):
    """set_param меняет существующий ключ и создает новый при отсутствии.

    Phase 3: значения могут быть как одиночными ('58'), так и полными
    ('58//43.0:57.0'); set_param сохраняет строку ЦЕЛИКОМ.
    """
    # Изменение существующего параметра (одиночное значение).
    set_param(sample_setup, "Brakes", "BrakeBias", "58")
    assert get_param(sample_setup, "Brakes", "BrakeBias") == "58"

    # Новый ключ в существующей секции (полное значение с '//' разделителем).
    set_param(sample_setup, "Brakes", "BrakeDuct", "Rear//Upper")
    assert get_param(sample_setup, "Brakes", "BrakeDuct") == "Rear//Upper"

    # Новая секция создается автоматически.
    set_param(sample_setup, "NewSection", "Key1", "Value1//desc")
    assert get_param(sample_setup, "NewSection", "Key1") == "Value1//desc"

    # Round-trip после изменений сохраняет новые данные.
    parsed = parse_svm(generate_svm(sample_setup))
    assert get_param(parsed, "Brakes", "BrakeBias") == "58"
    assert get_param(parsed, "NewSection", "Key1") == "Value1//desc"


def test_get_param_missing_returns_none(sample_setup):
    assert get_param(sample_setup, "Suspension", "NoSuchKey") is None
    assert get_param(sample_setup, "NoSuchSection", "Key") is None


def test_parse_tolerant_of_comments_blanks_and_whitespace():
    """Парсер терпим к комментариям, пустым строкам, пробелам/табам.

    Phase 3: внутри секций '//' — разделитель value//stringValue, а НЕ
    комментарий; в шапке '//...' — комментарии.
    """
    text = """
// Car: Prototype
# Track: Test Circuit

   [Suspension]
	FrontARB = 5   // stiff bar
   RearARB=3//medium
	# comment line inside section

[  Aerodynamics  ]
RearWing = 7
"""
    setup = parse_svm(text)
    assert setup.car == "Prototype"
    assert setup.track == "Test Circuit"
    # Phase 3: legacy-формат 'Key = Value // comment' отбрасывает inline-хвост;
    # секции создаются только при явных [Name] (или при orphan-ключе).
    assert [s.name for s in setup.sections] == ["Suspension", "Aerodynamics"]
    # 'FrontARB = 5   // stiff bar' -> '5' (inline comment отброшен)
    assert get_param(setup, "Suspension", "FrontARB") == "5"
    # 'RearARB=3//medium' -> '3//medium' (value//stringValue сохранено)
    assert get_param(setup, "Suspension", "RearARB") == "3//medium"
    assert get_param(setup, "Aerodynamics", "RearWing") == "7"


def test_parse_unknown_sections_do_not_break():
    """Незнакомые секции/ключи не ломают парсер, сохраняются как есть.

    Phase 3: unrecognized-строки молча пропускаются (толерантность).
    """
    text = """
[XylophoneSettings]
BlopFactor = 42
MysteryKey =

[Wheels]
FrontLeftPressure = 26.0
"""
    setup = parse_svm(text, car="Car", track="Track")
    names = [s.name for s in setup.sections]
    assert "XylophoneSettings" in names
    assert "Wheels" in names
    assert get_param(setup, "XylophoneSettings", "BlopFactor") == "42"
    # Пустое значение — допустимо.
    assert get_param(setup, "XylophoneSettings", "MysteryKey") == ""


def test_parse_key_value_before_section_goes_to_header():
    """Key=Value до первой секции попадает в шапку (header).

    Phase 3: строки ДО первой [секции] сохраняются в setup.header;
    секции создаются только явными [Name]-строками.
    """
    text = "GlobalTune = 1\n[Suspension]\nFrontARB = 5\n"
    setup = parse_svm(text)
    assert "GlobalTune = 1" in setup.header
    assert [s.name for s in setup.sections] == ["Suspension"]
    assert get_param(setup, "Suspension", "FrontARB") == "5"


def test_generate_svm_serializes_minimal_setup():
    """generate_svm сериализует SetupFile в валидный .svm текст.

    Phase 3: шапка (header) опциональна; если car/track заданы,
    сериализуем '// Car: ...' / '// Track: ...'.
    """
    setup = SetupFile(
        car="C",
        track="T",
        sections=[SetupSection(name="S", params={"A": "1//desc"})],
    )
    text = generate_svm(setup)
    assert "[S]" in text
    assert "A=1//desc" in text
    assert parsed_ok(parse_svm(text), setup)


def parsed_ok(parsed: SetupFile, original: SetupFile) -> bool:
    """Сравнить два SetupFile по car/track/sections (Phase 3: + header)."""
    return (
        parsed.car == original.car
        and parsed.track == original.track
        and parsed.header == original.header
        and [s.name for s in parsed.sections]
        == [s.name for s in original.sections]
    )
