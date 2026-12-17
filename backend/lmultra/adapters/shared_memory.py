"""Адаптер live-телеметрии через shared memory (семейство LMU / rF2).

Реальный движок — вендоренный TonyWhitley/pyRfactor2SharedMemory
(vendor/pyRfactor2SharedMemory/): класс SimInfoAPI из sharedMemoryAPI.py.
Импорт вендоренной библиотеки ЛЕНИВЫЙ: при импорте пакета пакета shared
memory не читается — SimInfoAPI создаётся только при первом available() /
read_sample() / read_scoring() (контракт Phase 5a).

psutil (нужен вендоренному sharedMemoryAPI только для isRF2running() через
поиск PID процесса) — ОПЦИОНАЛЬНАЯ зависимость: primary-проверка доступности
делается через isSharedMemoryAvailable() (mmap), isRF2running() вызывается
в try/except с graceful-деградацией.

Маппинг единиц нормализован как в channel_mapping.py (Phase 2b):
speed м/с->км/ч (x3.6), steering -1..1 -> град (x STEER_RANGE_DEG=220.0),
педали 0..1, wheel speed м/с->км/ч, ускорения м/с² -> g (÷9.81).

Поведение read_sample()/read_scoring() при отсутствии shared memory или
любой ошибке чтения: возвращаются пустые TelemetrySample()/LiveScoring()
(все поля None/дефолты) — без исключений. available() никогда не бросает.
"""
from __future__ import annotations

import math

from lmultra.channel_mapping import STEER_RANGE_DEG
from lmultra.models import LiveScoring, TelemetrySample

# --- константы нормализации единиц (см. channel_mapping.py) ---
_MS_TO_KMH = 3.6
_RAD_TO_DEG = 180.0 / math.pi
_G = 9.81
_M_TO_MM = 1000.0
_K_OFFSET = 273.15

# rF2 mSector: "0=sector3, 1=sector1, 2=sector2 (don't ask why)" — rF2data.py.
_RF2_SECTOR_MAP = {0: 3, 1: 1, 2: 2}


class LiveTelemetryReader:
    """Реальный live-ридер: вендоренный pyRfactor2SharedMemory (SimInfoAPI).

    Ленивая инициализация: SimInfoAPI (ctypes/mmap) создаётся при первом
    обращении; конструктор LiveTelemetryReader() не читает shared memory.
    Аргумент ``api`` — точка инъекции для тестов (duck-typed заглушка);
    при ``None`` API создаётся лениво. Все методы деградируют мягко:
    при недоступной shared memory available() -> False, read_sample()/
    read_scoring() -> пустые dataclass'ы (все поля None/дефолты).
    """

    def __init__(self, api: object | None = None) -> None:
        self._api = api
        self._api_module = None

    # --- приватные ---

    def _ensure_api(self) -> object | None:
        """Ленивое создание SimInfoAPI из vendor/. Никогда не бросает."""
        if self._api is None:
            try:
                from lmultra.vendor.pyRfactor2SharedMemory import sharedMemoryAPI

                self._api_module = sharedMemoryAPI
                self._api = sharedMemoryAPI.SimInfoAPI()
            except Exception:  # noqa: BLE001 — широкий шов к API
                self._api = None
                self._api_module = None
        return self._api

    @staticmethod
    def _decode_c_string(raw: object) -> str:
        """Декодирует C-строку (байтовый массив) из shared memory.

        Отражает логику вендоренного Cbytestring2Python: utf-8, затем
        cp1252 (скандинавские имена), затем utf-8 с ignore.
        """
        try:
            return bytes(raw).partition(b"\0")[0].decode("utf-8").rstrip()
        except Exception:  # noqa: BLE001
            try:
                return bytes(raw).partition(b"\0")[0].decode("cp1252").rstrip()
            except Exception:  # noqa: BLE001
                return bytes(raw).partition(b"\0")[0].decode("utf-8", "ignore").rstrip()

    @staticmethod
    def _telemetry_to_sample(tele: object) -> TelemetrySample:
        """rF2VehicleTelemetry -> TelemetrySample (маппинг Phase 5a).

        Источник -> цель (формат из rF2data.py, комментарии единиц):
          time               <- mElapsedTime           (сек, game session time)
          speed              <- |mLocalVel| (м/с) x3.6 (км/ч)
          rpm                <- mEngineRPM             (об/мин, прямое)
          throttle           <- mUnfilteredThrottle    (0..1)
          brake              <- mUnfilteredBrake       (0..1)
          steering           <- mUnfilteredSteering (-1..1) x STEER_RANGE_DEG=220.0 -> град
          yaw_rate           <- mLocalRot.z (рад/с) x 180/pi -> град/с (ось Z = yaw)
          gear               <- mGear                  (int: -1=R, 0=N, 1+ forward)
          wheel_speed_fl/fr/rl/rr <- mWheels[i].mRotation (рад/с)
                                x (mStaticUndeflectedRadius/100, см->м) x 3.6 -> км/ч
                                (порядок mWheels: FL, FR, RL, RR)
          lateral_accel      <- mLocalAccel.y / 9.81   (м/с² -> g)
          longitudinal_accel <- mLocalAccel.x / 9.81   (м/с² -> g)
          tire_X_inner/middle/outer <- mWheels[i].mTemperature[0/1/2] - 273.15
                                (К -> °C; зоны: left/center/right -> inner/middle/outer)
          suspension_travel_X <- mWheels[i].mSuspensionDeflection (м) x 1000 -> мм
          brake_temp_X        <- mWheels[i].mBrakeTemp  (°C, прямое)

        Полей clutch в TelemetrySample нет — mUnfilteredClutch не маппится.
        Поля, отсутствующие в struct, остаются None (не выдумываются).
        """
        s = TelemetrySample()
        s.time = float(getattr(tele, "mElapsedTime"))
        vel = getattr(tele, "mLocalVel", None)
        if vel is not None:
            s.speed = math.sqrt(
                float(vel.x) ** 2 + float(vel.y) ** 2 + float(vel.z) ** 2
            ) * _MS_TO_KMH
        s.rpm = float(getattr(tele, "mEngineRPM"))
        s.throttle = float(getattr(tele, "mUnfilteredThrottle"))
        s.brake = float(getattr(tele, "mUnfilteredBrake"))
        s.steering = float(getattr(tele, "mUnfilteredSteering")) * STEER_RANGE_DEG
        rot = getattr(tele, "mLocalRot", None)
        if rot is not None:
            s.yaw_rate = float(rot.z) * _RAD_TO_DEG
        s.gear = int(getattr(tele, "mGear"))
        acc = getattr(tele, "mLocalAccel", None)
        if acc is not None:
            s.lateral_accel = float(acc.y) / _G
            s.longitudinal_accel = float(acc.x) / _G
        wheels = getattr(tele, "mWheels", None)
        if wheels is not None:
            corners = ("fl", "fr", "rl", "rr")
            for corner, w in zip(corners, wheels[:4]):
                if w is None:
                    continue
                radius_m = float(getattr(w, "mStaticUndeflectedRadius")) / 100.0
                wheel_kmh = float(getattr(w, "mRotation")) * radius_m * _MS_TO_KMH
                setattr(s, f"wheel_speed_{corner}", round(wheel_kmh, 4))
                temps = getattr(w, "mTemperature", None)
                if temps is not None:
                    setattr(s, f"tire_{corner}_inner", round(float(temps[0]) - _K_OFFSET, 2))
                    setattr(s, f"tire_{corner}_middle", round(float(temps[1]) - _K_OFFSET, 2))
                    setattr(s, f"tire_{corner}_outer", round(float(temps[2]) - _K_OFFSET, 2))
                defl = getattr(w, "mSuspensionDeflection", None)
                if defl is not None:
                    setattr(s, f"suspension_travel_{corner}", round(float(defl) * _M_TO_MM, 2))
                btemp = getattr(w, "mBrakeTemp", None)
                if btemp is not None:
                    setattr(s, f"brake_temp_{corner}", round(float(btemp), 2))
        return s

    @staticmethod
    def _scoring_to_live(
        scor: object,
        track_name: str = "",
        on_track: bool = False,
    ) -> LiveScoring:
        """rF2VehicleScoring (+ Rf2Scor.mScoringInfo) -> LiveScoring.

        Источник -> цель (формат из rF2data.py):
          lap_number      <- rF2VehicleTelemetry.mLapNumber (int, current lap number)
                             НЕ из scoring-структуры: там mTotalLaps = "laps completed"
          sector          <- rF2VehicleScoring.mSector, поправка rF2-номенклатуры
                             {0: 3, 1: 1, 2: 2} -> 1/2/3
          current_lap_time<- mTimeIntoLap   (сек, estimated time into lap)
          last_lap_time   <- mLastLapTime   (сек)
          best_lap_time   <- mBestLapTime   (сек)
          last_sector1    <- mLastSector1   (сек)
          last_sector2    <- mLastSector2 - mLastSector1 (rF2 отдаёт кумулятивно
                             "sector 2 plus sector 1" -> чистый S2; guard mLastSector2>0)
          best_sector1    <- mBestSector1   (сек)
          best_sector2    <- mBestSector2 - mBestSector1 (аналогично, guard mBestSector2>0)
          in_pits         <- mInPits        (bool, между pit entrance и pit exit)
          on_track        <- SimInfoAPI.isOnTrack() (Rf2Ext.mInRealtimeFC != 0) —
                             в struct не входит; источник API, try/except
          track_name      <- Rf2Scor.mScoringInfo.mTrackName (c_ubyte*64, декод)
          vehicle_name    <- mVehicleName   (c_ubyte*64, декод)
        """
        ls = LiveScoring()
        lap_number = getattr(scor, "mLapNumber", None)
        if lap_number is not None:
            ls.lap_number = int(lap_number)
        sector_raw = getattr(scor, "mSector", None)
        if sector_raw is not None:
            ls.sector = _RF2_SECTOR_MAP.get(int(sector_raw))
        cur = getattr(scor, "mTimeIntoLap", None)
        if cur is not None:
            ls.current_lap_time = float(cur)
        last_lap = getattr(scor, "mLastLapTime", None)
        if last_lap is not None:
            ls.last_lap_time = float(last_lap)
        best_lap = getattr(scor, "mBestLapTime", None)
        if best_lap is not None:
            ls.best_lap_time = float(best_lap)
        s1 = getattr(scor, "mLastSector1", None)
        if s1 is not None:
            ls.last_sector1 = float(s1)
        s2 = getattr(scor, "mLastSector2", None)
        if s2 is not None:
            s1v = float(s1) if s1 is not None else 0.0
            ls.last_sector2 = round(float(s2) - s1v, 6) if float(s2) > 0 else None
        b1 = getattr(scor, "mBestSector1", None)
        if b1 is not None:
            ls.best_sector1 = float(b1)
        b2 = getattr(scor, "mBestSector2", None)
        if b2 is not None:
            b1v = float(b1) if b1 is not None else 0.0
            ls.best_sector2 = round(float(b2) - b1v, 6) if float(b2) > 0 else None
        ls.in_pits = bool(getattr(scor, "mInPits", 0))
        ls.on_track = bool(on_track)
        ls.track_name = track_name
        vname = getattr(scor, "mVehicleName", None)
        if vname is not None:
            ls.vehicle_name = LiveTelemetryReader._decode_c_string(vname)
        return ls

    # --- публичный API адаптера ---

    def available(self) -> bool:
        """True если shared memory доступна (mmap-проверка SimInfoAPI).

        isSharedMemoryAvailable() (versionCheck + mmap) — primary;
        isRF2running() — опциональная side-проверка (путь psutil), в
        try/except: без psutil/при ошибке деградирует до False, не падая.
        """
        api = self._ensure_api()
        if api is None:
            return False
        try:
            if not api.isSharedMemoryAvailable():
                return False
        except Exception:  # noqa: BLE001
            return False
        try:
            api.isRF2running()  # side-check; результат не влияет на available()
        except Exception:  # noqa: BLE001 — graceful без psutil
            pass
        return True

    def read_sample(self) -> TelemetrySample:
        """Текущий отсчёт playersVehicleTelemetry() -> TelemetrySample.

        При недоступной shared memory, неудачной инициализации или любой
        ошибке чтения возвращает пустой TelemetrySample() (все поля None) —
        без исключений. Единицы нормализованы как в channel_mapping.
        """
        api = self._ensure_api()
        if api is None:
            return TelemetrySample()
        try:
            if not api.isSharedMemoryAvailable():
                return TelemetrySample()
            tele = api.playersVehicleTelemetry()
            return self._telemetry_to_sample(tele)
        except Exception:  # noqa: BLE001
            return TelemetrySample()

    def read_scoring(self) -> LiveScoring:
        """Скоринг игрока: playersVehicleScoring() + rF2ScoringInfo -> LiveScoring.

        При недоступной shared memory или ошибке чтения возвращает
        LiveScoring() со значениями по умолчанию — без исключений.
        """
        api = self._ensure_api()
        if api is None:
            return LiveScoring()
        try:
            if not api.isSharedMemoryAvailable():
                return LiveScoring()
            scor = api.playersVehicleScoring()
            # on_track — из API (Rf2Ext.mInRealtimeFC), не из struct:
            try:
                on_track = bool(api.isOnTrack())
            except Exception:  # noqa: BLE001
                on_track = False
            track_name = ""
            try:
                info = api.Rf2Scor.mScoringInfo
                track_name = self._decode_c_string(info.mTrackName)
            except Exception:  # noqa: BLE001
                track_name = ""
            # lap_number берём из TELEMETRY-структуры (mLapNumber — "current lap
            # number"); в scoring-struct только mTotalLaps ("laps completed").
            lap_number = None
            try:
                lap_number = int(api.playersVehicleTelemetry().mLapNumber)
            except Exception:  # noqa: BLE001
                lap_number = None
            ls = self._scoring_to_live(scor, track_name=track_name, on_track=on_track)
            if lap_number is not None:
                ls.lap_number = lap_number
            return ls
        except Exception:  # noqa: BLE001
            return LiveScoring()

    def close(self) -> None:
        """Освобождает API (mmap) и ссылки; идемпотентен."""
        if self._api is not None:
            try:
                self._api.close()
            except Exception:  # noqa: BLE001
                pass
        self._api = None
        self._api_module = None


class MockLiveTelemetryReader:
    """Mock-адаптер live-телеметрии для тестов.

    Генерирует правдоподобную последовательность отсчётов TelemetrySample:
    50 Гц, время = i * 0.02, скорости/ pedali/углы — из детерминированных
    синусоид (без случайности: воспроизводимость для golden-проверок).
    """

    SAMPLE_RATE_HZ = 50.0
    TIME_STEP = 0.02

    def __init__(self, start_index: int = 0) -> None:
        self._i = start_index

    def available(self) -> bool:
        return True

    def read_sample(self) -> TelemetrySample:
        i = self._i
        self._i += 1
        t = i * self.TIME_STEP
        w = 2.0 * math.pi * t
        # детерминированные "гоночные" сигналы (синусоиды, период ~4-8 с)
        speed = 120.0 + 80.0 * math.sin(w / 4.0)          # км/ч, 40..200
        rpm = 4000.0 + 3000.0 * (0.5 + 0.5 * math.sin(w / 5.0))
        throttle = min(1.0, max(0.0, 0.5 + 0.5 * math.sin(w / 2.0)))
        brake = min(1.0, max(0.0, 0.8 * max(0.0, math.sin(w / 3.0))))
        steering = 45.0 * math.sin(w / 3.0)               # град
        yaw_rate = 30.0 * math.sin(w / 3.0)               # град/с
        gear = int(min(8.0, max(1.0, speed / 30.0)))     # 1..8 по скорости
        return TelemetrySample(
            time=t,
            speed=round(speed, 3),
            rpm=round(rpm, 1),
            throttle=round(throttle, 4),
            brake=round(brake, 4),
            steering=round(steering, 3),
            yaw_rate=round(yaw_rate, 3),
            gear=gear,
            wheel_speed_fl=round(speed / 3.6, 2),
            wheel_speed_fr=round(speed / 3.6, 2),
            wheel_speed_rl=round(speed / 3.6, 2),
            wheel_speed_rr=round(speed / 3.6, 2),
            lateral_accel=round(0.5 * math.sin(w / 3.0), 3),
            longitudinal_accel=round(0.4 * math.cos(w / 2.0), 3),
            tire_fl_inner=round(90.0 + 5.0 * math.sin(w / 6.0), 2),
            tire_fl_middle=round(92.0 + 5.0 * math.sin(w / 6.0), 2),
            tire_fl_outer=round(94.0 + 5.0 * math.sin(w / 6.0), 2),
            tire_fr_inner=round(90.0 + 5.0 * math.cos(w / 6.0), 2),
            tire_fr_middle=round(92.0 + 5.0 * math.cos(w / 6.0), 2),
            tire_fr_outer=round(94.0 + 5.0 * math.cos(w / 6.0), 2),
            tire_rl_inner=round(88.0 + 4.0 * math.sin(w / 7.0), 2),
            tire_rl_middle=round(90.0 + 4.0 * math.sin(w / 7.0), 2),
            tire_rl_outer=round(92.0 + 4.0 * math.sin(w / 7.0), 2),
            tire_rr_inner=round(88.0 + 4.0 * math.cos(w / 7.0), 2),
            tire_rr_middle=round(90.0 + 4.0 * math.cos(w / 7.0), 2),
            tire_rr_outer=round(92.0 + 4.0 * math.cos(w / 7.0), 2),
            suspension_travel_fl=0.0,
            suspension_travel_fr=0.0,
            suspension_travel_rl=0.0,
            suspension_travel_rr=0.0,
            brake_temp_fl=round(250.0 + 50.0 * brake, 1),
            brake_temp_fr=round(240.0 + 50.0 * brake, 1),
            brake_temp_rl=round(200.0 + 40.0 * brake, 1),
            brake_temp_rr=round(200.0 + 40.0 * brake, 1),
        )

    def read_scoring(self) -> LiveScoring:
        """Mock-скоринг: дефолтный LiveScoring (Phase 5a, для паритета API)."""
        return LiveScoring()

    def close(self) -> None:
        return None


def live_reader(mock: bool = False) -> LiveTelemetryReader:
    """Фабрика адаптера live-телеметрии.

    ``mock=True`` -> детерминированный MockLiveTelemetryReader (тесты);
    ``mock=False`` (по умолчанию) -> реальный LiveTelemetryReader
    (ленивая обёртка над vendored pyRfactor2SharedMemory; при отсутствии
    shared memory деградирует до пустых отсчётов, не падая).
    """
    if mock:
        return MockLiveTelemetryReader()
    return LiveTelemetryReader()
