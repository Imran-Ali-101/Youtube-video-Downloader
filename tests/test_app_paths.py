from __future__ import annotations

import sys
from pathlib import Path

import app_paths


def test_ensure_desktop_shortcut_noop_on_non_windows(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("subprocess.run should not be called on non-Windows")

    monkeypatch.setattr(app_paths.subprocess, "run", boom)
    # Running on Linux in this environment; should be a silent no-op.
    app_paths.ensure_desktop_shortcut()


def test_ensure_desktop_shortcut_creates_windows_shortcut(monkeypatch, tmp_path: Path) -> None:
    fake_exe = tmp_path / "StreamGet.exe"
    fake_exe.write_bytes(b"")

    calls: list[dict] = []

    def recorder(cmd, **kwargs):
        calls.append({"cmd": cmd, "kwargs": kwargs})
        return object()

    monkeypatch.setattr(app_paths.sys, "platform", "win32")
    monkeypatch.setattr(app_paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_paths.sys, "executable", str(fake_exe))
    monkeypatch.setattr(app_paths.subprocess, "run", recorder)

    app_paths.ensure_desktop_shortcut()

    assert len(calls) == 1
    cmd = calls[0]["cmd"]
    kwargs = calls[0]["kwargs"]
    assert cmd[0] == "powershell"
    assert "-Command" in cmd
    script = cmd[cmd.index("-Command") + 1]
    assert "StreamGet.lnk" in script
    assert "CreateShortcut" in script
    assert kwargs["env"]["STREAMGET_EXE"] == str(fake_exe)
    assert kwargs["timeout"] == 30


def test_ensure_desktop_shortcut_noop_when_not_frozen(monkeypatch, tmp_path: Path) -> None:
    fake_exe = tmp_path / "StreamGet.exe"
    fake_exe.write_bytes(b"")

    called = {"value": False}

    def recorder(*args, **kwargs):
        called["value"] = True
        return object()

    monkeypatch.setattr(app_paths.sys, "platform", "win32")
    # Ensure not frozen (may not exist; raising=False makes setattr safe to add/remove)
    if hasattr(app_paths.sys, "frozen"):
        monkeypatch.setattr(app_paths.sys, "frozen", False)
    monkeypatch.setattr(app_paths.sys, "executable", str(fake_exe))
    monkeypatch.setattr(app_paths.subprocess, "run", recorder)

    app_paths.ensure_desktop_shortcut()

    assert called["value"] is False
