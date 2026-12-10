"""Offline tests for web_api pure helpers and Api validation/snapshot."""

import os
import time
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app_paths
import web_api
from web_api import (
    Api,
    _compare_versions,
    _fmt_duration,
    _is_playlist_url,
    _needs_replace,
    _parse_info_output,
    _parse_version_text,
    _release_from_json,
    _shortcut_ps,
    _winget_python_ps,
)


def test_fmt_duration():
    assert _fmt_duration(0) == "0:00"
    assert _fmt_duration(65) == "1:05"
    assert _fmt_duration(3661) == "1:01:01"
    assert _fmt_duration(None) == ""
    assert _fmt_duration("90") == "1:30"
    assert _fmt_duration(-5) == "0:00"
    assert _fmt_duration("bogus") == ""


def test_parse_info_output_sample():
    text = "My Video Title\x1fSome Uploader\x1f3661.0\x1fhttps://i.ytimg.com/vi/x/hqdefault.jpg\x1fNA"
    parsed = _parse_info_output(text)
    assert parsed is not None
    assert parsed["title"] == "My Video Title"
    assert parsed["uploader"] == "Some Uploader"
    assert parsed["duration"] == 3661.0
    assert parsed["duration_label"] == "1:01:01"
    assert parsed["thumbnail"] == "https://i.ytimg.com/vi/x/hqdefault.jpg"
    assert parsed["count"] is None


def test_parse_info_output_skips_noise_lines():
    text = "[info] noisy line\n\nReal Title\x1fChan\x1f65\x1fhttps://example.com/t.jpg\x1f12\n"
    parsed = _parse_info_output(text)
    assert parsed is not None
    assert parsed["title"] == "Real Title"
    assert parsed["count"] == 12
    assert parsed["duration_label"] == "1:05"


def test_parse_info_output_garbage():
    assert _parse_info_output("") is None
    assert _parse_info_output(None) is None
    assert _parse_info_output("just some text\nno separators here") is None
    assert _parse_info_output("only\x1fthree\x1fparts") is None


def test_is_playlist_url():
    assert _is_playlist_url("https://www.youtube.com/playlist?list=PLabc") is True
    assert _is_playlist_url("https://www.youtube.com/watch?v=x&list=PLabc") is True
    assert _is_playlist_url("https://www.youtube.com/watch?v=abc123") is False
    assert _is_playlist_url("") is False


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    return Api()


def test_add_download_validation(api):
    assert "error" in api.add_download({})
    assert "error" in api.add_download({"url": ""})
    assert "error" in api.add_download({"url": "ftp://example.com/video"})
    assert "error" in api.add_download({"url": "example.com/no-scheme"})
    result = api.add_download(
        {
            "url": "https://www.youtube.com/watch?v=abc123",
            "quality": "1080",
            "container": "mp4",
            "mode": "video",
        }
    )
    assert result.get("ok") is True
    assert isinstance(result.get("id"), int)


def test_get_state_shape(api):
    state = api.get_state()
    for key in ("app_version", "config", "deps", "deps_checking", "items", "history", "install", "webview2", "counts"):
        assert key in state
    assert state["items"] == []
    assert state["history"] == []
    for key in ("quality", "container", "last_folder", "theme", "open_after", "embed_thumbnail", "embed_subtitles"):
        assert key in state["config"]
    for key in ("running", "percent", "message", "error", "done"):
        assert key in state["install"]


# ---------------------------------------------------------------------------
# Update check helpers (Contract A)
# ---------------------------------------------------------------------------

def test_parse_version_text():
    assert _parse_version_text("## StreamGet v2.2") == (2, 2)
    assert _parse_version_text("Version 2.3.1") == (2, 3, 1)
    assert _parse_version_text("no version here") is None
    # Single-component "v1" is intentionally not treated as a version (needs major.minor).
    assert _parse_version_text("v1") is None


def test_compare_versions():
    assert _compare_versions("2.2.0", "2.2") == 0
    assert _compare_versions("2.2.0", "2.3.0") == -1
    assert _compare_versions("2.3.1", "2.2.9") == 1
    # Unparsable input yields 0 (no false positive update).
    assert _compare_versions("garbage", "2.3.0") == 0
    assert _compare_versions("2.2.0", "nope") == 0


def test_release_from_json_picks_first_real_release():
    payload = [
        {"draft": True, "prerelease": False, "name": "draft", "tag_name": "v9.0.0", "body": "## StreamGet v9.0.0", "html_url": "https://example.com/draft", "assets": []},
        {"draft": False, "prerelease": True, "name": "pre", "tag_name": "v9.0.0-rc1", "body": "## StreamGet v9.0.0-rc1", "html_url": "https://example.com/pre", "assets": []},
        {"draft": False, "prerelease": False, "name": "Latest", "tag_name": "latest", "body": "## StreamGet v2.3.0\nnotes", "html_url": "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/latest", "assets": [{"name": "StreamGet.exe"}, {"name": "StreamGet_Linux.deb"}]},
    ]
    rel = _release_from_json(__import__("json").dumps(payload))
    assert rel is not None
    assert rel["version"] == "2.3.0"
    assert rel["url"] == "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/latest"
    assert rel["assets"] == ["StreamGet.exe", "StreamGet_Linux.deb"]
    assert "notes" in rel["notes"]


def test_release_from_json_empty():
    assert _release_from_json("[]") is None
    assert _release_from_json("") is None
    assert _release_from_json("not json") is None


class _FakeResp:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_check_updates_offline(api, monkeypatch):
    def boom(*args, **kwargs):
        raise web_api.urllib.error.URLError(OSError("boom"))

    monkeypatch.setattr(web_api.urllib.request, "urlopen", boom)
    result = api.check_updates()
    assert result["available"] is False
    assert result["checking"] is False
    assert result["current"] == app_paths.APP_VERSION
    assert result["error"] == "No internet connection."
    # stored on instance
    assert api._last_update["available"] is False


def test_check_updates_http_error_keeps_str(api, monkeypatch):
    def boom(*args, **kwargs):
        raise web_api.urllib.error.HTTPError(
            "https://api.github.com/", 403, "rate limit", hdrs=None, fp=None
        )

    monkeypatch.setattr(web_api.urllib.request, "urlopen", boom)
    result = api.check_updates()
    assert result["available"] is False
    assert result["error"] is not None
    assert "403" in result["error"]
    assert result["error"] != "No internet connection."


def _release_json_for(version: str) -> bytes:
    payload = [
        {
            "draft": False,
            "prerelease": False,
            "name": f"StreamGet v{version}",
            "tag_name": "latest",
            "body": f"## StreamGet v{version}\nRelease notes",
            "html_url": "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/latest",
            "assets": [{"name": "StreamGet.exe"}],
        }
    ]
    return __import__("json").dumps(payload).encode("utf-8")


def test_check_updates_available_when_newer(api, monkeypatch):
    monkeypatch.setattr(
        web_api.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResp(_release_json_for("99.0")),
    )
    result = api.check_updates()
    assert result["available"] is True
    assert result["latest"] == "99.0"
    assert result["current"] == app_paths.APP_VERSION
    assert result["error"] is None
    assert result["assets"] == ["StreamGet.exe"]


def test_check_updates_not_available_when_equal(api, monkeypatch):
    monkeypatch.setattr(
        web_api.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResp(_release_json_for(app_paths.APP_VERSION)),
    )
    result = api.check_updates()
    assert result["available"] is False
    assert result["latest"] == app_paths.APP_VERSION
    assert result["error"] is None


def test_get_state_includes_update_and_install_info(api, monkeypatch, tmp_path):
    # Deterministic install_info: point LOCALAPPDATA at a temp location with no installed exe.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    state = api.get_state()
    assert "update" in state
    assert state["update"]["available"] is False
    assert state["update"]["current"] == app_paths.APP_VERSION
    assert "install_info" in state
    assert isinstance(state["install_info"], dict)
    assert "platform" in state["install_info"]
    assert "can_install" in state["install_info"]
    assert "installed" in state["install_info"]


def test_install_info_on_linux_sandbox(api, monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    # Ensure no installed exe exists at the temp location.
    info = api.install_info()
    assert info["platform"] == sys.platform
    assert info["can_install"] is False
    assert info["installed"] is False
    assert info["location"].endswith("Programs/StreamGet") or info["location"].endswith("Programs\\StreamGet")


def test_install_to_apps_non_win_returns_error(api):
    # This sandbox is linux; install_to_apps must refuse.
    if sys.platform.startswith("win"):
        pytest.skip("non-Windows-only assertion")
    result = api.install_to_apps()
    assert result.get("ok") is False
    assert "Windows" in (result.get("error") or "")


def test_open_url_whitelist(api, monkeypatch):
    opened = []

    def fake_open(url):
        opened.append(url)
        return True

    monkeypatch.setattr(web_api.webbrowser, "open", fake_open)

    ok = api.open_url("https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/latest")
    assert ok == {"ok": True}
    assert opened == ["https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/latest"]

    bad = api.open_url("https://example.com/evil")
    assert "error" in bad
    assert bad["error"] == "URL not allowed."
    assert len(opened) == 1


# ---------------------------------------------------------------------------
# Auto-install helpers (v2.5)
# ---------------------------------------------------------------------------

def test_shortcut_ps_targets_installed_exe(tmp_path):
    lnk = tmp_path / "StreamGet.lnk"
    target = tmp_path / "Programs" / "StreamGet" / "StreamGet.exe"
    src = tmp_path / "Downloads" / "StreamGet (1).exe"  # simulated downloaded file
    ps = _shortcut_ps(lnk, target)
    assert str(target) in ps
    assert f'$s.TargetPath = "{target}"' in ps
    assert f'$s.WorkingDirectory = "{target.parent}"' in ps
    assert f'$s.IconLocation = "{target}"' in ps
    # The downloaded source path must never appear in the shortcut script.
    assert str(src) not in ps


def test_needs_replace(tmp_path):
    src = tmp_path / "src.exe"
    dest = tmp_path / "dest.exe"
    src.write_bytes(b"new")
    # dest missing -> True
    assert _needs_replace(src, dest) is True

    dest.write_bytes(b"old")
    # Make src newer by >2s -> True
    os.utime(dest, (1000, 1000))
    os.utime(src, (2000, 2000))
    assert _needs_replace(src, dest) is True

    # Equal mtimes -> False
    os.utime(src, (1000, 1000))
    os.utime(dest, (1000, 1000))
    assert _needs_replace(src, dest) is False

    # src older than dest -> False
    os.utime(src, (1000, 1000))
    os.utime(dest, (2000, 2000))
    assert _needs_replace(src, dest) is False


def test_auto_install_non_windows_skips(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    result = api.auto_install_if_needed()
    assert result["installed"] is False
    assert result["skipped"] is True


def _make_fake_winreg():
    import types

    store = {}

    class FakeKey:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def CreateKey(root, subkey):
        store.setdefault(("create", root, subkey), {})
        return FakeKey(("create", root, subkey))

    def OpenKey(root, subkey):
        key = ("create", root, subkey)
        if key not in store:
            raise FileNotFoundError(subkey)
        return FakeKey(key)

    def SetValueEx(key, name, reserved, typ, value):
        store.setdefault(key.name, {})[name] = (typ, value)

    def DeleteKey(root, subkey):
        key = ("create", root, subkey)
        if key in store:
            del store[key]
        else:
            raise FileNotFoundError(subkey)

    mod = types.SimpleNamespace(
        HKEY_CURRENT_USER=0x80000001,
        REG_SZ=1,
        REG_DWORD=4,
        CreateKey=CreateKey,
        OpenKey=OpenKey,
        SetValueEx=SetValueEx,
        DeleteKey=DeleteKey,
        _store=store,
    )
    return mod


def test_auto_install_flow_windows_fake(api, monkeypatch, tmp_path):
    # Simulate a Windows frozen build running from a downloaded exe.
    local = tmp_path / "LocalAppData"
    roaming = tmp_path / "AppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))

    src = tmp_path / "Downloads" / "StreamGet.exe"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"fake-exe-binary")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(src))

    # Record powershell commands.
    ps_calls = []

    def fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and "powershell" in str(cmd[0]).lower():
            ps_calls.append(cmd)
        class R:
            returncode = 0
            stdout = ""
            stderr = ""
        return R()

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)

    fake_winreg = _make_fake_winreg()
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    result = api.auto_install_if_needed()
    assert result.get("installed") is True
    assert result.get("updated") is True

    dest = local / "Programs" / "StreamGet" / "StreamGet.exe"
    assert dest.exists()
    assert dest.read_bytes() == b"fake-exe-binary"

    # Shortcut command must target the installed dest, not the downloaded src.
    assert len(ps_calls) >= 1
    ps_script = ps_calls[-1][-1]  # -Command argument
    assert str(dest) in ps_script
    assert f'TargetPath = "{dest}"' in ps_script
    assert str(src) not in ps_script

    # Registry was written with DisplayVersion and UninstallString pointing at dest.
    # Find the SetValueEx store for the uninstall key.
    reg_values = {}
    for k, v in fake_winreg._store.items():
        if isinstance(v, dict):
            reg_values.update(v)
    assert reg_values["DisplayVersion"][1] == app_paths.APP_VERSION
    assert str(dest) in reg_values["UninstallString"][1]
    assert str(dest) in reg_values["DisplayIcon"][1]

    # Second call with older src (simulate running same downloaded exe again): no recopy.
    os.utime(src, (1000, 1000))
    os.utime(dest, (2000, 2000))
    first_mtime = dest.stat().st_mtime
    ps_calls.clear()
    result2 = api.auto_install_if_needed()
    assert result2.get("installed") is True
    assert result2.get("updated") is False
    assert dest.stat().st_mtime == first_mtime
    # No new copy happened (dest unchanged); shortcut may be refreshed only on heal,
    # but the key assertion is the dest was not recopied.
    assert dest.read_bytes() == b"fake-exe-binary"


def test_uninstall_cleanup_argv(monkeypatch, tmp_path):
    # Simulate Windows uninstall cleanup scheduling.
    exe = tmp_path / "Programs" / "StreamGet" / "StreamGet.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"fake")
    lnk = tmp_path / "Menu" / "StreamGet.lnk"

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(web_api, "_installed_exe", lambda: exe)
    monkeypatch.setattr(web_api, "_start_menu_lnk", lambda: lnk)

    recorded = {}

    def fake_popen(cmd, *args, **kwargs):
        recorded["cmd"] = cmd
        recorded["kwargs"] = kwargs
        class P:
            pass
        return P()

    monkeypatch.setattr(web_api.subprocess, "Popen", fake_popen)

    api = web_api.Api()
    result = api.uninstall_from_apps()

    assert result["ok"] is True
    assert result["removed"] is True
    assert result["cleanup"] == "scheduled"
    cmd = recorded["cmd"]
    assert cmd[0] == "cmd"
    assert cmd[1] == "/c"
    cleanup = cmd[2]
    assert "for /l" in cleanup
    assert str(exe) in cleanup
    assert str(exe.parent) in cleanup


# ---------------------------------------------------------------------------
# PowerShell / install console (v2.7)
# ---------------------------------------------------------------------------

def test_winget_python_ps():
    cmd = _winget_python_ps()
    assert "winget install --id Python.Python.3.12" in cmd
    assert "--accept-source-agreements" in cmd
    assert "--accept-package-agreements" in cmd


def test_install_python_linux_error(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    result = api.install_python()
    assert "error" in result
    assert "apt install python3" in result["error"]


def test_open_powershell_linux_error(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    result = api.open_powershell()
    assert "error" in result


def test_install_console_basic(api):
    assert api.get_install_console(0) == {"lines": [], "total": 0}
    api._console_append("one")
    api._console_append("two")
    api._console_append("three")
    got = api.get_install_console(2)
    assert got["lines"] == ["three"]
    assert got["total"] == 3
    cleared = api.clear_install_console()
    assert cleared == {"ok": True}
    assert api.get_install_console(0) == {"lines": [], "total": 0}


def test_install_console_cap(api):
    for i in range(810):
        api._console_append(f"line {i}")
    got = api.get_install_console(0)
    assert got["total"] == 800
    assert got["lines"][0] == "line 10"
    assert got["lines"][-1] == "line 809"


def test_repair_tools_runs_missing_and_unverified(api, monkeypatch):
    from deps import DependencyReport, DepStatus

    report = DependencyReport(
        python=DepStatus("python", True, "ok"),
        tkinter=DepStatus("tkinter", True, "ok"),
        ffmpeg=DepStatus("ffmpeg", True, "C:/ffmpeg.exe", version=""),
        ytdlp=DepStatus("yt-dlp", False, "Not found"),
        webview=DepStatus("webview", True, "ok"),
    )
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: report)

    calls = []

    def fake_install_ytdlp(cb, cancel):
        calls.append("ytdlp")
        cb(10, "downloading yt-dlp")

    def fake_install_ffmpeg(cb, cancel):
        calls.append("ffmpeg")
        cb(20, "downloading ffmpeg")

    monkeypatch.setattr(web_api.deps, "install_ytdlp", fake_install_ytdlp)
    monkeypatch.setattr(web_api.deps, "install_ffmpeg", fake_install_ffmpeg)

    res = api.repair_tools()
    assert res == {"started": True}

    # join/poll for completion
    deadline = time.time() + 5
    while time.time() < deadline:
        with api._console_lock:
            done = api._console_state.get("done")
        if done:
            break
        time.sleep(0.05)

    with api._console_lock:
        state = dict(api._console_state)
    assert state["done"] is True
    assert state["running"] is False
    assert calls == ["ytdlp", "ffmpeg"]  # ytdlp first, then ffmpeg
    console = api.get_install_console(0)["lines"]
    assert "Repair finished." in console


def test_install_python_fake_popen_success(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    class FakeProc:
        def __init__(self):
            self.stdout = ["hello\n", "world\n"]
            self.returncode = 0

        def wait(self):
            return 0

    monkeypatch.setattr(web_api.subprocess, "Popen", lambda *a, **k: FakeProc())

    res = api.install_python()
    assert res == {"started": True}

    deadline = time.time() + 5
    while time.time() < deadline:
        with api._console_lock:
            if api._console_state.get("done"):
                break
        time.sleep(0.05)

    console = api.get_install_console(0)["lines"]
    assert "hello" in console
    assert "world" in console
    with api._console_lock:
        state = dict(api._console_state)
    assert state["done"] is True
    assert state["error"] is None


def test_install_python_fake_popen_failure(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")

    class FakeProc:
        def __init__(self):
            self.stdout = ["oops\n"]
            self.returncode = 1

        def wait(self):
            return 1

    monkeypatch.setattr(web_api.subprocess, "Popen", lambda *a, **k: FakeProc())

    res = api.install_python()
    assert res == {"started": True}

    deadline = time.time() + 5
    while time.time() < deadline:
        with api._console_lock:
            if api._console_state.get("done"):
                break
        time.sleep(0.05)

    with api._console_lock:
        state = dict(api._console_state)
    assert state["done"] is True
    assert state["error"] is not None
    assert "code 1" in state["error"]
    console = api.get_install_console(0)["lines"]
    assert any("code 1" in line for line in console)


# ---------------------------------------------------------------------------
# Onboarding / v3.0 start_install extensions
# ---------------------------------------------------------------------------

def test_onboarding_config_default_and_finish(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    api = Api()
    state = api.get_state()
    assert state["config"]["onboarded"] is False
    res = api.finish_onboarding()
    assert res == {"ok": True, "onboarded": True}
    assert api.get_state()["config"]["onboarded"] is True
    # persists: new Api reads it
    api2 = Api()
    assert api2.get_state()["config"]["onboarded"] is True


def test_start_install_installs_webview_stack_when_missing(api, monkeypatch):
    calls = []
    monkeypatch.setattr(web_api.deps, "webview_available", lambda: False)

    def fake_install_webview_stack(cb, cancel):
        calls.append("webview_stack")
        cb(None, "done webview")
        # stop the rest of the install from doing real work
        raise RuntimeError("stop-after-webview")

    monkeypatch.setattr(web_api.deps, "install_webview_stack", fake_install_webview_stack)
    # prevent python winget path from triggering
    monkeypatch.setattr(sys, "platform", "linux")

    api.start_install()
    deadline = time.time() + 5
    while time.time() < deadline:
        if not api.install_state.get("running"):
            break
        time.sleep(0.05)

    assert calls == ["webview_stack"]


def _ready_dep_report():
    from deps import DependencyReport, DepStatus
    return DependencyReport(
        python=DepStatus("python", True, "ok", version="3.12"),
        tkinter=DepStatus("tkinter", True, "ok"),
        ffmpeg=DepStatus("ffmpeg", True, "/usr/bin/ffmpeg", version="6.0"),
        ytdlp=DepStatus("yt-dlp", True, "/usr/bin/yt-dlp", version="2026.01.01"),
        webview=DepStatus("webview", True, "ok"),
    )


def test_start_install_winget_python_when_missing(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(web_api.deps, "webview_available", lambda: True)
    monkeypatch.setattr(web_api.shutil, "which", lambda name: None)
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _ready_dep_report())
    monkeypatch.setattr(web_api.deps, "check_webview2", lambda: True)

    class FakeProc:
        def __init__(self):
            self.stdout = ["line1\n"]
        def wait(self):
            return 0

    popen_calls = []
    def fake_popen(cmd, *a, **k):
        popen_calls.append(cmd)
        return FakeProc()

    monkeypatch.setattr(web_api.subprocess, "Popen", fake_popen)

    api.start_install()
    deadline = time.time() + 5
    while time.time() < deadline:
        if not api.install_state.get("running"):
            break
        time.sleep(0.05)

    console = api.get_install_console(0)["lines"]
    assert "line1" in console
    # winget command was invoked
    assert any("winget install --id Python.Python.3.12" in " ".join(c) for c in popen_calls)
    # install proceeded to completion
    assert api.install_state.get("done") is True
    assert api.install_state.get("error") is None


def test_start_install_winget_python_failure(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(web_api.deps, "webview_available", lambda: True)
    monkeypatch.setattr(web_api.shutil, "which", lambda name: None)

    class FakeProc:
        def __init__(self):
            self.stdout = ["fail\n"]
        def wait(self):
            return 1

    monkeypatch.setattr(web_api.subprocess, "Popen", lambda *a, **k: FakeProc())

    api.start_install()
    deadline = time.time() + 5
    while time.time() < deadline:
        if not api.install_state.get("running"):
            break
        time.sleep(0.05)

    assert api.install_state.get("running") is False
    assert api.install_state.get("done") is False
    assert "winget exit" in str(api.install_state.get("error"))


def test_start_install_skips_winget_when_python_on_path(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(web_api.deps, "webview_available", lambda: True)
    monkeypatch.setattr(web_api.shutil, "which", lambda name: "/usr/bin/python3" if name == "python3" else None)
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _ready_dep_report())
    monkeypatch.setattr(web_api.deps, "check_webview2", lambda: True)

    popen_calls = []
    def fake_popen(cmd, *a, **k):
        popen_calls.append(cmd)
        class P:
            stdout = []
            def wait(self):
                return 0
        return P()

    monkeypatch.setattr(web_api.subprocess, "Popen", fake_popen)

    api.start_install()
    deadline = time.time() + 5
    while time.time() < deadline:
        if not api.install_state.get("running"):
            break
        time.sleep(0.05)

    # No winget Popen should have been called
    assert not any("winget" in " ".join(str(x) for x in c) for c in popen_calls)
