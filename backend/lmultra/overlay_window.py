"""Оконный хост live-оверлея (Phase 8): окно ПОВЕРХ игры без OBS.

Идея (аналог GOFast): оверлей открывается в браузере Edge/Chrome в
режиме ``--app`` (без рамки/табов браузера), а Win32-стилями окно
превращается в безрамочное topmost click-through окно поверх игры:

- ``find_browser()`` — поиск бинарника браузера (env ``LMULTRA_BROWSER``
  -> Edge в %PROGRAMFILES(X86)%/%PROGRAMFILES%/%LOCALAPPDATA% -> Chrome
  аналогично -> ``shutil.which``);
- чистые/тестируемые helpers: ``parse_window_size`` ('WxH'),
  ``default_position`` (низ-лево экрана с отступом),
  ``build_browser_args`` (аргументы ``--app``/``--window-*``);
- ``process_tree_pids`` — дерево процессов браузера (psutil ОПЦИОНАЛЬНО,
  graceful fallback на {root_pid});
- Win32-часть (ctypes — stdlib): ``find_overlay_window`` (поллинг
  EnumWindows по классу ``Chrome_WidgetWin_1`` + pid дерева/тайтлу),
  ``style_overlay_window`` (GWL_STYLE/GWL_EXSTYLE + SetWindowPos +
  SetLayeredWindowAttributes: безрамочное, topmost, click-through);
- ``OverlayWindowHandle`` — дескриптор открытого окна (процесс + hwnd +
  временный профиль браузера); ``close()`` останавливает процесс
  (best effort) и удаляет временный профиль;
- ``open_overlay_window`` — полный цикл открытия (Popen -> поиск окна ->
  стилизация -> handle); ``run_overlay_window`` — открыть и держать
  окно до Ctrl+C.

На не-Windows модуль импортируется: чистые функции работают везде,
Win32-функции (``find_overlay_window``/``style_overlay_window``) бросают
``RuntimeError`` с понятным текстом. Только stdlib (ctypes/shutil/
subprocess/tempfile); psutil — опционально.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# ── Win32-константы (user32; значения из winuser.h) ────────────────────────
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020
LWA_ALPHA = 0x00000002
HWND_TOPMOST = -1
HWND_TOP = -2
SM_CXSCREEN = 0
SM_CYSCREEN = 1

# Класс окна браузера Chromium (Edge и Chrome одинаковы).
_CHROME_WINDOW_CLASS = "Chrome_WidgetWin_1"

# Формат 'WxH' для parse_window_size (допускаются пробелы вокруг 'x'/'X').
_SIZE_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")


def _require_windows(func_name: str) -> None:
    """Проверка платформы для Win32-функций ( понятная ошибка на др. ОС)."""
    if sys.platform != "win32":
        raise RuntimeError(
            f"{func_name} доступен только на Windows (Win32 user32); "
            "на других ОС используйте HTTP-режим оверлея (serve_overlay)"
        )


def _user32():
    """ctypes-прототипы user32 (64-битные указатели: LONG_PTR = c_ssize_t)."""
    u = ctypes.windll.user32
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_ssize_t,
    ]
    u.SetWindowPos.restype = ctypes.c_bool
    u.SetWindowPos.argtypes = [
        ctypes.c_void_p,  # hWnd
        ctypes.c_void_p,  # hWndInsertAfter
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,  # uFlags
    ]
    u.SetLayeredWindowAttributes.restype = ctypes.c_bool
    u.SetLayeredWindowAttributes.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,  # crKey
        ctypes.c_ubyte,  # bAlpha
        ctypes.c_uint,  # dwFlags
    ]
    u.EnumWindows.restype = ctypes.c_bool
    u.EnumWindows.argtypes = [
        ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    u.GetWindowThreadProcessId.restype = ctypes.c_ulong
    u.GetWindowThreadProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    u.GetClassNameW.restype = ctypes.c_int
    u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    u.GetWindowTextW.restype = ctypes.c_int
    u.GetWindowTextW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_int,
    ]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    u.IsWindowVisible.restype = ctypes.c_bool
    u.IsWindowVisible.argtypes = [ctypes.c_void_p]
    u.GetSystemMetrics.restype = ctypes.c_int
    u.GetSystemMetrics.argtypes = [ctypes.c_int]
    return u


def find_browser() -> Optional[str]:
    """Путь к бинарнику браузера или None (порядок кандидатов фиксирован).

    1. env ``LMULTRA_BROWSER`` (если файл существует);
    2. Edge: ``%PROGRAMFILES(X86)%`` -> ``%PROGRAMFILES%`` ->
       ``%LOCALAPPDATA%`` + ``Microsoft\\Edge\\Application\\msedge.exe``;
    3. Chrome: те же три корня + ``Google\\Chrome\\Application\\chrome.exe``;
    4. ``shutil.which``: msedge / chrome / chromium.

    Деградация мягкая: несуществующий путь в env не роняет поиск, а
    проваливается к системным кандидатам.
    """
    env = os.environ.get("LMULTRA_BROWSER")
    if env:
        candidate = Path(env)
        if candidate.exists():
            return str(candidate)
    roots = []
    for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            roots.append(Path(base))
    # Сначала все корни для Edge, потом все для Chrome (порядок контракта).
    for rel in (
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Google", "Chrome", "Application", "chrome.exe"),
    ):
        for root in roots:
            candidate = root.joinpath(*rel)
            if candidate.exists():
                return str(candidate)
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def parse_window_size(spec: str) -> tuple[int, int]:
    """'WxH' -> (w, h); ValueError на мусор (пусто/без цифр/без 'x'/нулевое).

    Допустимы пробелы вокруг разделителя и 'x'/'X' в любом регистре.
    """
    match = _SIZE_RE.match(spec) if isinstance(spec, str) else None
    if not match:
        raise ValueError(
            f"формат размера окна: ожидается 'WxH' (например '480x220'), "
            f"получено {spec!r}"
        )
    width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        raise ValueError(
            f"размер окна должен быть положительным: {spec!r}"
        )
    return width, height


def default_position(
    width: int,
    height: int,
    margin: int = 16,
    screen_w: Optional[int] = None,
    screen_h: Optional[int] = None,
) -> tuple[int, int]:
    """Позиция левого верхнего угла: НИЖНИЙ ЛЕВЫЙ угол экрана + отступ.

    ``(margin, screen_h - height - margin)``. Если ``screen_w``/``screen_h``
    не заданы — берутся из ``GetSystemMetrics`` (SM_CXSCREEN/SM_CYSCREEN);
    вне Windows или при сбое метрик — дефолт 1920x1080 (чисто и
    тестируемо, без реального экрана). ``y`` клампится не выше ``margin``,
    если окно выше экрана.
    """
    if screen_w is None or screen_h is None:
        sw, sh = _screen_size()
        screen_w = sw if screen_w is None else screen_w
        screen_h = sh if screen_h is None else screen_h
    x = margin
    y = max(margin, screen_h - height - margin)
    return x, y


def _screen_size() -> tuple[int, int]:
    """(width, height) экрана через GetSystemMetrics; дефолт 1920x1080."""
    if sys.platform == "win32":
        try:
            u = _user32()
            w = u.GetSystemMetrics(SM_CXSCREEN)
            h = u.GetSystemMetrics(SM_CYSCREEN)
            if w > 0 and h > 0:
                return w, h
        except Exception:  # noqa: BLE001 — метрики могут не доступены
            pass
    return 1920, 1080


def build_browser_args(
    url: str,
    width: int,
    height: int,
    x: int,
    y: int,
    profile_dir: str,
) -> list[str]:
    """Аргументы браузера для app-окна оверлея. ЧИСТАЯ функция.

    ``--app=URL`` (окно без интерфейса браузера) + размер/позиция окна +
    изолированный временный профиль + отключение First Run / проверки
    браузера по умолчанию. Одинаковый вход -> побайтово одинаковый вывод.
    """
    return [
        f"--app={url}",
        f"--window-size={width},{height}",
        f"--window-position={x},{y}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]


def process_tree_pids(root_pid: int) -> set[int]:
    """PID'ы дерева процессов: psutil (children recursive) если есть.

    Graceful fallback: без psutil (или при сбое psutil) возвращается
    ``{root_pid}`` — поиск окна по pid дерева деградирует до поиска
    по корневому процессу (title-фолбэк в ``find_overlay_window``
    перекрывает остаточный случай).
    """
    try:
        import psutil
    except ImportError:
        return {root_pid}
    try:
        root = psutil.Process(root_pid)
        pids = {root.pid}
        pids.update(child.pid for child in root.children(recursive=True))
        return pids
    except Exception:  # noqa: BLE001 — NoSuchProcess и т.п. -> корень
        return {root_pid}


def find_overlay_window(
    pid: int,
    title: Optional[str] = None,
    timeout: float = 10.0,
) -> Optional[int]:
    """HWND окна оверлея браузера или None по таймауту (поллинг EnumWindows).

    Ищутся ВИДИМЫЕ top-level окна класса ``Chrome_WidgetWin_1``, чей pid
    входит в ``process_tree_pids(pid)``; если ``title`` задан и дерево
    не сработало — дополнительное совпадение по ``GetWindowTextW == title``
    (фолбэк для браузеров, пересылающих окно другому процессу). Поллинг
    через ``time.sleep(0.1)`` до ``timeout`` секунд; None — окно не
    появилось (без исключения).
    """
    _require_windows("find_overlay_window")
    u = _user32()
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        hwnd = _scan_overlay_window(u, pid, title)
        if hwnd is not None:
            return hwnd
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def _scan_overlay_window(u, pid: int, title: Optional[str]) -> Optional[int]:
    """Один проход EnumWindows: первое подходящее окно или None."""
    pids = process_tree_pids(pid)
    found: list[int] = []

    def _callback(hwnd, _lparam):  # noqa: ANN001 — контракт WINFUNCTYPE
        try:
            if not u.IsWindowVisible(hwnd):
                return True
            cls_buf = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(hwnd, cls_buf, 64)
            if cls_buf.value != _CHROME_WINDOW_CLASS:
                return True
            proc_id = ctypes.c_ulong(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if int(proc_id.value) in pids:
                found.append(int(hwnd))
                return False
            if title is not None:
                length = u.GetWindowTextLengthW(hwnd)
                if length > 0:
                    text_buf = ctypes.create_unicode_buffer(length + 1)
                    u.GetWindowTextW(hwnd, text_buf, length + 1)
                    if text_buf.value == title:
                        found.append(int(hwnd))
                        return False
        except Exception:  # noqa: BLE001 — одно окно не должно ронять обход
            pass
        return True  # продолжать перечисление

    proc = ctypes.WINFUNCTYPE(
        ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p
    )(_callback)
    u.EnumWindows(proc, 0)
    return found[0] if found else None


def style_overlay_window(
    hwnd: int,
    x: int,
    y: int,
    width: int,
    height: int,
    topmost: bool = True,
    click_through: bool = True,
) -> None:
    """Стилизация окна оверлея: безрамочное + topmost + click-through.

    Win32 (ctypes user32, 64-битные GetWindowLongPtrW/SetWindowLongPtrW):

    1. ``GWL_STYLE``: убрать ``WS_CAPTION | WS_THICKFRAME | WS_SYSMENU |
       WS_MINIMIZEBOX | WS_MAXIMIZEBOX`` (без рамки/заголовка/кнопок);
    2. ``GWL_EXSTYLE``: добавить ``WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE``
       (+ ``WS_EX_TOPMOST`` если topmost; + ``WS_EX_LAYERED |
       WS_EX_TRANSPARENT`` если click_through — клики мыши проходят
       СКВОЗЬ окно в игру под ним);
    3. ``SetWindowPos``: позиция/размер + ``SWP_FRAMECHANGED |
       SWP_NOACTIVATE | SWP_SHOWWINDOW`` (перерисовка рамки);
    4. если layered — ``SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)``
       (полная непрозрачность окна; через HTML-фон, см. opaque_bg).
    """
    _require_windows("style_overlay_window")
    u = _user32()
    # 1. Обычный стиль: без_caption/thickframe/sysmenu/min/max.
    style = u.GetWindowLongPtrW(hwnd, GWL_STYLE)
    style &= ~(
        WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
    )
    u.SetWindowLongPtrW(hwnd, GWL_STYLE, style)
    # 2. Расширенный стиль: tool window + no activate (+topmost/layered).
    ex_style = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    ex_style |= WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    if topmost:
        ex_style |= WS_EX_TOPMOST
    if click_through:
        ex_style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style)
    # 3. Позиция/размер + перерисовка рамки (окно не активируется).
    u.SetWindowPos(
        hwnd,
        HWND_TOPMOST if topmost else HWND_TOP,
        x,
        y,
        width,
        height,
        SWP_FRAMECHANGED | SWP_NOACTIVATE | SWP_SHOWWINDOW,
    )
    # 4. Layered-альфа 255: окно непрозрачно ЦЕЛИКОМ (фон задаёт HTML).
    if click_through:
        u.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)


@dataclass
class OverlayWindowHandle:
    """Дескриптор открытого оконного хоста: процесс + hwnd + профиль.

    ``close()`` — best effort: остановить процесс браузера (дерево, если
    доступен psutil; иначе корневой) и удалить временный профиль
    (``ignore_errors``). Вызывать ОДИН раз (идемпотентность не важна:
    повторный close безопасен, но смысла не имеет).
    """

    proc: subprocess.Popen
    hwnd: int
    profile_dir: str

    def close(self) -> None:
        """Остановить браузер и удалить временный профиль (best effort)."""
        # Дерево процессов (psutil если доступен) — иначе только корень.
        try:
            import psutil

            root = psutil.Process(self.proc.pid)
            for child in root.children(recursive=True):
                try:
                    child.terminate()
                except Exception:  # noqa: BLE001 — best effort
                    pass
            try:
                root.terminate()
            except Exception:  # noqa: BLE001 — best effort
                pass
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 — best effort
            pass
        # Гарантия: корневой процесс всё равно остановлен. KeyboardInterrupt
        # (второй Ctrl+C во время close) не должен прервать очистку профиля.
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
            self.proc.wait(timeout=5)
        except (Exception, KeyboardInterrupt):  # kill как последний рубеж
            try:
                self.proc.kill()
            except (Exception, KeyboardInterrupt):  # noqa: BLE001
                pass
        shutil.rmtree(self.profile_dir, ignore_errors=True)


def open_overlay_window(
    url: str,
    *,
    width: int = 480,
    height: int = 220,
    x: Optional[int] = None,
    y: Optional[int] = None,
    browser: Optional[str] = None,
    title: Optional[str] = None,
    topmost: bool = True,
    click_through: bool = True,
    timeout: float = 10.0,
) -> OverlayWindowHandle:
    """Открыть оверлей в безрамочном topmost click-through окне браузера.

    Цикл: ``browser or find_browser()`` (иначе RuntimeError с подсказкой)
    -> ``(x, y) or default_position(width, height)`` -> временный профиль
    (``tempfile.mkdtemp``) -> ``Popen`` браузера с ``build_browser_args``
    (stdout/stderr DEVNULL) -> ``find_overlay_window`` (если окно не
    появилось за ``timeout`` — terminate процесса, cleanup профиля и
    RuntimeError с понятным текстом) -> ``style_overlay_window`` ->
    ``OverlayWindowHandle``. Владелец обязан вызвать ``handle.close()``
    (остановка браузера + удаление профиля).
    """
    if browser is None:
        browser = find_browser()
    if not browser:
        raise RuntimeError(
            "браузер не найден: установите Microsoft Edge или Chrome "
            "либо укажите путь к бинарнику в переменной окружения "
            "LMULTRA_BROWSER"
        )
    if x is None or y is None:
        auto_x, auto_y = default_position(width, height)
        x = auto_x if x is None else x
        y = auto_y if y is None else y
    profile_dir = tempfile.mkdtemp(prefix="lmultra_overlay_")
    args = [browser] + build_browser_args(
        url, width, height, x, y, profile_dir
    )
    proc = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        hwnd = find_overlay_window(proc.pid, title=title, timeout=timeout)
        if hwnd is None:
            raise RuntimeError(
                f"окно оверлея не появилось за {timeout:g} с: браузер "
                f"{browser!r} не создал окно (нет десктоп-сессии?) или URL "
                f"недоступен: {url}"
            )
        style_overlay_window(
            hwnd, x, y, width, height,
            topmost=topmost, click_through=click_through,
        )
    except Exception:
        # Любая ошибка после Popen — остановить браузер и убрать профиль.
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(profile_dir, ignore_errors=True)
        raise
    return OverlayWindowHandle(proc=proc, hwnd=hwnd, profile_dir=profile_dir)


def run_overlay_window(
    url: str,
    *,
    width: int = 480,
    height: int = 220,
    x: Optional[int] = None,
    y: Optional[int] = None,
    browser: Optional[str] = None,
    title: Optional[str] = None,
    topmost: bool = True,
    click_through: bool = True,
) -> int:
    """Открыть окно оверлея и держать его до Ctrl+C; вернуть 0.

    Открытие — ``open_overlay_window``; ожидание — poll() в цикле с
    ``time.sleep(0.3)`` (окно живёт, пока жив процесс браузера);
    ``KeyboardInterrupt`` (Ctrl+C в терминале) перехватывается мягко.
    В ``finally`` — ``handle.close()`` (браузер остановлен, временный
    профиль удалён). Возвращает 0 (штатное завершение).
    """
    handle = open_overlay_window(
        url,
        width=width,
        height=height,
        x=x,
        y=y,
        browser=browser,
        title=title,
        topmost=topmost,
        click_through=click_through,
    )
    try:
        try:
            while handle.proc.poll() is None:
                time.sleep(0.3)
        except KeyboardInterrupt:
            pass  # Ctrl+C — штатная остановка оконного хоста
    finally:
        handle.close()
    return 0


__all__ = [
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
]