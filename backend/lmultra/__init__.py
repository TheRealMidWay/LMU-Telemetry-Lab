"""LMUltra — локальная система анализа телеметрии и рекомендаций
по сетапу для Le Mans Ultimate (LMU).

Шаг 1: модели данных + адаптеры ввода + синтетические данные.
Шаг 2: анализатор телеметрии — профиль стиля вождения по «поворотной»
телеметрии (торможение / повороты / выход / шины).
Шаг 3: рекомендательный движок — матрица правил «симптом → правка»,
патчер сетапа (_tuned.svm), отчёты Markdown/JSON, CLI.
Шаг 4 (Phase 4a): сегментация записи по кругам — модель Lap и функции
segment_laps/best_lap (границы круга определяет событие 'Lap').
Phase 5b: live-путь — RollingTelemetryBuffer (кольцевой буфер отсчётов
-> колоночный TelemetryData) и compute_live_timing (LiveScoring ->
LiveTiming: текущий сектор/круг + gap к лучшему).
Phase 5e: live-рантайр — run_live_overlay (цикл тиков + запись HTML-
кадра), serve_overlay (HTTP-сервер оверлея) и make_live_reader
(фабрика ридера с деградацией на Mock без реальной LMU).
Phase 8: оконный хост оверлея — open_overlay_window / run_overlay_window
(безрамочное topmost click-through окно поверх игры: Edge/Chrome --app
+ Win32-стили) и helpers find_browser / parse_window_size /
default_position / build_browser_args / process_tree_pids /
find_overlay_window / style_overlay_window / OverlayWindowHandle.
Phase 10: живой трекер сплитов — LiveSplitsTracker / SplitsState
(реальное время текущего сектора, реальный таймер круга и дельта к
лучшему на сплитах по переходам sector и точному sample.time).
Ядро — только stdlib; внешние библиотеки (duckdb, ldparser,
sharedMemoryAPI, psutil) подключаются ЛЕНИВО/опционально, поэтому
пакет импортируется и без них.
"""

__version__ = "0.1.0"

from lmultra.adapters.duckdb import (  # noqa: F401
    DuckDBReader,
    MockDuckDBReader,
    duckdb_reader,
)
from lmultra.lap_segmentation import (  # noqa: F401
    best_lap,
    segment_laps,
)
from lmultra.live_buffer import RollingTelemetryBuffer  # noqa: F401
from lmultra.live_engine import LiveCoachEngine  # noqa: F401
from lmultra.live_log import LiveSessionLogger  # noqa: F401
from lmultra.live_overlay import (  # noqa: F401
    OverlayState,
    build_overlay_state,
)
from lmultra.live_runner import (  # noqa: F401
    DEFAULT_TITLE,
    OverlayRequestHandler,
    OverlayStateHolder,
    make_live_reader,
    run_live_overlay,
    serve_overlay,
    stop_overlay,
)
from lmultra.live_splits import (  # noqa: F401
    LiveSplitsTracker,
    SplitsState,
)
from lmultra.live_timing import (  # noqa: F401
    LiveTiming,
    compute_live_timing,
)
from lmultra.models import Lap  # noqa: F401
from lmultra.overlay_render import (  # noqa: F401
    format_delta,
    format_lap_time,
    render_overlay,
    write_overlay,
)
from lmultra.overlay_window import (  # noqa: F401
    OverlayWindowHandle,
    build_browser_args,
    default_position,
    find_browser,
    find_overlay_window,
    open_overlay_window,
    parse_window_size,
    process_tree_pids,
    run_overlay_window,
    style_overlay_window,
)
from lmultra.sector_analysis import (  # noqa: F401
    SectorLoss,
    SectorLossReport,
    SectorTimes,
    extract_sector_times,
    sector_losses,
)
from lmultra.setup_advisor import (  # noqa: F401
    SetupRecommendation,
    apply_and_save_tuned,
    patch_setup,
    recommend_setup,
)

__all__ = [
    "DuckDBReader",
    "MockDuckDBReader",
    "duckdb_reader",
    "SetupRecommendation",
    "apply_and_save_tuned",
    "patch_setup",
    "recommend_setup",
    "Lap",
    "best_lap",
    "segment_laps",
    "SectorTimes",
    "SectorLoss",
    "SectorLossReport",
    "extract_sector_times",
    "sector_losses",
    "RollingTelemetryBuffer",
    "LiveCoachEngine",
    "LiveSessionLogger",
    "OverlayState",
    "build_overlay_state",
    "DEFAULT_TITLE",
    "OverlayRequestHandler",
    "OverlayStateHolder",
    "make_live_reader",
    "run_live_overlay",
    "serve_overlay",
    "stop_overlay",
    "LiveSplitsTracker",
    "SplitsState",
    "format_lap_time",
    "format_delta",
    "render_overlay",
    "write_overlay",
    "OverlayWindowHandle",
    "build_browser_args",
    "default_position",
    "find_browser",
    "find_overlay_window",
    "open_overlay_window",
    "parse_window_size",
    "process_tree_pids",
    "run_overlay_window",
    "style_overlay_window",
    "LiveTiming",
    "compute_live_timing",
]
