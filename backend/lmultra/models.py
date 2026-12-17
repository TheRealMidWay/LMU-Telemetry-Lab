"""Core data models for LMUltra.

Все модели — простые dataclasses только на stdlib. Все поля имеют дефолты,
чтобы модели оставались гибкими: адаптеры и генераторы заполняют только
то, что им известно из конкретного источника данных.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class TelemetrySample:
    """Один снимок состояния машины в момент времени (стиль live shared memory).

    Поля в скобках — единицы измерения (предварительные, уточняются при
    вендоринге реальных источников).
    """

    time: Optional[float] = None               # сек от начала сессии/лога
    speed: Optional[float] = None              # км/ч
    rpm: Optional[float] = None                # об/мин
    throttle: Optional[float] = None           # 0..1
    brake: Optional[float] = None              # 0..1
    steering: Optional[float] = None           # град; знак: - влево / + вправо
    yaw_rate: Optional[float] = None           # град/с
    gear: Optional[int] = None                 # 0=R, 1..N, -1=N (уточняется)

    # Скорости колес (км/ч или м/с — уточняется по источнику)
    wheel_speed_fl: Optional[float] = None
    wheel_speed_fr: Optional[float] = None
    wheel_speed_rl: Optional[float] = None
    wheel_speed_rr: Optional[float] = None

    lateral_accel: Optional[float] = None      # g или м/с^2 — уточняется
    longitudinal_accel: Optional[float] = None

    # Температуры шин по колесам (Цельсий), три зоны на колесо
    tire_fl_inner: Optional[float] = None
    tire_fl_middle: Optional[float] = None
    tire_fl_outer: Optional[float] = None
    tire_fr_inner: Optional[float] = None
    tire_fr_middle: Optional[float] = None
    tire_fr_outer: Optional[float] = None
    tire_rl_inner: Optional[float] = None
    tire_rl_middle: Optional[float] = None
    tire_rl_outer: Optional[float] = None
    tire_rr_inner: Optional[float] = None
    tire_rr_middle: Optional[float] = None
    tire_rr_outer: Optional[float] = None

    # Ходы подвески (мм) и температуры тормозов (Цельсий)
    suspension_travel_fl: Optional[float] = None
    suspension_travel_fr: Optional[float] = None
    suspension_travel_rl: Optional[float] = None
    suspension_travel_rr: Optional[float] = None
    brake_temp_fl: Optional[float] = None
    brake_temp_fr: Optional[float] = None
    brake_temp_rl: Optional[float] = None
    brake_temp_rr: Optional[float] = None


@dataclass
class ChannelSeries:
    """Именованный временной ряд (канальная телеметрия в стиле MoTeC):
    один канал = список значений по шагам времени.
    """

    name: str = ""
    unit: str = ""
    data: list[float] = field(default_factory=list)
    frequency_hz: float = 0.0
    # Phase 4a: параллельный массив к data — timestamps[i] есть метка
    # времени строки i. Заполняется ТОЛЬКО для event-каналов
    # (frequency_hz == 0.0, например таблица 'Lap' {ts, value} в .duckdb);
    # для непрерывных каналов остаётся пустым (время = позиция в data).
    # Поле добавлено с дефолтом — обратная совместимость со всеми
    # существующими конструкторами ChannelSeries(...) сохранена.
    timestamps: list[float] = field(default_factory=list)


@dataclass
class Lap:
    """Один круг записи телеметрии (Phase 4a, сегментация по кругам).

    Границы круга определяет событие 'Lap' (пересечения линии старта/
    финиша); number 0 = выездной/formation круг. Все поля с дефолтами —
    любой конструктор Lap() обратно совместим. См.
    lmultra.lap_segmentation.segment_laps / best_lap.
    """

    number: int = 0
    start_sample: int = 0    # индекс начала круга в master-оси времени (включительно)
    end_sample: int = 0      # индекс конца круга в master-оси времени (исключительно)
    start_time: float = 0.0  # начало круга, сек
    end_time: float = 0.0    # конец круга, сек
    lap_time: Optional[float] = None  # длительность круга, сек; None если круг не завершён
    completed: bool = True   # False для последнего (незавершённого) круга записи


@dataclass
class TelemetryData:
    """Контейнер телеметрии одной сессии/сегмента.

    channels — колоночное представление (MoTeC .ld/.ldx стиль);
    samples  — строчные снимки (live shared memory стиль);
    laps     — список кругов записи (Lap: сегментация по событию 'Lap', Phase 4a);
    metadata — метаданные сессии (таблица `metadata` .duckdb LMU);
    version  — версия записи (best-effort эвристика, адаптер .duckdb).
    """

    channels: list[ChannelSeries] = field(default_factory=list)
    samples: list[TelemetrySample] = field(default_factory=list)
    laps: list[Lap] = field(default_factory=list)
    # Добавлены на Phase 1 (адаптер нативного .duckdb LMU): оба поля с
    # дефолтами — обратная совместимость со всеми существующими
    # конструкторами TelemetryData(...) сохранена.
    metadata: dict[str, str] = field(default_factory=dict)
    version: str = ""

    @property
    def n_channels(self) -> int:
        return len(self.channels)

    @property
    def n_samples(self) -> int:
        """Число отсчётов телеметрии по заполненной форме данных.

        Строчная форма (samples) приоритетна; если она пуста, считаем по
        каналам (max длины channel-рядов); если пуста и то и другое — 0.
        """
        if self.samples:
            return len(self.samples)
        if self.channels:
            return max(len(ch.data) for ch in self.channels)
        return 0

    def channel(self, name: str) -> Optional[ChannelSeries]:
        """Вернуть канал по имени или None (регистр чувствителен)."""
        for ch in self.channels:
            if ch.name == name:
                return ch
        return None


@dataclass
class SetupSection:
    """Одна секция [SectionName] сетапа.

    params — обычный dict: порядок вставки ключей сохраняется (Python 3.7+),
    поэтому round-trip parse -> serialize -> parse сохраняет порядок.
    """

    name: str = ""
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class SetupFile:
    """Разобранный/сериализуемый файл сетапа (LMU .svm).

    Phase 3 (round-trip под реальный формат): добавлено поле header —
    строки шапки файла до первой [секции] в исходном порядке (включая
    VehicleClassSetting/UpgradeSetting и //...-комментарии шапки).
    Обратная совместимость: car/track/sections сохранены как были.
    """

    car: str = ""
    track: str = ""
    sections: list[SetupSection] = field(default_factory=list)
    # Шапка .svm (Phase 3): строки файла ДО первой [секции] в исходном
    # порядке. Хранится списком строк (а не dict), потому что порядок
    # строк шапки значим для идемпотентного round-trip:
    #   VehicleClassSetting="GT3 McLaren_720S_LMGT3_Evo WEC2025"
    #   UpgradeSetting=(532740,0,0,0)
    #   //VEH=...
    #   //UpgradeClass=
    #   //Position lights=0
    #   //BOP=...  //AI Tweaks=...  //Estimates=...
    #   //Gear ratios=...  //Atmos Conditions=...
    #   //Note: settings commented out if using the default
    # Пустые строки шапки при парсинге отбрасываются; сериализатор
    # сам вставляет пустую строку между шапкой и первой секцией.
    header: list[str] = field(default_factory=list)

    def section(self, name: str) -> Optional[SetupSection]:
        """Вернуть секцию по имени или None."""
        for sec in self.sections:
            if sec.name == name:
                return sec
        return None


@dataclass
class LiveScoring:
    """Скоринг live-сессии из shared memory (Phase 5a).

    Источник: playersVehicleScoring() (rF2VehicleScoring), имя трека —
    Rf2Scor.mScoringInfo (rF2ScoringInfo), номер круга —
    playersVehicleTelemetry() (rF2VehicleTelemetry.mLapNumber; в
    scoring-структуре только mTotalLaps = "laps completed"). Все поля
    с дефолтами — любой конструктор LiveScoring(...) обратно
    совместим. None/False/"" означает «поля нет в struct или shared
    memory недоступна» (graceful-деградация, без исключений).
    """

    lap_number: Optional[int] = None           # текущий круг (mLapNumber)
    sector: Optional[int] = None               # 1/2/3 (rF2 mSector: 0=S3, 1=S1, 2=S2)
    current_lap_time: Optional[float] = None   # сек, время текущего круга (mTimeIntoLap)
    last_lap_time: Optional[float] = None      # сек, последний круг (mLastLapTime)
    best_lap_time: Optional[float] = None      # сек, лучший круг (mBestLapTime)
    last_sector1: Optional[float] = None       # сек, S1 последнего круга (mLastSector1)
    last_sector2: Optional[float] = None       # сек, чистый S2 последнего (mLastSector2 - mLastSector1)
    best_sector1: Optional[float] = None       # сек, лучший S1 (mBestSector1)
    best_sector2: Optional[float] = None       # сек, чистый S2 лучшего (mBestSector2 - mBestSector1)
    in_pits: bool = False                      # в пит-лейне (mInPits)
    on_track: bool = False                     # на треке (SimInfoAPI.isOnTrack; не из struct)
    track_name: str = ""                       # имя трека (Rf2ScoringInfo.mTrackName)
    vehicle_name: str = ""                     # имя машины (mVehicleName)

