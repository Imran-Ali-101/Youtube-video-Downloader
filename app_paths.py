from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path

APP_NAME = "StreamGet"
# IMPORTANT: bump APP_VERSION on every release. Update checks compare this value
# against the latest GitHub release version (release body/name/tag), so leaving it
# stale makes the app report "up to date" even when a newer build exists.
APP_VERSION = "3.1.3"
HISTORY_LIMIT = 200

DEFAULT_CONFIG = {
    "last_folder": str(Path.home() / "Videos"),
    "theme": "system",
    "onboarded": False,
    "quality": "1080",
    "container": "mp4",
    "cookies_browser": "",
}


def app_data_dir() -> Path:
    """Return the per-user app-data directory, creating it if needed."""
    system = platform.system()
    if system == "Windows":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            base = str(Path.home() / "AppData" / "Local")
    elif system == "Darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        # Linux
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            base = xdg
        else:
            base = str(Path.home() / ".local" / "share")
    result = Path(base) / APP_NAME
    result.mkdir(parents=True, exist_ok=True)
    return result


def bin_dir() -> Path:
    """Return the bin subdirectory inside app_data_dir, creating it if needed."""
    result = app_data_dir() / "bin"
    result.mkdir(parents=True, exist_ok=True)
    return result


def config_path() -> Path:
    return app_data_dir() / "config.json"


def history_path() -> Path:
    return app_data_dir() / "history.json"


def load_config() -> dict:
    """Load config from disk, returning defaults on any error."""
    defaults = dict(DEFAULT_CONFIG)
    try:
        path = config_path()
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                defaults.update(data)
    except Exception:
        pass
    return defaults


def save_config(data: dict) -> None:
    """Write config dict to disk, swallowing errors."""
    try:
        path = config_path()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def update_config(**kw) -> dict:
    """Merge keyword args into config, save, and return the merged dict."""
    config = load_config()
    config.update(kw)
    save_config(config)
    return config


def load_history() -> list[dict]:
    """Load download history from disk, returning [] on any error."""
    try:
        path = history_path()
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def add_history(entry: dict) -> None:
    """Prepend an entry to history, cap at HISTORY_LIMIT, and save."""
    try:
        history = load_history()
        history.insert(0, entry)
        if len(history) > HISTORY_LIMIT:
            history = history[:HISTORY_LIMIT]
        path = history_path()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=2)
    except Exception:
        pass


def clear_history() -> None:
    """Clear the history file."""
    try:
        path = history_path()
        with open(path, "w", encoding="utf-8") as f:
            json.dump([], f)
    except Exception:
        pass


def open_path(path: str | Path) -> None:
    """Open a file or URL using the platform's default handler."""
    system = platform.system()
    path_str = str(path)
    try:
        if system == "Windows":
            os.startfile(path_str)  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.run(["open", path_str], check=True)
        else:
            subprocess.run(["xdg-open", path_str], check=True)
    except Exception as exc:
        raise RuntimeError(str(exc))


def subprocess_no_window() -> dict:
    """Kwargs for subprocess calls so no console window flashes on Windows."""
    if sys.platform.startswith("win"):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0x08000000
        return {"creationflags": flags}
    return {}


def ensure_desktop_shortcut() -> None:
    """Create a Desktop shortcut for the frozen Windows EXE. Silent and idempotent."""
    try:
        if not sys.platform.startswith("win") or not getattr(sys, "frozen", False):
            return
        exe = Path(sys.executable)
        if exe.name.lower() in {"python.exe", "pythonw.exe"} or not exe.exists():
            return
        script = (
            "$d=[Environment]::GetFolderPath('Desktop'); if(-not $d){exit 0}\n"
            "$p=Join-Path $d 'StreamGet.lnk'; if(Test-Path $p){exit 0}\n"
            "$w=New-Object -ComObject WScript.Shell; $s=$w.CreateShortcut($p)\n"
            "$s.TargetPath=$env:STREAMGET_EXE; $s.WorkingDirectory=Split-Path $env:STREAMGET_EXE\n"
            "$s.IconLocation=$env:STREAMGET_EXE; $s.Description='StreamGet video downloader'; $s.Save()"
        )
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                script,
            ],
            env={**os.environ, "STREAMGET_EXE": str(exe)},
            timeout=30,
            **subprocess_no_window(),
        )
    except Exception:
        pass


def thumbs_dir() -> Path:
    result = app_data_dir() / "thumbs"
    result.mkdir(parents=True, exist_ok=True)
    return result


def libs_dir() -> Path:
    result = app_data_dir() / "libs"
    result.mkdir(parents=True, exist_ok=True)
    return result


def child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    # Ensure the yt-dlp child emits UTF-8 so the parent (decoding as UTF-8)
    # can reliably parse non-ASCII paths from STREAMGET_FILE markers on Windows,
    # where the default console/stdio encoding is often a legacy code page.
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env
