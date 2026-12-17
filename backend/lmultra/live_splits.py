"""Live-трекер сплитов по переходам секторов (Phase 10).

``LiveSplitsTracker`` — stateful-трекер, считающий РЕАЛЬНОЕ время
текущего сектора и дельту к лучшему на сплитах (Coach Dave style) по
наблюдению переходов сектора (scoring.sector 1→2→3→1) и точного
времени сессии (``TelemetrySample.time`` / mElapsedTime, тикер ~20 Гц,
шаг ~0.06–0.08 с).

Зачем (факты живого лога logs/live_20261216_013419.jsonl, круг
118.44 с, лучший S1=24.13): rF2/LMU scoring ВО ВРЕМЯ КРУГА НЕ
заполняет mLastSector1/mLastSector2 (они None весь круг), поэтому
старая формула gap = current_sector_time − best_sector_N сравнивала
частичный незавершённый сектор с полным лучшим и давала бред
(«S1: -24.13 с» в начале сектора). Трекер считает секции от фиксированных
границ и точного времени сессии — погрешности не накапливаются.

Правила (контракт Phase 10):
  1. Недействительный тик (session_time is None / not on_track /
     in_pits / sector вне 1..3) — сброс текущего круга (s1/s2/cum2/
     current_sector_time/delta=None, split_index=0, lap_start=None,
     границы=None) и возврат состояния с sector/lap_number из timing.
  2. Граница перехода сектора: T = (prev_time + session_time) / 2 —
     середина между предыдущим и текущим тиком (ошибка ±полшага,
     ~0.03 с при шаге 0.06 с).
  3. Первое наблюдение (или после сброса) в середине круга: сид по
     current_lap_time ТОЛЬКО для sector == 1 (mTimeIntoLap — НЕ часы:
     растёт пропорционально дистанции, замирает при скорости 0, шаг
     0.2 с): lap_start = session_time − current_lap_time,
     boundary = lap_start; для sector 2/3 — сид НЕ делать
     (lap_start=None): граница текущего сектора неизвестна
     (current_sector_time=None до следующего перехода).
  4. Переходы (prev_sector != sector, оба в 1..3):
     - 1→2: T1=T; если lap_start известен: s1 = T1−lap_start,
       delta_to_best = s1 − best_sector1 (если best_sector1 not None);
       split_index=1, last_split=1, граница сектора 2 = T1;
     - 2→3: T2=T; если T1 и lap_start известны: s2 = T2−T1,
       cum2 = T2−lap_start, delta_to_best = cum2 − (best_sector1 +
       best_sector2) — только если ОБА not None; split_index=2,
       last_split=2, граница сектора 3 = T2;
     - 3→1 (новый круг): T0=T; lap_start=T0; граница сектора 1 = T0;
       сброс s1/s2/cum2/split_index/last_split/delta=None. Границу
       круга определять по сектору 3→1, а НЕ по lap_number (при
       пересечении линии бывает артефакт: сначала растёт lap_number
       при sector=3, через ~0.2 с sector=1);
     - любой другой скачок (1→3, 2→1, 3→2 и т.п.) — сброс как в п.1
       + сид по п.3.
  5. current_sector_time на каждом тике: если lap_start и граница
     текущего сектора известны — session_time − граница (если < 0 →
     None); иначе None.
  6. delta_to_best и last_split СОХРАНЯЮТСЯ весь сектор до следующего
     сплита/круга/сброса (в секторе 2 весь сектор висит дельта S1, в
     секторе 3 — накопленная S1+S2). В секторе 1 нового круга
     delta_to_best=None (там работает gap_last_lap из scoring).
  7. Погрешности не накапливать: всё считается от session_time и
     зафиксированных границ.

Дополнение (живой лог): SplitsState.current_lap_time — РЕАЛЬНЫЙ
таймер круга: session_time − lap_start (если lap_start известен и
результат >= 0, иначе None). Это НЕ mTimeIntoLap
(scoring.current_lap_time): тот растёт пропорционально дистанции (за
118.6 с реального времени круга дошёл только до ~105, при скорости 0
замирает, шаг 0.2 с).

Только stdlib; никакого глобального состояния — трекер это объект-
экземпляр (LiveCoachEngine создаёт свой в __init__ и сбрасывает в
reset()).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from lmultra.live_timing import LiveTiming


@dataclass
class SplitsState:
    """Снимок состояния трекера сплитов (Phase 10).

    Все поля с дефолтами (любой конструктор SplitsState() обратно
    совместим). None означает «данных нет» (не выдумываем значения).
    """

    lap_number: Optional[int] = None
    sector: int = 0
    s1: Optional[float] = None
    s2: Optional[float] = None
    cum2: Optional[float] = None
    current_sector_time: Optional[float] = None
    split_index: int = 0  # сколько сплитов пройдено в текущем круге (0/1/2)
    last_split: int = 0  # метка последнего сплита (1 или 2; 0 = сплитов нет)
    delta_to_best: Optional[float] = None  # дельта к лучшему на последнем сплите
    current_lap_time: Optional[float] = None  # РЕАЛЬНЫЙ таймер круга (session − lap_start)


class LiveSplitsTracker:
    """Stateful-трекер сплитов по переходам секторов (Phase 10).

    ``update(timing, session_time)`` — один тик: принимает
    санитизированный LiveTiming (результат compute_live_timing) и
    точное время сессии (TelemetrySample.time / mElapsedTime, сек),
    возвращает СВЕЖУЮ копию SplitsState (без алиасинга внутреннего
    состояния — можно сохранять/сравнивать в тестах). Глобального
    состояния нет: каждая экземпляр-живёт сама по себе.
    """

    def __init__(self) -> None:
        self.reset()

    # -- внутреннее состояние -------------------------------------------

    def reset(self) -> None:
        """Полный сброс трекера (круг/сплиты/границы/предыдущий тик)."""
        self._lap_number: Optional[int] = None
        self._sector: int = 0
        self._lap_start: Optional[float] = None
        self._t1: Optional[float] = None  # граница 1→2 текущего круга
        self._boundary: Optional[float] = None  # начало ТЕКУЩЕГО сектора
        self._s1: Optional[float] = None
        self._s2: Optional[float] = None
        self._cum2: Optional[float] = None
        self._split_index: int = 0
        self._last_split: int = 0
        self._delta_to_best: Optional[float] = None
        self._prev_time: Optional[float] = None
        self._prev_sector: Optional[int] = None
        self._prev_lap: Optional[int] = None

    def _reset_lap(self) -> None:
        """Сброс текущего круга (правило 1): сплиты/границы/предыдущий тик."""
        self._lap_start = None
        self._t1 = None
        self._boundary = None
        self._s1 = None
        self._s2 = None
        self._cum2 = None
        self._split_index = 0
        self._last_split = 0
        self._delta_to_best = None
        self._prev_time = None
        self._prev_sector = None
        self._prev_lap = None

    def _seed(self, timing: LiveTiming, session_time: float) -> None:
        """Сид в середине круга (правило 3 + дополнение живого лога).

        Сид по current_lap_time только для sector == 1 (mTimeIntoLap —
        НЕ часы, но для сектора 1 он единственный ориентир старта
        круга); для sector 2/3 сид НЕ делать: lap_start=None, граница
        неизвестна до следующего перехода.
        """
        if timing.sector == 1 and timing.current_lap_time is not None:
            self._lap_start = session_time - timing.current_lap_time
            self._boundary = self._lap_start
        else:
            self._lap_start = None
            self._boundary = None

    def _snapshot(self, timing: LiveTiming,
                  session_time: Optional[float]) -> SplitsState:
        """Свежая копия SplitsState (без алиасинга внутреннего состояния)."""
        current_sector_time: Optional[float] = None
        current_lap_time: Optional[float] = None
        if session_time is not None:
            # Правило 5: время текущего сектора — если известны lap_start
            # И граница текущего сектора.
            if self._lap_start is not None and self._boundary is not None:
                value = session_time - self._boundary
                if value >= 0:
                    current_sector_time = value
            # РЕАЛЬНЫЙ таймер круга (дополнение): session_time − lap_start
            # (mTimeIntoLap НЕ часы — не используем его как таймер).
            if self._lap_start is not None:
                value = session_time - self._lap_start
                if value >= 0:
                    current_lap_time = value
        return SplitsState(
            lap_number=timing.lap_number,
            sector=timing.sector,
            s1=self._s1,
            s2=self._s2,
            cum2=self._cum2,
            current_sector_time=current_sector_time,
            split_index=self._split_index,
            last_split=self._last_split,
            delta_to_best=self._delta_to_best,
            current_lap_time=current_lap_time,
        )

    # -- публичный API ----------------------------------------------------

    def update(self, timing: LiveTiming,
               session_time: Optional[float]) -> SplitsState:
        """Один тик трекера -> свежая копия SplitsState.

        Аргументы:
          timing — санитизированный LiveTiming (compute_live_timing):
            sector 0..3, best_sector1/2, in_pits, on_track,
            current_lap_time, lap_number;
          session_time — точное время сессии (TelemetrySample.time /
            mElapsedTime, сек); None — сброс текущего круга.

        Возвращает:
          СВЕЖИЙ SplitsState (копия, а не ссылка на внутреннее
          состояние — безопасно сохранять/сравнивать в тестах).
        """
        sector = timing.sector

        # Правило 1: неделиствительный тик -> сброс текущего круга.
        if (session_time is None or not timing.on_track
                or timing.in_pits or sector not in (1, 2, 3)):
            self._reset_lap()
            return self._snapshot(timing, session_time)

        if self._prev_sector is None:
            # Правило 3: первое наблюдение (или после сброса) — сид.
            self._seed(timing, session_time)
        elif sector != self._prev_sector:
            # Правило 2: граница перехода — середина между предыдущим
            # и текущим тиком (ошибка ±полшага ~0.03 с).
            prev_time = (self._prev_time if self._prev_time is not None
                         else session_time)
            t = (prev_time + session_time) / 2.0
            prev = self._prev_sector
            if (prev, sector) == (1, 2):
                # S1-сплит: граница сектора 2 = T.
                self._t1 = t
                self._boundary = t
                self._split_index = 1
                self._last_split = 1
                if self._lap_start is not None:
                    self._s1 = t - self._lap_start
                    self._delta_to_best = (
                        self._s1 - timing.best_sector1
                        if timing.best_sector1 is not None else None
                    )
                else:
                    self._s1 = None
                    self._delta_to_best = None
            elif (prev, sector) == (2, 3):
                # S2-сплит: накопленная дельта S1+S2.
                self._boundary = t
                self._split_index = 2
                self._last_split = 2
                if self._t1 is not None and self._lap_start is not None:
                    self._s2 = t - self._t1
                    self._cum2 = t - self._lap_start
                    if (timing.best_sector1 is not None
                            and timing.best_sector2 is not None):
                        self._delta_to_best = (
                            self._cum2 - timing.best_sector1
                            - timing.best_sector2
                        )
                    else:
                        self._delta_to_best = None
                else:
                    self._s2 = None
                    self._cum2 = None
                    self._delta_to_best = None
            elif (prev, sector) == (3, 1):
                # Новый круг: граница круга = T (по СЕКТОРУ 3→1, не по
                # lap_number — артефакт при пересечении линии).
                self._lap_start = t
                self._boundary = t
                self._t1 = None
                self._s1 = None
                self._s2 = None
                self._cum2 = None
                self._split_index = 0
                self._last_split = 0
                self._delta_to_best = None
                self._prev_lap = timing.lap_number
            else:
                # Любой другой скачок (1→3, 2→1, 3→2 и т.п.) — сброс
                # как в правиле 1 + сид по правилу 3.
                self._reset_lap()
                self._seed(timing, session_time)
        # Правило 6: тот же сектор — delta_to_best/last_split сохранятся
        # весь сектор (здесь структурно ничего не меняем).

        self._prev_sector = sector
        self._prev_time = session_time
        return self._snapshot(timing, session_time)


__all__ = ["LiveSplitsTracker", "SplitsState"]