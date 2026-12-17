"""CLI LMUltra (Шаг 3): от телеметрии к отчёту и tuned-сетапу.

main(argv) -> int:
  1. генерирует телеметрию по --style (synthetic.generator);
  2. строит DriverStyleProfile (telemetry_analyzer.analyze_driver_style);
  3. загружает сетап (--setup .svm или synthetic generate_synthetic_svm);
  4. формирует рекомендации (setup_advisor.recommend_setup);
  5. при непустом списке правил сохраняет <car>_<track>_tuned.svm;
  6. пишет report.md / report.json в --out и печатает Markdown в stdout.

Сабкоманда 'live' (Phase 5e/8): live-оверлей — файл (--output, по
умолчанию overlay.html), HTTP-сервер (--serve PORT) или оконный хост
поверх игры (--window: Edge/Chrome --app + Win32-стили, безрамочное
topmost click-through окно; включает serve-режим, порт по умолчанию
8081, размер --window-size 'WxH', позиция --window-pos 'X,Y').
Аргументы --rate (Гц), --mock (MockLiveTelemetryReader вместо реальной
shared memory), --title. См. live_runner.run_live_overlay /
live_runner.serve_overlay / overlay_window.open_overlay_window.

Только stdlib (argparse / pathlib / http.server / ctypes / subprocess /
tempfile); никаких внешних зависимостей (psutil — опционально).
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from lmultra.adapters.svm import load_svm
from lmultra.adapters.shared_memory import MockLiveTelemetryReader
from lmultra.live_engine import LiveCoachEngine
from lmultra.live_log import LiveSessionLogger
from lmultra.live_runner import (
    DEFAULT_TITLE,
    make_live_reader,
    run_live_overlay,
    serve_overlay,
    stop_overlay,
)
from lmultra.overlay_window import (
    default_position,
    open_overlay_window,
    parse_window_size,
)
from lmultra.report import render_json_report, render_markdown_report
from lmultra.setup_advisor import (
    apply_and_save_tuned,
    patch_setup,
    recommend_setup,
)
from lmultra.synthetic.generator import (
    generate_corner_telemetry,
    generate_synthetic_svm,
)
from lmultra.telemetry_analyzer import analyze_driver_style


def _telemetry_for_style(style: str):
    """Телеметрия под выбранный стиль вождения (детерминированная)."""
    if style == "understeer":
        # bias=15.0 > BALANCE_THRESH (8.0 deg/s) — устойчивая классификация.
        return generate_corner_telemetry(understeer_bias=15.0)
    if style == "oversteer":
        # bias=15.0 > BALANCE_THRESH (8.0 deg/s) — устойчивая классификация.
        return generate_corner_telemetry(oversteer_bias=15.0)
    if style == "aggressive":
        return generate_corner_telemetry(inject_lockup=True, inject_wheelspin=True)
    return generate_corner_telemetry()  # neutral (по умолчанию)


def _parse_window_pos(spec: Optional[str]) -> tuple[Optional[int], Optional[int]]:
    """'X,Y' -> (x, y); None -> (None, None) (авто: низ-лево экрана).

    ValueError на мусор (отрицательные координаты допустимы).
    """
    if spec is None:
        return None, None
    parts = str(spec).replace(" ", "").split(",")
    if len(parts) != 2:
        raise ValueError(
            f"--window-pos: ожидается формат 'X,Y' (например '100,700'), "
            f"получено {spec!r}"
        )
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        raise ValueError(
            f"--window-pos: ожидаются целые числа, получено {spec!r}"
        ) from None


def _run_live(args: argparse.Namespace) -> int:
    """Сабкоманда 'live': live-оверлей в файл / HTTP-сервер / оконный хост.

    --serve PORT  -> serve_overlay(engine, ...) с фоновым тикером
                     (tick_rate_hz=args.rate) и meta refresh
                     (refresh_s=args.refresh) + hold до Ctrl+C;
    --window      -> то же + оконный хост поверх игры
                     (open_overlay_window: Edge/Chrome --app + Win32
                     стили; порт по умолчанию 8081, URL с ?window=1);
    иначе         -> run_live_overlay(...) до Ctrl+C (внутри уже есть
                     KeyboardInterrupt-обработка).

    Логирование сессии ВСЕГДА включено: --log PATH (или авто-путь
    logs/live_<YYYYmmdd_HHMMSS>.jsonl в CWD, каталог создаётся).
    Печатает инфо-строки (куда пишет / порт / путь лога / вид ридера /
    размер и позиция окна) — без спама. Reader: --mock ->
    MockLiveTelemetryReader; иначе live_reader(mock=False) с
    деградацией на Mock (внутри make_live_reader).
    """
    reader = make_live_reader(mock=args.mock)
    log_path = Path(args.log).resolve() if args.log else (
        Path.cwd() / "logs" / f"live_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
    )
    reader_kind = (
        "mock (деградация)"
        if isinstance(reader, MockLiveTelemetryReader)
        else "реальный shm"
    )
    # Phase 8: --window включает serve-режим (оконный хост поверх игры);
    # без --serve порт по умолчанию 8081.
    serve_mode = bool(args.window) or args.serve is not None
    if serve_mode:
        port = args.serve if args.serve is not None else 8081
        # Валидация оконных аргументов ДО старта сервера (fail fast).
        width = height = x = y = None
        if args.window:
            try:
                width, height = parse_window_size(args.window_size)
            except ValueError as exc:
                print(f"[lmultra] --window-size: {exc}", file=sys.stderr)
                return 2
            try:
                x, y = _parse_window_pos(args.window_pos)
            except ValueError as exc:
                print(f"[lmultra] {exc}", file=sys.stderr)
                return 2
        engine = LiveCoachEngine(reader)
        logger = LiveSessionLogger(
            log_path,
            meta={
                "reader": type(reader).__name__,
                "mock": isinstance(reader, MockLiveTelemetryReader),
                "rate_hz": args.rate,
                "title": args.title,
            },
        )
        server = serve_overlay(
            engine,
            host="127.0.0.1",
            port=port,
            title=args.title,
            tick_rate_hz=args.rate,
            refresh_s=args.refresh,
            logger=logger,
        )
        if server is None:  # порт занят — сообщение уже напечатано
            logger.close()
            return 1
        handle = None
        if args.window:
            url = f"http://127.0.0.1:{port}/?window=1"
            try:
                handle = open_overlay_window(
                    url,
                    width=width,
                    height=height,
                    x=x,
                    y=y,
                    title=args.title,
                )
            except RuntimeError as exc:
                # Оконный хост не открылся (браузер/окно) — мягкая
                # деградация: HTTP-сервер продолжает отдавать оверлей.
                print(f"[lmultra] оконный хост: {exc}", file=sys.stderr)
        if handle is not None:
            ax, ay = default_position(width, height)
            eff_x = x if x is not None else ax
            eff_y = y if y is not None else ay
            print(
                f"Live-оверлей (окно поверх игры): {url} "
                f"(Ctrl+C — остановить)",
                flush=True,
            )
            print(
                f"Окно: {width}x{height} @ ({eff_x}, {eff_y})", flush=True
            )
        else:
            print(
                f"Live-оверлей: http://127.0.0.1:{port}/ "
                f"(Ctrl+C — остановить)",
                flush=True,
            )
        print(f"Лог сессии: {log_path} ({reader_kind})", flush=True)
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            if handle is not None:
                handle.close()
            stop_overlay(server)
            logger.close()
        return 0

    out = args.output if args.output is not None else "overlay.html"
    print(
        f"Live-оверлей: {out} @ {args.rate:g} Гц, авто-обновление "
        f"{args.refresh:g} с (Ctrl+C — остановить)",
        flush=True,
    )
    print(f"Лог сессии: {log_path} ({reader_kind})", flush=True)
    try:
        run_live_overlay(
            reader=reader,
            output_path=out,
            rate_hz=args.rate,
            title=args.title,
            log_path=str(log_path),
            refresh_s=args.refresh,
        )
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    """Точка входа CLI. Возвращает код возврата (0 — успех)."""
    parser = argparse.ArgumentParser(
        prog="lmultra",
        description="LMUltra — рекомендации по сетапу из телеметрии",
    )
    parser.add_argument(
        "--setup",
        type=str,
        default=None,
        help="путь к .svm сетапу (по умолчанию — синтетический generate_synthetic_svm)",
    )
    parser.add_argument(
        "--style",
        choices=["neutral", "understeer", "oversteer", "aggressive"],
        default="neutral",
        help="какой профиль синтетической телеметрии анализировать",
    )
    parser.add_argument(
        "--out",
        type=str,
        default=".",
        help="каталог вывода отчётов и tuned-сетапа",
    )
    sub = parser.add_subparsers(dest="command")

    live = sub.add_parser(
        "live",
        help="live-оверлей: файл, HTTP-сервер или оконный хост (Phase 5e/8)",
    )
    live.add_argument(
        "--output",
        type=str,
        default=None,
        metavar="PATH",
        help="файл HTML-оверлея (по умолчанию 'overlay.html')",
    )
    live.add_argument(
        "--rate",
        type=float,
        default=20.0,
        metavar="HZ",
        help="частота обновления оверлея, Гц (по умолчанию 20)",
    )
    live.add_argument(
        "--serve",
        type=int,
        default=None,
        metavar="PORT",
        help="опционально: HTTP-сервер оверлея на PORT вместо файла",
    )
    live.add_argument(
        "--mock",
        action="store_true",
        help="MockLiveTelemetryReader вместо реальной shared memory",
    )
    live.add_argument(
        "--title",
        type=str,
        default=DEFAULT_TITLE,
        help=f"заголовок оверлея (по умолчанию '{DEFAULT_TITLE}')",
    )
    live.add_argument(
        "--log",
        type=str,
        default=None,
        metavar="PATH",
        help=(
            "путь JSONL-лога сессии (по умолчанию авто-путь "
            "logs/live_YYYYmmdd_HHMMSS.jsonl в текущем каталоге; "
            "логирование всегда включено)"
        ),
    )
    live.add_argument(
        "--refresh",
        type=float,
        default=0.5,
        metavar="SECONDS",
        help=(
            "период авто-обновления страницы оверлея, секунды (по умолчанию 0.5; "
            "применяется и в serve-режиме, и к файлу)"
        ),
    )
    live.add_argument(
        "--window",
        action="store_true",
        help=(
            "оконный хост поверх игры: безрамочное topmost click-through окно "
            "(Edge/Chrome --app + Win32-стили); включает serve-режим "
            "(порт по умолчанию 8081)"
        ),
    )
    live.add_argument(
        "--window-size",
        type=str,
        default="480x220",
        metavar="WxH",
        help="размер окна оверлея (по умолчанию '480x220')",
    )
    live.add_argument(
        "--window-pos",
        type=str,
        default=None,
        metavar="X,Y",
        help=(
            "позиция левого верхнего угла окна (по умолчанию авто: "
            "низ-лево экрана с отступом)"
        ),
    )

    args = parser.parse_args(argv)

    if getattr(args, "command", None) == "live":
        return _run_live(args)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1-2. Телеметрия -> профиль стиля вождения
    td = _telemetry_for_style(args.style)
    profile = analyze_driver_style(td)

    # 3. Сетап (реальный .svm или синтетический)
    setup = load_svm(args.setup) if args.setup else generate_synthetic_svm()

    # 4. Рекомендации
    recs = recommend_setup(profile, setup)

    # 5. Tuned-сетап (только если есть правки)
    tuned_path: Optional[str] = None
    if recs:
        tuned_setup = patch_setup(setup, recs)
        car = setup.car or "car"
        track = setup.track or "track"
        name = f"{car}_{track}_tuned.svm".replace(" ", "_")
        tuned_path = apply_and_save_tuned(setup, recs, out_dir / name)
    else:
        tuned_setup = setup

    # 6. Отчёты (Markdown + JSON)
    md = render_markdown_report(profile, recs, setup, tuned_setup, tuned_path)
    json_s = render_json_report(profile, recs, setup, tuned_setup, tuned_path)
    (out_dir / "report.md").write_text(md, encoding="utf-8")
    (out_dir / "report.json").write_text(json_s, encoding="utf-8")

    # 7. Печать отчёта в stdout
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
