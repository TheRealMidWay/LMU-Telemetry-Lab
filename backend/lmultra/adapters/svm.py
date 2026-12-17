"""Адаптер текстовых .svm сетапов Le Mans Ultimate (Phase 3: реальный формат).

Формат (текстовый, НЕ бинарный), как в живых файлах LMU (fixtures/setup_*.svm):

  1. Шапка (до первой [секции]):
       VehicleClassSetting="GT3 McLaren_720S_LMGT3_Evo WEC2025"
       UpgradeSetting=(532740,0,0,0)
       //VEH=...            <- в шапке // означает КОММЕНТАРИЙ
       //UpgradeClass=
       //Position lights=0
       //BOP=...  //AI Tweaks=...  //Estimates=...
       //Gear ratios=...  //Atmos Conditions=...
       //Note: settings commented out if using the default
  2. Ровно 15 секций в порядке: GENERAL, LEFTFENDER, RIGHTFENDER,
     FRONTWING, REARWING, BODYAERO, SUSPENSION, CONTROLS, ENGINE,
     DRIVELINE, FRONTLEFT, FRONTRIGHT, REARLEFT, REARRIGHT, BASIC.
  3. Значения параметров: Key=value//stringValue, где // — РАЗДЕЛИТЕЛЬ
     value и человекочитаемого stringValue, а НЕ комментарий:
       RWSetting=23//8.8 deg
       FuelSetting=84//0.85
       CamberSetting=12//-2.20 deg
       RearBrakeSetting=56//43.0:57.0
     stringValue может содержать пробелы, скобки, '%', 'deg', запятые —
     round-trip обязан его сохранять ЦЕЛИКОМ.

Round-trip идемпотентен: parse(generate(parse(text))) == parse(text)
и generate(parse(generate(setup))) == generate(setup); порядок строк
шапки, секций и ключей внутри секций сохраняется ровно.

Парсер также толерантен к "учебному" упрощённому формату (# / inline-
комментарии, лишние пробелы): он по-прежнему не падает на незнакомых
ключках/секциях и сохраняет их как есть.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

from lmultra.models import SetupFile, SetupSection

PathLike = Union[str, Path]

# Разделитель value//stringValue в реальном формате .svm (// НЕ комментарий).
_VALUE_SEP = "//"

# Метаданные в комментариях упрощённого формата: "// Car: ..." / "# Track: ...".
_META_RE = re.compile(
    r"^\s*(?://|#)\s*(Car|Track)\s*:\s*(.+?)\s*$", re.IGNORECASE
)

# Секция реального формата .svm: ровно 15, в этом порядке.
SECTION_ORDER: list[str] = [
    "GENERAL",
    "LEFTFENDER",
    "RIGHTFENDER",
    "FRONTWING",
    "REARWING",
    "BODYAERO",
    "SUSPENSION",
    "CONTROLS",
    "ENGINE",
    "DRIVELINE",
    "FRONTLEFT",
    "FRONTRIGHT",
    "REARLEFT",
    "REARRIGHT",
    "BASIC",
]


def _split_key_value(line: str) -> tuple[str, str] | None:
    """Разобрать строку 'Key=***' в (key, value); None, если строки нет.

    Value — ВСЯ правая часть после ПЕРВОГО '=' (включая '//' хвост
    'value//stringValue' и кавычки/скобки/пробелы/проценты/запятые).
    Пробелы вокруг '=' и по краям value обрезаются; '//' НЕ отрезается.

    Legacy 'Key = Value // comment': inline-хвост после ' //' (пробел + //)
    отрезается ('5   // stiff bar' -> '5'); реальный 'Key=value//
    stringValue' (без пробела перед //) сохраняется ЦЕЛИКОМ.
    """
    if "=" not in line:
        return None
    key, _, value = line.partition("=")
    key = key.strip()
    if not key:
        return None
    value = value.strip()
    # Inline-комментарий legacy-формата: отрезаем всё, начиная с ' //'.
    cut = value.find(" //")
    if cut != -1:
        value = value[:cut].strip()
    return key, value


def _is_header_comment(line: str) -> bool:
    """Строка шапки-комментария: начинается с '//' (или '#') после strip."""
    s = line.strip()
    return s.startswith("//") or s.startswith("#")


def parse_svm(text: str, car: str = "", track: str = "") -> SetupFile:
    """Разобрать текст .svm в SetupFile.

    Phase 3 (реальный формат LMU):
      - строки ДО первой [секции] сохраняются в setup.header ЦЕЛИКОМ
        (в исходном порядке): VehicleClassSetting=.../UpgradeSetting=...,
        //...-комментарии шапки; пустые строки шапки отбрасываются;
      - внутри секций 'Key=value//stringValue' сохраняет ПОЛНУЮ строку
        значения ('value//stringValue'), // — разделитель, не комментарий;
      - '[...]' — новая секция; строки-комментарии внутри секций
        ('//...' целиком) игнорируются (в живых фикстурах их нет);
      - unrecognized строки молча пропускаются (толерантность).

    Legacy-режим (упрощённый формат, как в test_svm.py): строки вида
    'Key = Value // inline comment' и '# comment line' обрабатываются
    мягко — inline-хвост после первого ' //' отбрасывается, метаданные
    '// Car: X' / '# Track: Y' задают car/track (переопределяют
    аргументы) и при этом НЕ дублируются в header. Real-строки
    ('Key=value//string') при этом сохраняются полностью, поэтому оба
    формата поддерживаются одновременно.
    """
    setup = SetupFile(car=car, track=track)
    current: Optional[SetupSection] = None
    in_header = True

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue

        if in_header:
            # Шапка: до первой секции. Сохраняем строки как есть.
            if line.startswith("[") and line.endswith("]"):
                in_header = False
                # fallthrough к обработке секции ниже
            else:
                # Метаданные в упрощённом формате: "// Car: X" / "# Track: Y"
                meta = _META_RE.match(line)
                if meta:
                    kind = meta.group(1).lower()
                    value = meta.group(2).strip()
                    if kind == "car":
                        setup.car = value
                    else:
                        setup.track = value
                else:
                    setup.header.append(line)
                continue

        # Обработка секции (текущая строка — не шапка)
        if line.startswith("[") and line.endswith("]"):
            current = SetupSection(name=line[1:-1].strip())
            setup.sections.append(current)
            continue

        # Строка-комментарий внутри секции: '//...' или '#...' целиком
        if _is_header_comment(line):
            # Игнорируем (в живых фикстурах таких нет, но предусмотрены)
            continue

        # Попытка разобрать как Key=value (включая value//stringValue)
        kv = _split_key_value(line)
        if kv:
            key, value = kv
            current.params[key] = value
            continue

        # unrecognized line shape -> игнорируем (толерантность)

    return setup


def load_svm(path: PathLike) -> SetupFile:
    """Прочитать .svm файл с диска и вернуть SetupFile."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return parse_svm(text)


def generate_svm(setup: SetupFile) -> str:
    """Сериализовать SetupFile обратно в текст .svm (Phase 3 реальный формат).

    Порядок: строки шапки (setup.header) в сохранённом порядке, затем
    пустая строка, затем секции '[Name]' + 'Key=value' в порядке вставки,
    пустая строка между секциями. Значения хранятся ЦЕЛИКОМ (включая
    'value//stringValue'), поэтому round-trip идемпотентен.

    Если setup.header пуст, но заданы car/track (legacy), сериализуем
    упрощённые строки '// Car: ...' / '// Track: ...'.
    """
    lines: list[str] = []

    # Шапка: либо явный список строк (Phase 3), либо legacy car/track
    if setup.header:
        lines.extend(setup.header)
    elif setup.car or setup.track:
        if setup.car:
            lines.append(f"// Car: {setup.car}")
        if setup.track:
            lines.append(f"// Track: {setup.track}")

    # Пустая строка между шапкой и первой секцией (если шапка есть)
    if lines:
        lines.append("")

    # Секции
    for section in setup.sections:
        lines.append(f"[{section.name}]")
        for key, value in section.params.items():
            lines.append(f"{key}={value}")
        lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def save_svm(setup: SetupFile, path: PathLike) -> Path:
    """Записать SetupFile в .svm файл (создает родительские папки)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(generate_svm(setup), encoding="utf-8")
    return p


def get_param(setup: SetupFile, section: str, key: str) -> Optional[str]:
    """Значение параметра; None, если секции или ключа нет.

    Возвращает value ЦЕЛИКОМ (включая '//' хвост 'value//stringValue').
    """
    for sec in setup.sections:
        if sec.name == section:
            return sec.params.get(key)
    return None


def set_param(setup: SetupFile, section: str, key: str, value: str) -> SetupFile:
    """Добавить/изменить параметр; при отсутствии секции — создать ее.

    Value может быть как одиночным ('56'), так и полным ('56//43.0:57.0');
    set_param сохраняет строку ЦЕЛИКОМ без разбора на value/stringValue.

    Мутирует и возвращает тот же SetupFile (удобно для цепочек).
    """
    for sec in setup.sections:
        if sec.name == section:
            sec.params[key] = value
            return setup
    new_section = SetupSection(name=section, params={key: value})
    setup.sections.append(new_section)
    return setup