"""Setup Recommendation Engine (LMUltra, Шаг 3).

Сопоставляет симптомы из ``DriverStyleProfile`` (telemetry_analyzer) с
конкретными правками сетапа и возвращает отсортированный по приоритету
список ``SetupRecommendation``.

Матрица правил (категории):
  * balance   — поворачиваемость (understeer / oversteer);
  * braking   — блокировки колёс при торможении;
  * exit      — пробуксовки на выходе из поворота;
  * tires     — разброс температур шин (outer - inner).

Каждая правка формируется через ``get_param`` (текущее значение 'before')
и ``_apply_delta` (новое значение 'after') из adapters.svm. Функция
``recommend_setup`` НЕ мутирует переданный ``SetupFile``; мутация происходит
только в ``patch_setup`` на глубокой копии.

Только stdlib (dataclasses / copy / typing); никаких внешних зависимостей.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Optional

from lmultra.adapters.svm import get_param, save_svm, set_param
from lmultra.models import SetupFile
from lmultra.telemetry_analyzer import DriverStyleProfile


# ---------------------------------------------------------------------------
# Dataclass результата
# ---------------------------------------------------------------------------


@dataclass
class SetupRecommendation:
    """Одна рекомендация по настройке: симптом -> правка параметра.

    Поля:
      category        — 'balance' | 'braking' | 'exit' | 'tires';
      section         — имя секции .svm (Suspension / Brakes / ...);
      key             — ключ параметра (RearARB / BrakeBias / ...);
      before          — текущее значение (строка, как в .svm);
      after           — новое значение (строка, результат _apply_delta);
      delta           — человекочитаемое изменение ('+1', '-2', '-0.3', ...);
      reason          — объяснение со ссылкой на цифру телеметрии;
      priority        — меньше = важнее (1..N);
      expected_effect — ожидаемый эффект правки.
    """

    category: str = ""
    section: str = ""
    key: str = ""
    before: str = ""
    after: str = ""
    delta: str = ""
    reason: str = ""
    priority: int = 0
    expected_effect: str = ""


# ---------------------------------------------------------------------------
# Хелперы форматирования
# ---------------------------------------------------------------------------


def _to_float(value: str) -> Optional[float]:
    """float(value) или None, если значение не числовое (напр. 'Medium')."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _apply_delta(current: str, delta: float) -> str:
    """Применить числовую дельту к значению параметра, сохранив формат.

    Если ``current`` — число: new = current + delta; формат с сохранением
    числа знаков после запятой исходной строки (нет знаков ->
    int(round(new)) как str; иначе f"{new:.{n}f}"). Если ``current`` не
    число (напр. 'Medium', 'Front') — вернуть ``current`` без изменений.
    """
    num = _to_float(current)
    if num is None:
        return current
    new = num + delta
    if "." in current:
        decimals = len(current.split(".", 1)[1])
        return f"{new:.{decimals}f}"
    return str(int(round(new)))


def _rec(
    category: str,
    section: str,
    key: str,
    before: str,
    delta: float,
    reason: str,
    priority: int,
    expected_effect: str,
) -> SetupRecommendation:
    """Собрать SetupRecommendation из.before и числовой дельты."""
    return SetupRecommendation(
        category=category,
        section=section,
        key=key,
        before=before,
        after=_apply_delta(before, delta),
        delta=f"{delta:+g}",
        reason=reason,
        priority=priority,
        expected_effect=expected_effect,
    )


# ---------------------------------------------------------------------------
# Главная функция: матрица правил
# ---------------------------------------------------------------------------


def recommend_setup(
    profile: DriverStyleProfile, setup: SetupFile
) -> list[SetupRecommendation]:
    """Сформировать список рекомендаций по профилю стиля вождения.

    Читает симптомы из ``profile`` (cornering.balance, braking.lockup_count,
    exit.wheelspin_count, tires.avg_spread) и формирует правки через
    ``get_param(setup, section, key)`` (для 'before') и ``_apply_delta``
    (для 'after'). Результат отсортирован по ``priority`` (возрастание).

    НЕ мутирует переданный ``setup``. Если ключ параметра отсутствует в
    сетапе — соответствующая рекомендация пропускается (тихая толерантность
    к незнакомым .svm). При отсутствии симптомов返回列表为空 [].
    """
    recs: list[SetupRecommendation] = []

    def add(
        category: str,
        section: str,
        key: str,
        delta: float,
        reason: str,
        priority: int,
        expected_effect: str,
    ) -> None:
        before = get_param(setup, section, key)
        if before is None:
            # параметр отсутствует в этом сетапе — пропускаем правку
            return
        recs.append(
            _rec(category, section, key, before, delta, reason, priority, expected_effect)
        )

    balance = profile.cornering.balance

    # --- A) balance == 'understeer' -------------------------------------
    if balance == "understeer":
        add(
            "balance", "Suspension", "RearARB", 1,
            f"недостаточная поворачиваемость: yaw отстаёт от руля на "
            f"{profile.cornering.understeer_count} поворотах — усилим задний "
            f"стабилизатор для остроты морды",
            10, "острее вход в поворот, более нейтральный баланс",
        )
        add(
            "balance", "Suspension", "FrontARB", -1,
            "смягчим передний ARB — передок лучше цепляется на входе",
            11, "больше сцепления передка на входе, меньше недостаточной поворачиваемости",
        )
        add(
            "balance", "Suspension", "FrontRideHeight", -3,
            "увеличим rake (ниже перед/выше зад), сместим баланс вперёд",
            12, "понизить перед — увеличить rake, сместить баланс вперёд",
        )
        add(
            "balance", "Suspension", "RearRideHeight", 3,
            "увеличим rake (ниже перед/выше зад), сместим баланс вперёд",
            13, "приподнять зад — увеличить rake, сместить баланс вперёд",
        )
        add(
            "balance", "Aerodynamics", "RearWing", -1,
            "снизим заднюю прижимную силу",
            14, "меньше задней прижимной силы — меньше недоповорота на скорости",
        )
        add(
            "balance", "Tyres", "FrontCamber", -0.3,
            "больше отрицательного развала передка для цепкости в повороте",
            15, "больше отрицательного развала передка — больше сцепления в повороте",
        )

    # --- B) balance == 'oversteer' --------------------------------------
    elif balance == "oversteer":
        add(
            "balance", "Suspension", "RearARB", -1,
            f"избыточная поворачиваемость: yaw опережает руль на "
            f"{profile.cornering.oversteer_count} поворотах — смягчим задний ARB",
            10, "мягче задняя поперечная жёсткость — больше сцепления задней оси, меньше переизбытка поворачиваемости",
        )
        add(
            "balance", "Suspension", "FrontARB", 1,
            "усилим передний ARB — добавим сцепления передку для баланса",
            11, "жёстче передний ARB — больше сцепления передка для баланса",
        )
        add(
            "balance", "Aerodynamics", "RearWing", 1,
            "добавим заднюю прижимную силу",
            12, "больше задней прижимной силы — больше стабильности на скорости",
        )
        add(
            "balance", "Suspension", "FrontRideHeight", 3,
            "уменьшим rake для стабильности",
            13, "приподнять перед — уменьшить rake, больше стабильности",
        )
        add(
            "balance", "Suspension", "RearRideHeight", -3,
            "уменьшим rake для стабильности",
            14, "понизить зад — уменьшить rake, больше стабильности",
        )
        add(
            "balance", "Differential", "DiffCoast", 5,
            "больше блокировки диффа на сбросе газа",
            15, "больше блокировки на сбросе газа — больше стабильности при trail-brake",
        )

    # --- C) braking.lockup_count > 0 ------------------------------------
    if profile.braking.lockup_count > 0:
        bias_before = get_param(setup, "Brakes", "BrakeBias")
        bias_after = _apply_delta(bias_before, -2) if bias_before is not None else "?"
        add(
            "braking", "Brakes", "BrakeBias", -2,
            f"блокировок колёс {profile.braking.lockup_count} — сместим баланс "
            f"тормозов назад ({bias_before}%→{bias_after}% передок)",
            20, "баланс тормозов смещён назад — меньше блокировок передних колёс",
        )
        add(
            "braking", "Brakes", "BrakeMigration", -1,
            "уменьшим миграцию тормозного баланса",
            21, "меньше миграции баланса — более линейное торможение",
        )

    # --- D) exit.wheelspin_count > 0 ------------------------------------
    if profile.exit.wheelspin_count > 0:
        add(
            "exit", "Differential", "DiffPower", -5,
            f"пробуксовок на выходе {profile.exit.wheelspin_count} — уменьшим "
            f"блокировку диффа на разгоне",
            30, "меньше блокировки на разгоне — меньше пробуксовок на выходе",
        )
        add(
            "exit", "Electronics", "TC", 1,
            "поднимем тракшн-контроль",
            31, "выше уровень тракшн-контроля — более плавная подача мощности",
        )
        add(
            "exit", "Tyres", "RearToe", 0.05,
            "чуть больше схождения задних колёс для стабильности выхода",
            32, "больше заднего схождения — больше стабильности на выходе",
        )

    # --- E) tires.avg_spread (разброс outer - inner) --------------------
    spread = profile.tires.avg_spread
    if spread > 8.0:
        add(
            "tires", "Tyres", "FrontCamber", 0.3,
            f"внешняя зона шины горячее на {spread:.1f}°C — уменьшим "
            f"отрицательный развал",
            40, "уменьшить отрицательный развал — выровнять температуру шины",
        )
        add(
            "tires", "Tyres", "RearCamber", 0.3,
            f"внешняя зона шины горячее на {spread:.1f}°C — уменьшим "
            f"отрицательный развал",
            41, "уменьшить отрицательный развал — выровнять температуру шины",
        )
    elif spread < -2.0:
        add(
            "tires", "Tyres", "FrontCamber", -0.3,
            "внутренняя зона горячее — добавим отрицательный развал",
            40, "добавить отрицательный развал — выровнять температуру шины",
        )
        add(
            "tires", "Tyres", "RearCamber", -0.3,
            "внутренняя зона горячее — добавим отрицательный развал",
            41, "добавить отрицательный развал — выровнять температуру шины",
        )

    recs.sort(key=lambda r: r.priority)
    return recs


# ---------------------------------------------------------------------------
# Патч и сохранение
# ---------------------------------------------------------------------------


def patch_setup(
    setup: SetupFile, recs: list[SetupRecommendation]
) -> SetupFile:
    """Вернуть ГЛУБОКУЮ КОПИЮ setup с применёнными рекомендациями.

    Для каждой rec выполнен set_param(copy, rec.section, rec.key, rec.after).
    Оригинал НЕ меняется (copy.deepcopy).
    """
    tuned = copy.deepcopy(setup)
    for rec in recs:
        set_param(tuned, rec.section, rec.key, rec.after)
    return tuned


def apply_and_save_tuned(
    setup: SetupFile, recs: list[SetupRecommendation], out_path
) -> str:
    """Запатчить сетап по рекомендациям и сохранить в .svm.

    tuned = patch_setup(setup, recs); save_svm(tuned, out_path);
    вернуть str(out_path).
    """
    tuned = patch_setup(setup, recs)
    save_svm(tuned, out_path)
    return str(out_path)
