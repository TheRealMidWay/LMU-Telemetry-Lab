"""Адаптер нативной записи LMU .duckdb (LMU v1.2+).

Реальный движок чтения — библиотека duckdb, импортируется ЛЕНИВО
(внутри DuckDBReader.read): пакет lmultra работает и без
установленной duckdb — тесты на этом этапе используют детерминированный
MockDuckDBReader и синтетический .duckdb-файл (generate_synthetic_duckdb).

Схема .duckdb (источник истины — docs/REAL_SCHEMA.md, валидировано на
записи патча 1.5; стабильна от 1.2 до 1.5):
- таблица `metadata` (key/value) — метаданные сессии (Version, TrackName,
  CarSetup, ...);
- таблица `channelsList` (channelName/frequency/unit) — источник единиц
  и частот Continuous/Wheel-каналов;
- таблица `eventsList` (eventName/unit) — источник единиц Event-каналов;
- Continuous-таблицы — один столбец `value` (время = порядковый rowid);
- Event-таблицы — столбцы `ts`, `value` (frequency_hz = 0.0, без фикс.
  частоты выборки);
- Wheel-таблицы — столбцы `value1..value4`, порядок колёс
  [0]=FL, [1]=FR, [2]=RL, [3]=RR; разворачиваются в ЧЕТЫРЕ канала
  `<name>-FL/-FR/-RL/-RR`;
- Wheel-event-таблицы — столбцы `ts`, `value1..value4` (например
  TyresCompound, WheelsDetached); разворачиваются так же в ЧЕТЫРЕ канала.

Служебные таблицы `metadata`, `channelsList`, `eventsList` каналами НЕ
являются: metadata читается в TelemetryData.metadata, channelsList и
eventsList — источник единиц/частот для таблиц данных.
"""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Iterable, Optional, Union

from lmultra.models import ChannelSeries, TelemetryData

PathLike = Union[str, Path]

# Служебные таблицы — НЕ каналы: `metadata` читается отдельно в
# TelemetryData.metadata, `channelsList`/`eventsList` — источник единиц
# и частот для таблиц данных (передаются в _read_table).
_SERVICE_TABLES = frozenset({"metadata", "channelsList", "eventsList"})

# Fallback-сопоставление имён таблиц -> КАНОНИЧЕСКИЕ единицы
# (docs/REAL_SCHEMA.md). Применяется, когда channelsList/eventsList
# отсутствуют в файле; неизвестное имя -> "" (best-effort).
_UNIT_MAP: dict[str, str] = {
    # Continuous
    "Ground Speed": "km/h",
    "GPS Speed": "m/s",
    "Engine RPM": "RPM",
    "Clutch RPM": "RPM",
    "Throttle Pos": "%",
    "Throttle Pos Unfiltered": "%",
    "Brake Pos": "%",
    "Brake Pos Unfiltered": "%",
    "Clutch Pos": "%",
    "Clutch Pos Unfiltered": "%",
    "Steering Pos": "%",
    "Steering Pos Unfiltered": "%",
    "Fuel Level": "L",
    "GPS Time": "s",
    "Engine Oil Temp": "C",
    "Engine Water Temp": "C",
    "Brakes Temp": "C",
    "G Force Lat": "G",
    "G Force Long": "G",
    "G Force Vert": "G",
    # Wheel (value1..value4 = FL/FR/RL/RR)
    "Wheel Speed": "m/s",
    "TyresTempLeft": "C",
    "TyresTempCentre": "C",
    "TyresTempRight": "C",
    "TyresPressure": "kPa",
    "Susp Pos": "m",
    "RideHeights": "m",
    "FrontRideHeight": "m",
    "RearRideHeight": "m",
    # Event (в eventsList у Gear единицы пустые)
    "Gear": "",
}


def unit_for_table(table_name: str) -> str:
    """Вернуть канонические единицы измерения таблицы LMU;
    неизвестное имя -> ""."""
    return _UNIT_MAP.get(table_name, "")


def detect_version(metadata: dict[str, str], table_names: Iterable[str]) -> str:
    """Версия СХЕМЫ записи по таблице metadata.

    Возвращает metadata['Version'] — версию схемы .duckdb (в реальном
    файле патча 1.5 она равна '1'); версия патча игры из файла НЕ
    выводится. Если ключ отсутствует — '' (best-effort).

    table_names принимается для симметрии API и в текущем решении
    не используется (эвристики по именам каналов ошибочны: например,
    температурные каналы присутствуют во всех версиях схемы).
    """
    del table_names  # зарезервировано: версию схемы задаёт только metadata
    return str(metadata.get("Version", ""))


class DuckDBReader:
    """Чтение нативной .duckdb-записи LMU в TelemetryData.

    Классификация таблиц (кроме служебных `metadata`, `channelsList`,
    `eventsList`) по форме столбцов (docs/REAL_SCHEMA.md):
    - 1 столбец `value`           -> Continuous-канал (единица/частота
      из channelsList);
    - 4 столбца value1..value4    -> Wheel: разворачивается в ЧЕТЫРЕ
      канала `<Table>-FL`, `<Table>-FR`, `<Table>-RL`, `<Table>-RR`
      (value1=FL, value2=FR, value3=RL, value4=RR);
    - 2 столбца ts/value          -> Event-канал (единица из
      eventsList, frequency_hz=0.0, чтение ORDER BY ts);
    - 5 столбцов ts/value1..value4 -> Wheel-event (например
      TyresCompound, WheelsDetached): разворачивается в ЧЕТЫРЕ канала
      `<Table>-FL/-FR/-RL/-RR`, единица из eventsList,
      frequency_hz=0.0, чтение ORDER BY ts.

    Неизвестная форма — best-effort fallback: один канал по последнему
    столбцу (TODO: уточнить на нестандартных записях).
    """

    def read(self, path: PathLike) -> TelemetryData:
        """Прочитать .duckdb-файл и вернуть TelemetryData с каналами,
        metadata (таблица `metadata`) и версией схемы."""
        try:
            import duckdb  # type: ignore  # ленивый импорт: пакет работает без duckdb
        except ImportError as exc:
            raise ImportError(
                "duckdb не установлен. Установка: pip install duckdb==2.0.1"
            ) from exc

        con = duckdb.connect(str(path))
        try:
            table_names = [
                row[0]
                for row in con.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema='main'"
                ).fetchall()
            ]

            metadata: dict[str, str] = {}
            if "metadata" in table_names:
                for key, value in con.execute(
                    'SELECT "key", "value" FROM "metadata"'
                ).fetchall():
                    metadata[str(key)] = str(value)

            # Источники единиц/частот каналов: channelsList
            # ({name: (частота, единица)}) и eventsList ({name: единица}).
            channel_info: dict[str, tuple[float, str]] = {}
            if "channelsList" in table_names:
                for name, freq, unit in con.execute(
                    'SELECT "channelName", "frequency", "unit" '
                    'FROM "channelsList"'
                ).fetchall():
                    channel_info[str(name)] = (float(freq), str(unit))

            event_units: dict[str, str] = {}
            if "eventsList" in table_names:
                for name, unit in con.execute(
                    'SELECT "eventName", "unit" FROM "eventsList"'
                ).fetchall():
                    event_units[str(name)] = str(unit)

            channels: list[ChannelSeries] = []
            for table in table_names:
                if table in _SERVICE_TABLES:
                    continue
                channels.extend(
                    self._read_table(con, table, channel_info, event_units)
                )

            return TelemetryData(
                channels=channels,
                samples=[],
                laps=[],
                metadata=metadata,
                version=detect_version(metadata, table_names),
            )
        finally:
            con.close()

    def _read_table(
        self,
        con,
        table: str,
        channel_info: dict[str, tuple[float, str]],
        event_units: dict[str, str],
    ) -> list[ChannelSeries]:
        """Прочитать одну таблицу и классифицировать её по форме столбцов.

        `con` — открытое duckdb-соединение (тип — лениво импортируемый
        duckdb.DuckDBPyConnection; аннотация намеренно не даётся, чтобы
        не импортировать duckdb на уровне модуля). channel_info —
        channelsList ({name: (частота, единица)}), event_units —
        eventsList ({name: единица}); если таблица не найдена в
        списках, применяется fallback unit_for_table.
        """
        columns = [
            row[0]
            for row in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='main' AND table_name=? "
                "ORDER BY ordinal_position",
                [table],
            ).fetchall()
        ]
        col_set = set(columns)

        if {"ts", "value1", "value2", "value3", "value4"} <= col_set:
            # Wheel-event-таблица (например TyresCompound,
            # WheelsDetached): разворачивается в 4 канала
            # <table>-FL/-FR/-RL/-RR, время = ts.
            unit = event_units.get(table, unit_for_table(table))
            # Phase 4a: ts сохранён в ChannelSeries.timestamps
            # (параллельный массив к data).
            rows = con.execute(
                f'SELECT "ts", "value1", "value2", "value3", "value4" '
                f'FROM "{table}" ORDER BY "ts"'
            ).fetchall()
            return [
                ChannelSeries(
                    name=f"{table}-{pos}",
                    unit=unit,
                    data=[float(row[i + 1]) for row in rows],
                    frequency_hz=0.0,  # Event: без фикс. частоты выборки
                    timestamps=[float(row[0]) for row in rows],
                )
                for i, pos in enumerate(("FL", "FR", "RL", "RR"))
            ]
        if {"value1", "value2", "value3", "value4"} <= col_set:
            # Wheel-таблица: value1=FL, value2=FR, value3=RL, value4=RR;
            # единица/частота — из channelsList (fallback unit_for_table).
            freq, unit = channel_info.get(table, (0.0, unit_for_table(table)))
            rows = con.execute(
                f'SELECT "value1", "value2", "value3", "value4" FROM "{table}"'
            ).fetchall()
            return [
                ChannelSeries(
                    name=f"{table}-{pos}",
                    unit=unit,
                    data=[float(row[i]) for row in rows],
                    frequency_hz=freq,
                )
                for i, pos in enumerate(("FL", "FR", "RL", "RR"))
            ]
        if "value" in col_set and "ts" in col_set:
            # Event-таблица: ts/value; единица — из eventsList.
            unit = event_units.get(table, unit_for_table(table))
            # Phase 4a: ts сохранён в ChannelSeries.timestamps
            # (параллельный массив к data).
            rows = con.execute(
                f'SELECT "ts", "value" FROM "{table}" ORDER BY "ts"'
            ).fetchall()
            return [
                ChannelSeries(
                    name=table,
                    unit=unit,
                    data=[float(row[1]) for row in rows],
                    frequency_hz=0.0,
                    timestamps=[float(row[0]) for row in rows],
                )
            ]
        if "value" in col_set:
            # Continuous-таблица: один столбец `value`, время = rowid;
            # единица/частота — из channelsList.
            freq, unit = channel_info.get(table, (0.0, unit_for_table(table)))
            rows = con.execute(
                f'SELECT "value" FROM "{table}" ORDER BY rowid'
            ).fetchall()
            return [
                ChannelSeries(
                    name=table,
                    unit=unit,
                    data=[float(row[0]) for row in rows],
                    frequency_hz=freq,
                )
            ]
        # Неизвестная форма — best-effort fallback: таблица как один
        # непрерывный канал по последнему столбцу.
        # TODO: уточнить классификацию на нестандартных реальных записях.
        freq, unit = channel_info.get(table, (0.0, unit_for_table(table)))
        rows = con.execute(f'SELECT * FROM "{table}"').fetchall()
        if not rows:
            return [
                ChannelSeries(name=table, unit=unit, data=[], frequency_hz=freq)
            ]
        return [
            ChannelSeries(
                name=table,
                unit=unit,
                data=[float(row[-1]) for row in rows],
                frequency_hz=freq,
            )
        ]


class MockDuckDBReader(DuckDBReader):
    """Детерминированный mock-ридер .duckdb для тестов без реальных файлов.

    НЕ требует duckdb (чистый stdlib): read() генерирует каналы
    Speed (km/h), Throttle/Brake (%, 0..100), Steering (%, -30..30),
    RPM (RPM), Wheel Speed-FL/FR/RL/RR (m/s), TyresTempLeft-FL/FR/RL/RR (C)
    и metadata (TrackName, CarClass, RecordingTime, Version='1' —
    версия СХЕМЫ). Два прогона с одинаковым seed дают идентичные данные.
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
        """Сгенерировать детерминированную телеметрию (path не используется,
        принят для симметрии API с DuckDBReader)."""
        del path  # зарезервировано для симметрии API
        rng = random.Random(self.seed)
        n = self.n_samples
        dt = 1.0 / self.frequency_hz if self.frequency_hz > 0 else 0.02

        speed: list[float] = []
        throttle: list[float] = []
        brake: list[float] = []
        steering: list[float] = []
        rpm: list[float] = []
        wheel_speed = {pos: [] for pos in ("FL", "FR", "RL", "RR")}
        tyre_temp = {pos: [] for pos in ("FL", "FR", "RL", "RR")}

        for i in range(n):
            phase = 2.0 * math.pi * i * dt / 20.0  # ~20 s цикл
            s = max(40.0, 150.0 + 70.0 * math.sin(phase) + rng.uniform(-3.0, 3.0))
            speed.append(round(s, 3))  # км/ч
            throttle.append(
                round(min(100.0, max(0.0, 50.0 + 50.0 * math.sin(phase + 0.7))), 2)
            )  # % открытия
            brake.append(
                round(min(100.0, max(0.0, 50.0 - 50.0 * math.sin(phase + 0.7))), 2)
            )  # % торможения
            steering.append(round(30.0 * math.sin(2.0 * phase), 3))  # % руля
            rpm.append(round(4500.0 + 2500.0 * (0.5 + 0.5 * math.sin(phase)), 1))
            for pos in ("FL", "FR", "RL", "RR"):
                # Скорости колёс в м/с: км/ч -> м/с (деление на 3.6).
                wheel_speed[pos].append(
                    round(s * (1.0 + rng.uniform(-0.02, 0.02)) / 3.6, 3)
                )
                tyre_temp[pos].append(
                    round(90.0 + 8.0 * abs(math.sin(phase)) + rng.uniform(-1.0, 1.0), 2)
                )

        def series(name: str, unit: str, values: list[float]) -> ChannelSeries:
            return ChannelSeries(
                name=name,
                unit=unit,
                data=values,
                frequency_hz=self.frequency_hz,
            )

        channels: list[ChannelSeries] = [
            series("Speed", "km/h", speed),
            series("Throttle", "%", throttle),
            series("Brake", "%", brake),
            series("Steering", "%", steering),
            series("RPM", "RPM", rpm),
        ]
        for pos in ("FL", "FR", "RL", "RR"):
            channels.append(series(f"Wheel Speed-{pos}", "m/s", wheel_speed[pos]))
        for pos in ("FL", "FR", "RL", "RR"):
            channels.append(series(f"TyresTempLeft-{pos}", "C", tyre_temp[pos]))

        metadata = {
            "TrackName": "Le Mans",
            "CarClass": "Hypercar",
            "RecordingTime": "2026-01-01 12:00:00",
            "Version": "1",  # версия СХЕМЫ .duckdb (REAL_SCHEMA.md)
        }
        return TelemetryData(
            channels=channels,
            samples=[],
            laps=[],
            metadata=metadata,
            version="1",  # версия схемы (не патча игры)
        )


def duckdb_reader(
    path: Optional[PathLike] = None, mock: bool = False
) -> DuckDBReader:
    """Фабрика .duckdb-ридеров.

    По умолчанию возвращается реальный путь (DuckDBReader с ленивым
    duckdb); при mock=True — детерминированный MockDuckDBReader.
    Аргумент path принят для симметрии API и будущих формат-зависимых
    настроек, на этом этапе не используется.
    """
    del path  # зарезервировано: не используется на шаге 1
    if mock:
        return MockDuckDBReader()
    return DuckDBReader()