"""Tests for the --doctor diagnostic in downloader.py.

All probes are monkeypatched so the tests stay fast and offline: no real
subprocesses, no dependency on what happens to be installed on the host.
"""

from __future__ import annotations

import platform
import sys
import types

import pytest

import deps
import downloader
from app_paths import APP_NAME, APP_VERSION


class PackageNotFoundError(Exception):
    """Stand-in for importlib.metadata.PackageNotFoundError (avoids an extra import)."""


def _lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


@pytest.fixture
def offline(monkeypatch):
    """No managed tools, no importable webview: the all-missing baseline."""
    monkeypatch.setattr(deps, "ytdlp_command", lambda: None)
    monkeypatch.setattr(deps, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(deps, "find_js_runtime", lambda: None)
    monkeypatch.setattr(deps, "_run_version", lambda cmd, timeout=5.0: None)

    def _no_webview():
        raise ImportError("pywebview is not installed")

    monkeypatch.setattr(downloader, "_import_webview", _no_webview)
    return monkeypatch


def _make_tools(tmp_path):
    """Create three placeholder executables and return their paths."""
    ytdlp = tmp_path / "yt-dlp"
    ffmpeg = tmp_path / "ffmpeg"
    deno = tmp_path / "deno"
    for path in (ytdlp, ffmpeg, deno):
        path.write_text("placeholder\n", encoding="utf-8")
    return ytdlp, ffmpeg, deno


def test_doctor_prints_platform_lines_and_returns_zero(offline, capsys):
    assert downloader._run_doctor() == 0

    lines = _lines(capsys)
    assert lines[0] == f"{APP_NAME} doctor (v{APP_VERSION})"
    assert lines[1] == f"OS: {platform.system()} {platform.release()} ({platform.platform()})"
    assert lines[2] == f"Architecture: {platform.machine()}"
    assert lines[3] == (
        f"Python: {platform.python_version()} "
        f"({platform.python_implementation()}), {sys.executable}"
    )
    assert "Frozen: no" in lines


def test_doctor_reports_frozen_yes(offline, monkeypatch, capsys):
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert downloader._run_doctor() == 0
    assert "Frozen: yes" in _lines(capsys)


def test_doctor_reports_webview_ok(offline, monkeypatch, capsys):
    fake_webview = types.ModuleType("webview")
    fake_webview.__file__ = "/fake/libs/webview/__init__.py"
    monkeypatch.setattr(downloader, "_import_webview", lambda: fake_webview)

    def _missing_metadata(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr("importlib.metadata.version", _missing_metadata)

    assert downloader._run_doctor() == 0
    lines = _lines(capsys)
    assert "Webview: ok (/fake/libs/webview/__init__.py)" in lines


def test_doctor_webview_import_failure_does_not_raise(offline, monkeypatch, capsys):
    def _boom():
        raise ImportError("pywebview is not installed")

    monkeypatch.setattr(downloader, "_import_webview", _boom)

    assert downloader._run_doctor() == 0
    lines = _lines(capsys)
    assert "Webview: not importable: pywebview is not installed" in lines


def test_doctor_gi_line_only_on_linux(offline, monkeypatch, capsys):
    fake_gi = types.ModuleType("gi")
    fake_gi.__version__ = "3.50.0"
    monkeypatch.setitem(sys.modules, "gi", fake_gi)

    monkeypatch.setattr(sys, "platform", "linux")
    assert downloader._run_doctor() == 0
    assert "gi (GTK): ok (3.50.0)" in _lines(capsys)

    monkeypatch.setattr(sys, "platform", "win32")
    assert downloader._run_doctor() == 0
    assert not any("gi (GTK)" in line for line in _lines(capsys))


def test_doctor_gi_missing_on_linux(offline, monkeypatch, capsys):
    # None in sys.modules makes `import gi` raise ImportError.
    monkeypatch.setitem(sys.modules, "gi", None)
    monkeypatch.setattr(sys, "platform", "linux")

    assert downloader._run_doctor() == 0
    assert any(line.startswith("gi (GTK): not importable") for line in _lines(capsys))


def test_doctor_tools_found_with_versions(offline, monkeypatch, tmp_path, capsys):
    ytdlp, ffmpeg, deno = _make_tools(tmp_path)
    calls: list[list[str]] = []

    def fake_run_version(cmd, timeout=5.0):
        calls.append([str(part) for part in cmd])
        exe = str(cmd[0])
        if exe.endswith("yt-dlp"):
            return "2025.05.01"
        if exe.endswith("ffmpeg"):
            return "ffmpeg version 7.0"
        if exe.endswith("deno"):
            return "deno 2.1.0"
        return None

    monkeypatch.setattr(deps, "ytdlp_command", lambda: [str(ytdlp)])
    monkeypatch.setattr(deps, "find_ffmpeg", lambda: ffmpeg)
    monkeypatch.setattr(deps, "find_js_runtime", lambda: f"deno:{deno}")
    monkeypatch.setattr(deps, "_run_version", fake_run_version)

    assert downloader._run_doctor() == 0
    lines = _lines(capsys)
    assert f"yt-dlp: {ytdlp} 2025.05.01" in lines
    assert f"ffmpeg: {ffmpeg} ffmpeg version 7.0" in lines
    assert f"JavaScript runtime: deno:{deno} deno 2.1.0" in lines
    # Each tool is probed with its own version flag.
    assert [str(ytdlp), "--version"] in calls
    assert [str(ffmpeg), "-version"] in calls
    assert [str(deno), "--version"] in calls


def test_doctor_tools_not_found(offline, capsys):
    assert downloader._run_doctor() == 0
    lines = _lines(capsys)
    assert "yt-dlp: not found" in lines
    assert "ffmpeg: not found" in lines
    assert "JavaScript runtime: not found" in lines


def test_doctor_tools_unverified(offline, monkeypatch, tmp_path, capsys):
    ytdlp, ffmpeg, deno = _make_tools(tmp_path)
    monkeypatch.setattr(deps, "ytdlp_command", lambda: [str(ytdlp)])
    monkeypatch.setattr(deps, "find_ffmpeg", lambda: ffmpeg)
    monkeypatch.setattr(deps, "find_js_runtime", lambda: f"deno:{deno}")
    monkeypatch.setattr(deps, "_run_version", lambda cmd, timeout=5.0: None)

    assert downloader._run_doctor() == 0
    lines = _lines(capsys)
    assert f"yt-dlp: unverified ({ytdlp} exists but could not be run)" in lines
    assert f"ffmpeg: unverified ({ffmpeg} exists but could not be run)" in lines
    assert (
        f"JavaScript runtime: unverified (deno:{deno} exists but could not be run)"
        in lines
    )


def test_main_dispatches_doctor_without_launch(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(downloader, "_run_doctor", lambda: calls.append("doctor") or 0)
    monkeypatch.setattr(downloader, "launch", lambda: calls.append("launch") or 0)
    monkeypatch.setattr(sys, "argv", ["downloader.py", "--doctor"])

    with pytest.raises(SystemExit) as excinfo:
        downloader.main()

    assert excinfo.value.code == 0
    assert calls == ["doctor"]
    assert "launch" not in calls


def test_main_keeps_self_test_dispatch(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(downloader, "_run_self_test", lambda: calls.append("self-test") or 0)
    monkeypatch.setattr(downloader, "launch", lambda: calls.append("launch") or 0)
    monkeypatch.setattr(sys, "argv", ["downloader.py", "--self-test"])

    with pytest.raises(SystemExit) as excinfo:
        downloader.main()

    assert excinfo.value.code == 0
    assert calls == ["self-test"]
