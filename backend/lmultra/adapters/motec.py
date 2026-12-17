"""Адаптер логов MoTeC .ld / .ldx для LMUltra.

Реальный движок парсинга — gotzl/ldparser (открытая библиотека), которая
импортируется ЛЕНИВО: пакет lmultra работает и без установленной
ldparser — тесты на этом этапе используют детерминированный mock-путь.

Точный API ldparser намеренно НЕ угадывается: реальная обвязка оформлена
тонким швом ``MotecReader._read_with_ldparser`` с best-effort вызовом и
TODO-метками на шаг вендоринга.
"""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Optional, Union

from lmultra.models import ChannelSeries, TelemetryData

PathLike = Union[str, Path]

_KNOWN_EXTENSIONS = {".ld", ".ldx"}


class MotecReader:
    """Базовый (реальный) читатель логов MoTeC.

    Делегирует парсинг лениво импортируемой ldparser; расширение .ldx
    рассматривается как легкая вариация .ld (обнаружение по расширению).
    """

    def read(self, path: PathLike) -> TelemetryData:
        """Прочитать лог MoTeC и вернуть канальную TelemetryData."""
        p = Path(path)
        fmt = self.detect_format(p)
        return self._read_with_ldparser(p, fmt)

    @staticmethod
    def detect_format(path: PathLike) -> str:
        """Легкое определение формата по расширению файла ('ld' / 'ldx').

        Для неизвестного расширения по умолчанию считаем 'ld' (best-effort).
        """
        suffix = Path(path).suffix.lower()
        if suffix in _KNOWN_EXTENSIONS:
            return suffix.lstrip(".")
        return "ld"

    def _read_with_ldparser(self, path: Path, fmt: str) -> TelemetryData:
        """Тонкий шов к реальному парсеру gotzl/ldparser.

        TODO: уточнить API ldparser при вендоринге (gotzl/ldparser,
        файл ldparser.py): имя входной функции, структура результата
        (каналы/семплы/частота), единицы измерения.

        Здесь только best-effort каркас: ленивый импорт + нормализация
        результата в TelemetryData будет дописана на шаге вендоринга.
        """
        try:
            import ldparser  # type: ignore
        except ImportError as exc:
            raise ImportError(
                "ldparser не установлен. Вендоринг: gotzl/ldparser "
                "(https://github.com/gotzl/ldparser), например "
                "pip install git+https://github.com/gotzl/ldparser"
            ) from exc

        # Best-effort вызов — точное имя функции/структура результата TBD.
        # TODO: уточнить API ldparser при вендоринге (gotzl/ldparser).
        try:
            parsed = ldparser.parse(str(path))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - широкое исключение шва
            raise RuntimeError(f"ldparser не смог прочитать {path}: {exc}") from exc

        # TODO: маппинг результата ldparser в ChannelSeries (имена каналов,
        #       единицы, частота дискретизации) на шаге вендоринга.
        del parsed, fmt
        return TelemetryData()


class MockMotecReader(MotecReader):
    """Детерминированный mock-читатель MoTeC для тестов без реальных логов.

    Возвращает TelemetryData с каналами Speed, Throttle, Brake, Steering,
    RPM, Gear по n_samples отсчетов с фиксированным seed: два прогона с
    одинаковыми параметрами дают идентичные данные.
    """

    def __init__(
        self,
        n_samples: int = 500,
        seed: int = 42,
        frequency_hz: float = 50.0,
    ) -> None:
        self.n_samples = n_samples
        self.seed = seed
        self.frequency_hz = frequency_hz

    def read(self, path: PathLike) -> TelemetryData:
        """Сгенерировать детерминированные каналы (расширение .ld/.ldx
        определяется базовым классом и на форму данных не влияет)."""
        # detect_format вызван ради паритета с реальным путем:
        self.detect_format(path)

        rng = random.Random(self.seed)
        n = self.n_samples
        dt = 1.0 / self.frequency_hz if self.frequency_hz > 0 else 0.02

        speed: list[float] = []
        throttle: list[float] = []
        brake: list[float] = []
        steering: list[float] = []
        rpm: list[float] = []
        gear: list[float] = []

        for i in range(n):
            phase = 2.0 * math.pi * i * dt / 20.0  # ~20 s цикл
            s = max(0.0, 150.0 + 60.0 * math.sin(phase) + rng.uniform(-2.0, 2.0))
            speed.append(round(s, 3))
            throttle.append(
                round(min(1.0, max(0.0, 0.5 + 0.5 * math.sin(phase + 0.7))), 4)
            )
            brake.append(
                round(min(1.0, max(0.0, 0.5 - 0.5 * math.sin(phase + 0.7))), 4)
            )
            steering.append(round(30.0 * math.sin(2.0 * phase), 3))
            rpm.append(round(4500.0 + 2500.0 * (0.5 + 0.5 * math.sin(phase)), 1))
            gear.append(float(int(max(1.0, min(8.0, s / 40.0 + 1.0)))))

        def series(name: str, unit: str, values: list[float]) -> ChannelSeries:
            return ChannelSeries(
                name=name,
                unit=unit,
                data=values,
                frequency_hz=self.frequency_hz,
            )

        channels = [
            series("Speed", "km/h", speed),
            series("Throttle", "ratio", throttle),
            series("Brake", "ratio", brake),
            series("Steering", "deg", steering),
            series("RPM", "rpm", rpm),
            series("Gear", "gear", gear),
        ]
        return TelemetryData(channels=channels, samples=[], laps=[])


def motec_reader(
    path: Optional[PathLike] = None, mock: bool = False
) -> MotecReader:
    """Фабрика читателей MoTeC.

    По умолчанию возвращается реальный путь (MotecReader с ленивым
    ldparser); при mock=True — детерминированный MockMotecReader.
    Аргумент path принят для симметрии API и будущих формат-зависимых
    настроек, на этом этапе не используется.
    """
    del path  # reserved: не используется на шаге 1
    if mock:
        return MockMotecReader()
    return MotecReader()
