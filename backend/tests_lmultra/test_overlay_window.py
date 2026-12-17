"""Тесты оконного хоста оверлея (Phase 8): быстрые, БЕЗ реальных окон.

Покрыто: parse_window_size, default_position, build_browser_args,
find_browser (манипуляция env + существует ли файл), process_tree_pids
(psutil есть/нет/сбой), graceful-поведение Win32-функций на не-Windows,
полный цикл open_overlay_window/run_overlay_window с моками Popen/
поиска окна/стилизации (реальный браузер НЕ запускается).
"""

import subprocess
import sys
from pathlib import Path

import pytest

from lmultra import overlay_window as ow
from lmultra.overlay_window import (
    OverlayWindowHandle,
    build_browser_args,
    default_position,
    find_browser,
    open_overlay_window,
    parse_window_size,
    process_tree_pids,
    run_overlay_window,
)


# ── parse_window_size ──────────────────────────────────────────────────────


class TestParseWindowSize:
    def test_basic_wxh(self):
        assert parse_window_size("480x220") == (480, 220)

    def test_uppercase_x(self):
        assert parse_window_size("800X600") == (800, 600)

    def test_spaces_around_separator(self):
        assert parse_window_size(" 640 x 360 ") == (640, 360)

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "480",
            "x220",
            "480x",
            "abc",
            "0x220",
            "480x0",
            "-1x220",
            "480.5x220",
            "WxH",
            "480*220",
            None,
            480,
            (480, 220),
        ],
    )
    def test_garbage_raises_value_error(self, bad):
        with pytest.raises(ValueError):
            parse_window_size(bad)


# ── default_position ───────────────────────────────────────────────────────


class TestDefaultPosition:
    def test_bottom_left_with_default_margin(self):
        assert default_position(480, 220, screen_w=1920, screen_h=1080) == (
            16,
            1080 - 220 - 16,
        )

    def test_custom_margin(self):
        assert default_position(480, 220, margin=32, screen_w=1920, screen_h=1080) == (
            32,
            1080 - 220 - 32,
        )

    def test_zero_margin(self):
        assert default_position(100, 100, margin=0, screen_w=800, screen_h=600) == (
            0,
            500,
        )

    def test_window_taller_than_screen_clamped(self):
        # Окно выше экрана: y клампится не выше margin (не отрицательный).
        assert default_position(480, 2000, margin=16, screen_w=1920, screen_h=1080) == (
            16,
            16,
        )

    def test_screen_size_from_metrics_when_none(self):
        # Без screen_w/h — GetSystemMetrics (вне Windows/при сбое метрик
        # дефолт 1920x1080): x всегда margin, y в разумных пределах.
        x, y = default_position(480, 220)
        assert x == 16
        assert y >= 16


# ── build_browser_args ─────────────────────────────────────────────────────


class TestBuildBrowserArgs:
    def test_exact_contract_order(self):
        args = build_browser_args(
            "http://127.0.0.1:8081/?window=1",
            480,
            220,
            16,
            844,
            r"C:\tmp\profile",
        )
        assert args == [
            "--app=http://127.0.0.1:8081/?window=1",
            "--window-size=480,220",
            "--window-position=16,844",
            "--user-data-dir=C:\\tmp\\profile",
            "--no-first-run",
            "--no-default-browser-check",
        ]

    def test_deterministic(self):
        a = build_browser_args("http://x/y", 100, 50, 10, 20, "prof")
        b = build_browser_args("http://x/y", 100, 50, 10, 20, "prof")
        assert a == b


# ── find_browser (env + существует ли файл) ────────────────────────────────


class TestFindBrowser:
    def test_env_var_first(self, monkeypatch, tmp_path):
        fake = tmp_path / "mybrowser.exe"
        fake.write_text("")
        monkeypatch.setenv("LMULTRA_BROWSER", str(fake))
        for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            monkeypatch.setenv(var, str(tmp_path / "empty_root"))
        assert find_browser() == str(fake)

    def test_env_var_missing_file_falls_through(self, monkeypatch, tmp_path):
        # Несуществующий путь в env НЕ роняет поиск, а проваливается
        # к системным кандидатам.
        monkeypatch.setenv("LMULTRA_BROWSER", str(tmp_path / "nope.exe"))
        pf86 = tmp_path / "pf86"
        edge_app = pf86 / "Microsoft" / "Edge" / "Application"
        edge_app.mkdir(parents=True)
        msedge = edge_app / "msedge.exe"
        msedge.write_text("")
        monkeypatch.setenv("PROGRAMFILES(X86)", str(pf86))
        monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "empty1"))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty2"))
        assert find_browser() == str(msedge)

    def test_edge_before_chrome(self, monkeypatch, tmp_path):
        # Оба браузера на диске — Edge приоритетнее (порядок контракта).
        monkeypatch.delenv("LMULTRA_BROWSER", raising=False)
        pf = tmp_path / "pf"
        (pf / "Microsoft" / "Edge" / "Application").mkdir(parents=True)
        (pf / "Microsoft" / "Edge" / "Application" / "msedge.exe").write_text("")
        (pf / "Google" / "Chrome" / "Application").mkdir(parents=True)
        (pf / "Google" / "Chrome" / "Application" / "chrome.exe").write_text("")
        monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "empty1"))
        monkeypatch.setenv("PROGRAMFILES", str(pf))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty2"))
        assert find_browser() == str(
            pf / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        )

    def test_chrome_fallback_when_no_edge(self, monkeypatch, tmp_path):
        monkeypatch.delenv("LMULTRA_BROWSER", raising=False)
        pf = tmp_path / "pf"
        chrome_app = pf / "Google" / "Chrome" / "Application"
        chrome_app.mkdir(parents=True)
        chrome = chrome_app / "chrome.exe"
        chrome.write_text("")
        monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "empty1"))
        monkeypatch.setenv("PROGRAMFILES", str(pf))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty2"))
        assert find_browser() == str(chrome)

    def test_which_fallback(self, monkeypatch, tmp_path):
        # Ни env, ни системных кандидатов — провал в shutil.which.
        monkeypatch.delenv("LMULTRA_BROWSER", raising=False)
        for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            monkeypatch.setenv(var, str(tmp_path / "empty_root"))
        monkeypatch.setattr(
            ow.shutil,
            "which",
            lambda name: "/usr/bin/msedge" if name == "msedge" else None,
        )
        assert find_browser() == "/usr/bin/msedge"

    def test_none_when_nothing_found(self, monkeypatch, tmp_path):
        monkeypatch.delenv("LMULTRA_BROWSER", raising=False)
        for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            monkeypatch.setenv(var, str(tmp_path / "empty_root"))
        monkeypatch.setattr(ow.shutil, "which", lambda name: None)
        assert find_browser() is None


# ── process_tree_pids (psutil опционально, graceful) ───────────────────────


class TestProcessTreePids:
    def test_fallback_without_psutil(self, monkeypatch):
        # sys.modules['psutil'] = None -> ImportError при import psutil.
        monkeypatch.setitem(sys.modules, "psutil", None)
        assert process_tree_pids(12345) == {12345}

    def test_psutil_children_recursive(self, monkeypatch):
        import types

        fake = types.ModuleType("psutil")

        class _Child:
            def __init__(self, pid):
                self.pid = pid

        class _Root:
            pid = 7

            def children(self, recursive=True):
                assert recursive is True
                return [_Child(8), _Child(9)]

        fake.Process = lambda pid: _Root()
        monkeypatch.setitem(sys.modules, "psutil", fake)
        assert process_tree_pids(7) == {7, 8, 9}

    def test_psutil_error_falls_back_to_root(self, monkeypatch):
        import types

        fake = types.ModuleType("psutil")

        def _boom(pid):
            raise OSError("нет процесса")

        fake.Process = _boom
        monkeypatch.setitem(sys.modules, "psutil", fake)
        assert process_tree_pids(42) == {42}


# ── graceful на не-Windows ─────────────────────────────────────────────────


class TestNonWindowsGraceful:
    def test_win32_functions_raise_clear_error(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        with pytest.raises(RuntimeError, match="Windows"):
            ow.find_overlay_window(123, timeout=0.0)
        with pytest.raises(RuntimeError, match="Windows"):
            ow.style_overlay_window(1, 0, 0, 480, 220)

    def test_pure_functions_work_anywhere(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        assert parse_window_size("480x220") == (480, 220)
        assert default_position(480, 220, screen_w=1920, screen_h=1080) == (16, 844)
        assert build_browser_args("u", 1, 2, 3, 4, "p")[0] == "--app=u"


# ── open/run_overlay_window (моки, без реального браузера) ─────────────────


class _FakeProc:
    """Мок Popen: pid + terminate/poll/wait/kill."""

    def __init__(self):
        self.pid = 4242
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def poll(self):
        return None if not self.terminated else 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


class TestOpenOverlayWindow:
    def test_full_flow_mocked(self, monkeypatch, tmp_path):
        # Popen/поиск окна/стилизация замоканы — реальный браузер НЕ
        # запускается; tempfile.mkdtemp настоящий (профиль реально
        # создаётся и реально удаляется close()).
        spawned = {}
        styled = {}
        profiles = []
        real_mkdtemp = ow.tempfile.mkdtemp

        def fake_popen(args, **kwargs):
            spawned["args"] = args
            spawned["kwargs"] = kwargs
            return _FakeProc()

        def fake_style(hwnd, x, y, width, height, topmost=True, click_through=True):
            styled.update(
                hwnd=hwnd,
                x=x,
                y=y,
                width=width,
                height=height,
                topmost=topmost,
                click_through=click_through,
            )

        def spy_mkdtemp(*a, **kw):
            p = real_mkdtemp(*a, **kw)
            profiles.append(p)
            return p

        monkeypatch.setattr(ow.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(
            ow, "find_overlay_window", lambda pid, title=None, timeout=10.0: 999
        )
        monkeypatch.setattr(ow, "style_overlay_window", fake_style)
        monkeypatch.setattr(ow.tempfile, "mkdtemp", spy_mkdtemp)

        handle = open_overlay_window(
            "http://127.0.0.1:8097/?window=1",
            width=480,
            height=220,
            x=10,
            y=700,
            browser="fake_browser.exe",
            title="LMUltra",
        )
        try:
            assert isinstance(handle, OverlayWindowHandle)
            assert handle.hwnd == 999
            assert handle.profile_dir in profiles
            args = spawned["args"]
            assert args[0] == "fake_browser.exe"
            assert "--app=http://127.0.0.1:8097/?window=1" in args
            assert "--window-size=480,220" in args
            assert "--window-position=10,700" in args
            assert any(a.startswith("--user-data-dir=") for a in args)
            assert "--no-first-run" in args
            assert "--no-default-browser-check" in args
            assert spawned["kwargs"].get("stdout") is subprocess.DEVNULL
            assert spawned["kwargs"].get("stderr") is subprocess.DEVNULL
            assert styled == {
                "hwnd": 999,
                "x": 10,
                "y": 700,
                "width": 480,
                "height": 220,
                "topmost": True,
                "click_through": True,
            }
        finally:
            handle.close()
        # close() остановил процесс и удалил временный профиль.
        assert not Path(handle.profile_dir).exists()

    def test_window_not_found_cleans_up(self, monkeypatch):
        # Окно не появилось -> RuntimeError + terminate + cleanup профиля.
        proc_holder = {}
        profiles = []
        real_mkdtemp = ow.tempfile.mkdtemp

        def fake_popen(args, **kwargs):
            p = _FakeProc()
            proc_holder["p"] = p
            return p

        def spy_mkdtemp(*a, **kw):
            p = real_mkdtemp(*a, **kw)
            profiles.append(p)
            return p

        monkeypatch.setattr(ow.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(
            ow, "find_overlay_window", lambda pid, title=None, timeout=10.0: None
        )
        monkeypatch.setattr(
            ow,
            "style_overlay_window",
            lambda *a, **kw: pytest.fail("стилизация не должна вызываться"),
        )
        monkeypatch.setattr(ow.tempfile, "mkdtemp", spy_mkdtemp)

        with pytest.raises(RuntimeError, match="не появилось"):
            open_overlay_window(
                "http://127.0.0.1:8097/?window=1",
                browser="fake.exe",
                timeout=0.1,
            )
        assert proc_holder["p"].terminated
        assert all(not Path(p).exists() for p in profiles)

    def test_no_browser_raises_with_hint(self, monkeypatch):
        monkeypatch.setattr(ow, "find_browser", lambda: None)
        with pytest.raises(RuntimeError, match="браузер не найден"):
            open_overlay_window("http://127.0.0.1:8097/?window=1")


class TestRunOverlayWindow:
    def test_returns_zero_when_proc_exits(self, monkeypatch, tmp_path):
        profile = tmp_path / "prof"
        profile.mkdir()

        class _DeadProc:
            pid = 1

            def poll(self):
                return 0  # процесс уже мёртв — цикл ожидания не крутится

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        monkeypatch.setattr(
            ow,
            "open_overlay_window",
            lambda url, **kw: OverlayWindowHandle(
                proc=_DeadProc(), hwnd=1, profile_dir=str(profile)
            ),
        )
        assert run_overlay_window("http://127.0.0.1:8097/?window=1") == 0
        assert not profile.exists()  # close() удалил профиль

    def test_ctrl_c_graceful(self, monkeypatch, tmp_path):
        # Ctrl+C (KeyboardInterrupt) во время ожидания — штатная
        # остановка: close() в finally, возврат 0.
        profile = tmp_path / "prof2"
        profile.mkdir()

        class _AliveProc:
            pid = 1

            def __init__(self):
                self._polls = 0

            def poll(self):
                # Первый poll — в цикле ожидания: «поймали» Ctrl+C;
                # дальше процесс считается остановленным (close добьёт).
                self._polls += 1
                if self._polls == 1:
                    raise KeyboardInterrupt
                return 0

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        monkeypatch.setattr(
            ow,
            "open_overlay_window",
            lambda url, **kw: OverlayWindowHandle(
                proc=_AliveProc(), hwnd=1, profile_dir=str(profile)
            ),
        )
        assert run_overlay_window("http://127.0.0.1:8097/?window=1") == 0
        assert not profile.exists()