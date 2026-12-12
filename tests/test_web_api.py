"""Offline tests for web_api pure helpers and Api validation/snapshot."""

import json
import os
import subprocess
import time
import sys
from datetime import datetime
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
    _release_from_atom,
    _release_from_json,
    _shortcut_ps,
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
    # Windows Path.expanduser()/Path.home() use USERPROFILE (falling back to
    # HOMEDRIVE+HOMEPATH), not HOME. Point all of them at tmp_path so no real
    # user folder can leak into tests such as expanduser save-dir handling.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOMEDRIVE", "")
    monkeypatch.setenv("HOMEPATH", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    return Api()


@pytest.fixture()
def gate_probes(api, monkeypatch):
    # Model the OS-specific WebView2 probe: on Windows the requirements gate
    # requires check_webview2()/_webview2 to be True, while on non-Windows
    # the probe value is None. Several code paths refresh _webview2 from
    # check_webview2(), so both must agree with the host platform.
    value = True if sys.platform.startswith("win") else None
    monkeypatch.setattr(web_api.deps, "check_webview2", lambda: value)
    api._webview2 = value
    return value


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


# ---------------------------------------------------------------------------
# Onboarding / v3.0 start_install extensions
# ---------------------------------------------------------------------------

def test_onboarding_config_default_and_finish(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    api = Api()
    state = api.get_state()
    assert state["config"]["onboarded"] is False
    # Finishing requires verified-ready requirements.
    api._webview2 = True
    api._dep_report = _ready_dep_report()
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
    monkeypatch.setattr(sys, "platform", "linux")
    # Avoid a follow-up dep check reopening the gate and retrying installs.
    monkeypatch.setattr(api, "start_dep_check", lambda: None)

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
        js_runtime=DepStatus("js-runtime", True, "/usr/bin/deno", version="2.0"),
    )


# ---------------------------------------------------------------------------
# Update check: atom fallback, cache, 304 (rate-limit survival)
# ---------------------------------------------------------------------------

_SAMPLE_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Release notes from Imran-Ali-101/Youtube-video-Downloader</title>
  <entry>
    <title>StreamGet v3.0.0</title>
    <link rel="alternate" type="text/html" href="https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/v3.0.0"/>
    <content type="html">&lt;h2&gt;StreamGet v3.0.0&lt;/h2&gt;&lt;p&gt;Cool notes here&lt;/p&gt;</content>
  </entry>
  <entry>
    <title>StreamGet v2.0.0</title>
    <link rel="alternate" type="text/html" href="https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/v2.0.0"/>
    <content type="html">&lt;h2&gt;StreamGet v2.0.0&lt;/h2&gt;</content>
  </entry>
</feed>
"""


def _atom_bytes(version="99.0.0"):
    return _SAMPLE_ATOM.replace("3.0.0", version).encode("utf-8")


def _cached_result_dict():
    return {
        "available": True,
        "checking": False,
        "current": app_paths.APP_VERSION,
        "latest": "99.0",
        "url": "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/latest",
        "notes": "cached notes",
        "assets": ["StreamGet.exe"],
        "error": None,
        "checked_at": "2020-01-01T00:00:00+00:00",
        "source": "api",
    }


def test_release_from_atom_sample():
    rel = _release_from_atom(_SAMPLE_ATOM)
    assert rel is not None
    assert rel["version"] == "3.0.0"
    assert rel["url"] == "https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/v3.0.0"
    assert "Cool notes here" in rel["notes"]
    assert "StreamGet v3.0.0" in rel["notes"]
    assert "<h2>" not in rel["notes"]
    assert "<" not in rel["notes"]
    assert "&lt;" not in rel["notes"]
    assert rel["assets"] == []
    assert _release_from_atom("") is None
    assert _release_from_atom("not xml at all") is None
    assert _release_from_atom('<feed xmlns="http://www.w3.org/2005/Atom"></feed>') is None


def test_release_from_atom_title_only_version():
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <title>StreamGet v4.2.1</title>
    <link rel="alternate" href="https://example.com/release"/>
    <content type="html">&lt;p&gt;notes without heading version&lt;/p&gt;</content>
    </entry></feed>"""
    rel = _release_from_atom(atom)
    assert rel is not None
    assert rel["version"] == "4.2.1"
    assert rel["url"] == "https://example.com/release"


def test_friendly_update_error_rate_limit_reset():
    epoch = 1893456000
    expected_time = datetime.fromtimestamp(epoch).strftime("%H:%M")
    err = web_api.urllib.error.HTTPError(
        "https://api.github.com/", 403, "rate limit",
        hdrs={"X-RateLimit-Reset": str(epoch)}, fp=None,
    )
    msg = web_api._friendly_update_error(err)
    assert "403" in msg
    assert "rate limit" in msg
    assert expected_time in msg
    err2 = web_api.urllib.error.HTTPError(
        "https://api.github.com/", 429, "too many", hdrs=None, fp=None
    )
    msg2 = web_api._friendly_update_error(err2)
    assert "429" in msg2
    assert "in a few minutes" in msg2


def test_check_updates_api_403_then_atom_success(api, monkeypatch):
    seen_urls = []

    def fake_urlopen(req, timeout=None, **kwargs):
        url = getattr(req, "full_url", str(req))
        seen_urls.append(url)
        if "api.github.com" in url:
            raise web_api.urllib.error.HTTPError(url, 403, "rate limit", hdrs=None, fp=None)
        return _FakeResp(_atom_bytes("99.0.0"))

    monkeypatch.setattr(web_api.urllib.request, "urlopen", fake_urlopen)
    result = api.check_updates()
    assert result["latest"] == "99.0.0"
    assert result["available"] is True
    assert result["error"] is None
    assert result.get("source") == "atom"
    assert "api.github.com" in seen_urls[0]
    assert web_api.UPDATE_ATOM in seen_urls[1]


def test_check_updates_304_uses_cache(api, monkeypatch):
    web_api._save_update_cache('"abc123"', _cached_result_dict())
    captured_headers = []

    def fake_urlopen(req, timeout=None, **kwargs):
        captured_headers.append(dict(getattr(req, "headers", {}) or {}))
        url = getattr(req, "full_url", str(req))
        raise web_api.urllib.error.HTTPError(url, 304, "Not Modified", hdrs=None, fp=None)

    monkeypatch.setattr(web_api.urllib.request, "urlopen", fake_urlopen)
    result = api.check_updates()
    assert result.get("source") == "cache"
    assert result["error"] is None
    assert result["latest"] == "99.0"
    assert result["available"] is True
    assert result["checked_at"] != "2020-01-01T00:00:00+00:00"
    # If-None-Match was sent with the cached etag
    flat_values = [v for h in captured_headers for v in h.values()]
    assert '"abc123"' in flat_values


def test_check_updates_cached_when_both_fail(api, monkeypatch):
    web_api._save_update_cache('"abc123"', _cached_result_dict())

    def fake_urlopen(req, timeout=None, **kwargs):
        url = getattr(req, "full_url", str(req))
        raise web_api.urllib.error.HTTPError(url, 403, "rate limit", hdrs=None, fp=None)

    monkeypatch.setattr(web_api.urllib.request, "urlopen", fake_urlopen)
    result = api.check_updates()
    assert result.get("source") == "cache"
    assert result["latest"] == "99.0"
    assert result["available"] is True
    assert result["error"] is not None
    assert "403" in result["error"]
    assert "rate limit" in result["error"]
    assert result["error"] != "No internet connection."
    # Returned dict is a copy: mutating it does not corrupt the cache file.
    result["latest"] = "mutated"
    loaded = web_api._load_update_cache()
    assert loaded is not None
    assert loaded["result"]["latest"] == "99.0"


class _FakeRespWithHeaders(_FakeResp):
    def __init__(self, payload: bytes, headers=None):
        super().__init__(payload)
        self.headers = headers or {}


def test_check_updates_api_success_saves_cache(api, monkeypatch):
    monkeypatch.setattr(
        web_api.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeRespWithHeaders(_release_json_for("99.0"), headers={"ETag": '"xyz789"'}),
    )
    result = api.check_updates()
    assert result.get("source") == "api"
    assert result["latest"] == "99.0"
    loaded = web_api._load_update_cache()
    assert loaded is not None
    assert loaded["etag"] == '"xyz789"'
    assert loaded["result"]["latest"] == "99.0"


def test_update_cache_corrupt_is_safe(api, tmp_path):
    path = web_api._update_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json{{{", encoding="utf-8")
    assert web_api._load_update_cache() is None
    # Saving still works after corruption.
    web_api._save_update_cache('"e1"', _cached_result_dict())
    loaded = web_api._load_update_cache()
    assert loaded is not None
    assert loaded["etag"] == '"e1"'


# ---------------------------------------------------------------------------
# In-app update download
# ---------------------------------------------------------------------------

def test_update_asset_name(api):
    assert web_api._update_asset_name("win32") == "StreamGet.exe"
    assert web_api._update_asset_name("win") == "StreamGet.exe"
    assert web_api._update_asset_name("linux") == "StreamGet_Linux.deb"
    assert web_api._update_asset_name("linux2") == "StreamGet_Linux.deb"
    assert web_api._update_asset_name("darwin") is None
    assert api._update_asset_name("win32") == "StreamGet.exe"
    assert api._update_asset_name("linux") == "StreamGet_Linux.deb"
    assert api._update_asset_name("darwin") is None
    assert Api._update_asset_name("win32") == "StreamGet.exe"


class _FakeDownloadResp:
    def __init__(self, payload: bytes):
        self._payload = payload
        self.headers = {"Content-Length": str(len(payload))}
        self._pos = 0

    def read(self, size=-1):
        if self._pos >= len(self._payload):
            return b""
        if size is None or size < 0:
            chunk = self._payload[self._pos:]
            self._pos = len(self._payload)
            return chunk
        chunk = self._payload[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _wait_for_update_download(api, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with api._update_download_lock:
            state = dict(api._update_download)
        if not state.get("running"):
            break
        time.sleep(0.05)
    with api._update_download_lock:
        return dict(api._update_download)


def test_download_update_refuses_while_running(api):
    with api._update_download_lock:
        api._update_download["running"] = True
    result = api.download_update()
    assert result == {"error": "An update is already downloading."}


def test_download_update_no_package_for_platform(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    result = api.download_update()
    assert result == {"error": "No update package is available for this platform."}


def test_download_update_linux_success(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    payload = b"!<arch>\n" + b"fake deb content " * 10
    applied = []

    def fake_apply(deb_path):
        applied.append(str(deb_path))
        with api._update_download_lock:
            api._update_download["message"] = (
                "Installer started. Approve the password prompt, then restart StreamGet."
            )
            api._update_download["restart_required"] = True

    monkeypatch.setattr(api, "_apply_linux_update", fake_apply)
    monkeypatch.setattr(
        web_api.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeDownloadResp(payload),
    )
    result = api.download_update()
    assert result == {"started": True}
    final = _wait_for_update_download(api)
    assert applied, "linux apply should have been called"
    assert applied[0].endswith("StreamGet_Linux.deb")
    assert final["done"] is True
    assert final["running"] is False
    assert final["percent"] == 100
    assert final["error"] is None
    assert final["path"].endswith("StreamGet_Linux.deb")
    assert Path(final["path"]).exists()
    assert "Installer started" in final["message"]
    assert final["restart_required"] is True
    # get_state exposes a copy of the download state
    state = api.get_state()
    assert state["update"]["download"]["path"] == final["path"]
    assert state["update"]["download"]["done"] is True
    state["update"]["download"]["running"] = True
    assert api.get_state()["update"]["download"]["running"] is False


def test_download_update_invalid_payload_sets_error(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    payload = b"<html>this is not a deb</html>"
    applied = []
    monkeypatch.setattr(api, "_apply_linux_update", lambda p: applied.append(str(p)))
    monkeypatch.setattr(
        web_api.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeDownloadResp(payload),
    )
    result = api.download_update()
    assert result == {"started": True}
    final = _wait_for_update_download(api)
    assert final["done"] is False
    assert final["running"] is False
    assert final["error"] is not None
    assert "not a valid update package" in final["error"]
    assert applied == []
    # The invalid package must not linger as if it were valid.
    updates_dir = app_paths.app_data_dir() / "updates"
    assert not (updates_dir / "StreamGet_Linux.deb").exists()
    assert not (updates_dir / "StreamGet_Linux.deb.part").exists()


def test_get_state_update_download_defaults(api):
    state = api.get_state()
    download = state["update"]["download"]
    assert download == {
        "running": False,
        "percent": None,
        "message": "",
        "done": False,
        "error": None,
        "path": "",
        "restart_required": False,
    }


# ---------------------------------------------------------------------------
# Fetch info: real cause on timeout / playlist fast path
# ---------------------------------------------------------------------------

class _FakeRunResult:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


_INFO_LINE = "My Title\x1fSome Uploader\x1f65\x1fhttps://example.com/t.jpg\x1f3\n"


def test_fetch_info_timeout_surfaces_error_line(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    captured_kwargs = []

    def fake_run(args, **kwargs):
        captured_kwargs.append(kwargs)
        raise subprocess.TimeoutExpired(
            args, 120,
            output=b"some stdout noise",
            stderr=b"ERROR: Video unavailable. This video is private.\n",
        )

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert result["error"] is not None
    assert "ERROR: Video unavailable" in result["error"]
    assert "timed out after 120s" in result["error"]
    assert captured_kwargs and captured_kwargs[0].get("timeout") == 120
    log_lines = api.get_logs(0)["lines"]
    assert any("ERROR: Video unavailable" in line for line in log_lines)


def test_fetch_info_timeout_generic_when_no_error_line(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])

    def fake_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 120, output="", stderr="")

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert result["error"] == "Could not fetch info (timed out). Check the link and your connection."


def test_fetch_info_playlist_adds_flat_playlist(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    captured = []

    def fake_run(args, **kwargs):
        captured.append(list(args))
        return _FakeRunResult(stdout=_INFO_LINE, stderr="", returncode=0)

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/playlist?list=PLabc123")
    assert result["error"] is None
    assert captured
    assert "--flat-playlist" in captured[0]
    assert any("%(playlist_title)s" in a for a in captured[0])
    assert web_api._PLAYLIST_INFO_TEMPLATE in captured[0]
    assert web_api._INFO_TEMPLATE not in captured[0]


def test_fetch_info_normal_video_no_flat_playlist(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    captured = []

    def fake_run(args, **kwargs):
        captured.append(list(args))
        return _FakeRunResult(stdout=_INFO_LINE, stderr="", returncode=0)

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert result["error"] is None
    assert captured
    assert "--flat-playlist" not in captured[0]
    assert not any("%(playlist_title)s" in a for a in captured[0])
    assert web_api._PLAYLIST_INFO_TEMPLATE not in captured[0]
    assert web_api._INFO_TEMPLATE in captured[0]


def test_fetch_info_na_line_sanitizes_to_none(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])

    def fake_run(args, **kwargs):
        return _FakeRunResult(stdout="NA\x1fNA\x1fNA\x1fNA\x1f823\n", stderr="", returncode=0)

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/playlist?list=PLabc123")
    assert result["error"] is None
    assert result["title"] is None
    assert result["uploader"] is None
    assert result["thumbnail"] is None
    assert result["count"] == 823
    assert result["is_playlist"] is True


def test_fetch_info_playlist_header_real_title(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])

    def fake_run(args, **kwargs):
        assert any("%(playlist_title)s" in a for a in args)
        assert "--flat-playlist" in args
        return _FakeRunResult(
            stdout="Motu Patlu Episodes\x1fNA\x1fNA\x1fNA\x1f823\n", stderr="", returncode=0
        )

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/playlist?list=PLabc123")
    assert result["error"] is None
    assert result["title"] == "Motu Patlu Episodes"
    assert result["count"] == 823
    assert result["uploader"] is None
    assert result["thumbnail"] is None
    assert result["duration_label"] == ""


def test_parse_info_output_sanitizes_missing_markers():
    parsed = _parse_info_output("Motu Patlu Episodes\x1fNA\x1fNA\x1fNA\x1f823")
    assert parsed is not None
    assert parsed["title"] == "Motu Patlu Episodes"
    assert parsed["uploader"] is None
    assert parsed["thumbnail"] is None
    assert parsed["duration"] is None
    assert parsed["count"] == 823

    parsed_na = _parse_info_output("NA\x1fNA\x1fNA\x1fNA\x1f823")
    assert parsed_na is not None
    assert parsed_na["title"] is None
    assert parsed_na["uploader"] is None
    assert parsed_na["thumbnail"] is None
    assert parsed_na["count"] == 823

    # Case-insensitive missing markers, stripped.
    assert web_api._str_or_none(" na ") is None
    assert web_api._str_or_none("None") is None
    assert web_api._str_or_none("NULL") is None
    assert web_api._str_or_none("n/a") is None
    assert web_api._str_or_none("") is None
    assert web_api._str_or_none(None) is None
    assert web_api._str_or_none(" Real Title ") == "Real Title"


def test_fetch_info_nonzero_logs_tail(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    stderr_text = "\n".join([f"line {i}" for i in range(15)] + ["ERROR: HTTP Error 403: Forbidden"])

    def fake_run(args, **kwargs):
        return _FakeRunResult(stdout="", stderr=stderr_text, returncode=1)

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert result["error"] is not None
    assert "ERROR: HTTP Error 403" in result["error"]
    log_lines = api.get_logs(0)["lines"]
    assert any("ERROR: HTTP Error 403" in line for line in log_lines)
    assert any("line 14" in line for line in log_lines)


# ---------------------------------------------------------------------------
# Deep-audit fixes (lock scope, save dir, linux installer, pause race, ...)
# ---------------------------------------------------------------------------

def _audit_item(api, tmp_path, item_id=1, **overrides):
    kwargs = dict(
        item_id=item_id,
        url="https://www.youtube.com/watch?v=abc123",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
    )
    kwargs.update(overrides)
    item = web_api._Item(**kwargs)
    with api.lock:
        api.items.append(item)
        api._item_by_id[item_id] = item
        api._next_id = max(api._next_id, item_id + 1)
    return item


def test_finish_item_history_and_open_outside_lock(api, tmp_path, monkeypatch):
    from types import SimpleNamespace

    downloaded = tmp_path / "video.mp4"
    downloaded.write_bytes(b"data")
    item = _audit_item(api, tmp_path, 1, open_after=True, title="My Video")
    item.status = "downloading"
    api._active_id = 1
    api._active_engine = object()

    events = []

    def fake_add_history(entry):
        events.append(("history", entry["filepath"], api.lock._is_owned()))

    def fake_open_path(path):
        events.append(("open", str(path), api.lock._is_owned()))

    advance_calls = []

    def fake_start_next():
        advance_calls.append((api._active_id, api.lock._is_owned()))

    monkeypatch.setattr(web_api, "add_history", fake_add_history)
    monkeypatch.setattr(web_api, "open_path", fake_open_path)
    monkeypatch.setattr(api, "_start_next_locked", fake_start_next)

    result = SimpleNamespace(
        ok=True, succeeded=1, files=[str(downloaded)], errors=[], returncode=0
    )
    api._finish_item(1, result)

    assert item.status == "done"
    # Queue advance still happens under the lock, with active cleared first.
    assert advance_calls == [(None, True)]
    # History + open happen after the lock is released, history first.
    assert ("history", str(downloaded), False) in events
    assert ("open", str(downloaded), False) in events
    kinds = [e[0] for e in events]
    assert kinds.index("history") < kinds.index("open")


def test_add_download_unusable_save_dir_returns_error(api, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"x")
    result = api.add_download(
        {
            "url": "https://www.youtube.com/watch?v=abc123",
            "save_dir": str(blocker / "sub"),
        }
    )
    assert "error" in result
    assert "not usable" in result["error"]
    assert api.items == []


def test_add_download_expanduser_save_dir(api, tmp_path):
    result = api.add_download(
        {
            "url": "https://www.youtube.com/watch?v=abc123",
            "save_dir": "~/expanded_audit_dir",
        }
    )
    assert result.get("ok") is True
    item = api._item_by_id[result["id"]]
    assert item.save_dir == tmp_path / "expanded_audit_dir"
    assert item.save_dir.is_dir()


def _setup_linux_update(api, monkeypatch, proc):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(web_api.shutil, "which", lambda name: "/usr/bin/" + name)
    popen_calls = []

    def fake_popen(cmd, *args, **kwargs):
        popen_calls.append((list(cmd), kwargs))
        return proc

    monkeypatch.setattr(web_api.subprocess, "Popen", fake_popen)
    payload = b"!<arch>\n" + b"fake deb content " * 5
    monkeypatch.setattr(
        web_api.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeDownloadResp(payload),
    )
    return popen_calls


def _linux_fake_proc(returncode=0, timeout=False):
    class FakeProc:
        def __init__(self):
            self.returncode = None
            self.wait_calls = []

        def wait(self, timeout=None):
            self.wait_calls.append(timeout)
            if timeout_flag:
                raise subprocess.TimeoutExpired("pkexec apt-get install", timeout or 600)
            self.returncode = returncode
            return returncode

    timeout_flag = timeout
    return FakeProc()


def test_linux_update_exit_zero(api, monkeypatch):
    proc = _linux_fake_proc(returncode=0)
    popen_calls = _setup_linux_update(api, monkeypatch, proc)
    assert api.download_update() == {"started": True}
    final = _wait_for_update_download(api)
    assert final["done"] is True
    assert final["running"] is False
    assert final["error"] is None
    assert final["message"] == "Updated. Restart StreamGet."
    assert final["restart_required"] is True
    assert final["path"].endswith("StreamGet_Linux.deb")
    assert proc.wait_calls == [600]
    pkexec_calls = [c for c, _kw in popen_calls if c[:2] == ["/usr/bin/pkexec", "/usr/bin/apt-get"]]
    assert pkexec_calls
    assert pkexec_calls[0][:4] == ["/usr/bin/pkexec", "/usr/bin/apt-get", "install", "-y"]
    assert pkexec_calls[0][4].endswith("StreamGet_Linux.deb")


def test_linux_update_exit_nonzero(api, monkeypatch):
    proc = _linux_fake_proc(returncode=1)
    _setup_linux_update(api, monkeypatch, proc)
    assert api.download_update() == {"started": True}
    final = _wait_for_update_download(api)
    assert final["done"] is False
    assert final["running"] is False
    assert final["error"] == "Update cancelled or failed (exit 1)."
    assert final["restart_required"] is True
    assert proc.wait_calls == [600]


def test_linux_update_installer_timeout(api, monkeypatch):
    proc = _linux_fake_proc(timeout=True)
    _setup_linux_update(api, monkeypatch, proc)
    assert api.download_update() == {"started": True}
    final = _wait_for_update_download(api)
    assert final["done"] is True
    assert final["running"] is False
    assert final["error"] is None
    assert final["message"] == "Installer still running. Restart StreamGet when it finishes."
    assert final["restart_required"] is True


def test_fetch_info_nonzero_na_title_returns_error(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])

    def fake_run(args, **kwargs):
        return _FakeRunResult(
            stdout="NA\x1fNA\x1fNA\x1fNA\x1f823\n",
            stderr="ERROR: Video unavailable\n",
            returncode=1,
        )

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/playlist?list=PLabc123")
    assert result["error"] is not None
    assert "ERROR: Video unavailable" in result["error"]
    assert result["title"] is None
    assert result["count"] is None


def test_fetch_info_nonzero_real_title_keeps_success(api, monkeypatch):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])

    def fake_run(args, **kwargs):
        return _FakeRunResult(
            stdout="Real Title\x1fSome Uploader\x1f65\x1fhttps://example.com/t.jpg\x1fNA\n",
            stderr="WARNING: something odd happened\n",
            returncode=1,
        )

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)
    result = api.fetch_info("https://www.youtube.com/watch?v=abc123")
    assert result["error"] is None
    assert result["title"] == "Real Title"
    log_lines = api.get_logs(0)["lines"]
    assert any("WARNING: something odd" in line for line in log_lines)


def test_make_request_filters_kwargs_by_dataclass_fields(api, tmp_path, monkeypatch):
    from dataclasses import dataclass, field as dc_field

    @dataclass
    class FakeRequest:
        url: str
        save_dir: Path
        quality: str = "1080"
        container: str = "mp4"
        playlist_start: object = None
        playlist_end: object = None
        ytdlp_cmd: list = dc_field(default_factory=list)
        ffmpeg_path: object = None
        embed_thumbnail: bool = False
        # No embed_subtitles / no_playlist: older engine compatibility.

    monkeypatch.setattr(web_api, "DownloadRequest", FakeRequest)
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    item = _audit_item(
        api, tmp_path, 1, embed_thumbnail=True, embed_subtitles=True, mode="video"
    )
    req = api._make_request(item)
    assert req.url == item.url
    assert req.ytdlp_cmd == ["yt-dlp"]
    # Supported flag is kept; unsupported flags are dropped by filtering.
    assert req.embed_thumbnail is True
    assert not hasattr(req, "embed_subtitles")
    assert not hasattr(req, "no_playlist")


def test_pause_starting_item_is_consumed(api, tmp_path):
    item = _audit_item(api, tmp_path, 1)
    item.status = "downloading"
    api._active_id = 1
    engine = web_api.DownloaderEngine(lambda event: None)
    api._active_engine = engine
    # Engine not yet entered download(): no active pause event registered.
    assert engine.pause() is False

    assert api.pause_item(1) is True
    assert api._paused is True
    assert item.status == "paused"
    assert item.pause_event.is_set() is False
    log_lines = api.get_logs(0)["lines"]
    assert not any("Pause is not supported" in line for line in log_lines)

    # Early resume before registration also works via the same event.
    assert api.resume_item(1) is True
    assert api._paused is False
    assert item.pause_event.is_set() is True
    assert item.status == "downloading"


def test_pause_queued_item_pending_then_consumed_on_start(api, tmp_path, monkeypatch, gate_probes):
    from types import SimpleNamespace

    item = _audit_item(api, tmp_path, 1)
    assert api.pause_item(1) is True
    assert item.pause_pending is True
    assert item.status == "queued"
    assert not any(
        "Pause is not supported" in line for line in api.get_logs(0)["lines"]
    )

    recorded = []

    class FakeEngine:
        def __init__(self, on_event):
            self.on_event = on_event

        def pause(self):
            return False

        def resume(self):
            return False

        def download(self, req, cancel_event, pause_event=None):
            recorded.append(pause_event.is_set() if pause_event is not None else None)
            deadline = time.time() + 5
            while (
                pause_event is not None
                and not pause_event.is_set()
                and not cancel_event.is_set()
                and time.time() < deadline
            ):
                time.sleep(0.02)
            return SimpleNamespace(ok=False, succeeded=0, files=[], errors=[], returncode=None)

    monkeypatch.setattr(web_api, "DownloaderEngine", FakeEngine)
    monkeypatch.setattr(api, "_make_request", lambda it: object())
    # The requirements gate re-verifies before starting: report ready.
    # (gate_probes above supplies the platform-correct WebView2 probe.)
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _ready_dep_report())
    monkeypatch.setattr(api, "_requirements_present_fast", lambda: (True, []))
    with api.lock:
        api._start_next_locked()

    deadline = time.time() + 5
    while not recorded and time.time() < deadline:
        time.sleep(0.02)
    # The engine saw the pause event already cleared at entry.
    assert recorded == [False]
    assert api._paused is True
    assert item.status == "paused"
    # Release the fake worker so the test ends cleanly.
    assert api.resume_item(1) is True


def _poll_install_done(api, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not api.install_state.get("running"):
            break
        time.sleep(0.05)


def test_write_start_menu_shortcut_failure_and_timeout(tmp_path, monkeypatch):
    from types import SimpleNamespace

    lnk = tmp_path / "Menu" / "StreamGet.lnk"
    target = tmp_path / "StreamGet.exe"
    monkeypatch.setattr(web_api, "_start_menu_lnk", lambda: lnk)

    monkeypatch.setattr(
        web_api.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=""),
    )
    result = web_api._write_start_menu_shortcut(target)
    assert result["ok"] is False
    assert "shortcut" in result["error"].lower()

    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired("powershell", 60)

    monkeypatch.setattr(web_api.subprocess, "run", boom)
    result2 = web_api._write_start_menu_shortcut(target)
    assert result2["ok"] is False
    assert "timed out" in result2["error"]

    monkeypatch.setattr(
        web_api.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    assert web_api._write_start_menu_shortcut(target) == {"ok": True}


def test_meta_fetch_falls_back_when_direct_thumb_raises(api, tmp_path, monkeypatch):
    item = _audit_item(api, tmp_path, 1)
    thumb_file = tmp_path / "thumb.jpg"
    thumb_file.write_bytes(b"img")
    calls = []

    def boom(url, thumb):
        calls.append(("direct", thumb))
        raise RuntimeError("direct failed")

    def fake_fallback(it):
        calls.append(("fallback", it.url))
        return (str(thumb_file), "Fallback Title")

    monkeypatch.setattr(api, "_download_thumb_url", boom)
    monkeypatch.setattr(api, "_fetch_thumb_via_ytdlp", fake_fallback)
    api._start_meta_fetch(item, "https://example.com/thumb.jpg")

    deadline = time.time() + 5
    while time.time() < deadline and not item.thumb_path:
        time.sleep(0.02)
    assert item.thumb_path == str(thumb_file)
    assert item.title == "Fallback Title"
    assert [c[0] for c in calls] == ["direct", "fallback"]
    assert any("Thumbnail download failed" in line for line in api.get_logs(0)["lines"])


def test_start_next_missing_tool_queue_is_iterative(api, tmp_path, monkeypatch, gate_probes):
    for i in range(1, 601):
        _audit_item(api, tmp_path, i)
    monkeypatch.setattr(api, "_make_request", lambda it: None)
    # Requirements verify ready, so the loop reaches _make_request per item.
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _ready_dep_report())
    with api.lock:
        api._start_next_locked()
    assert api._active_id is None
    assert all(it.status == "failed" for it in api.items)


def test_get_state_reads_replaced_update_download_dict(api):
    api._update_download = {
        "running": True,
        "percent": 42,
        "message": "Downloading",
        "done": False,
        "error": None,
        "path": "",
        "restart_required": False,
    }
    state = api.get_state()
    assert state["update"]["download"]["running"] is True
    assert state["update"]["download"]["percent"] == 42
    state["update"]["download"]["percent"] = 0
    assert api._update_download["percent"] == 42


def test_update_cache_concurrent_saves_are_atomic(api):
    import threading

    def save_one(i):
        for _ in range(5):
            web_api._save_update_cache(f'"e{i}"', {"available": False, "latest": str(i)})

    threads = [threading.Thread(target=save_one, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    loaded = web_api._load_update_cache()
    assert loaded is not None
    assert loaded["etag"].strip('"').startswith("e")
    leftovers = [
        p for p in web_api._update_cache_path().parent.iterdir() if ".tmp" in p.name
    ]
    assert leftovers == []


def test_download_update_thread_start_failure_resets_state(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")

    class FakeThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("cannot start thread")

    monkeypatch.setattr(web_api.threading, "Thread", FakeThread)
    result = api.download_update()
    assert "error" in result
    assert "cannot start thread" in result["error"]
    with api._update_download_lock:
        state = dict(api._update_download)
    assert state["running"] is False
    assert state["done"] is False
    assert "cannot start thread" in str(state["error"])


# ---------------------------------------------------------------------------
# Explicit yt-dlp update (never skipped based on the installed version)
# ---------------------------------------------------------------------------

def _poll_console_done(api, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = api.get_state()["install_console"]
        if state.get("done") and not state.get("running"):
            return state
        time.sleep(0.05)
    return api.get_state()["install_console"]


def test_update_ytdlp_installs_even_when_present_unlike_repair(api, monkeypatch):
    from types import SimpleNamespace

    install_calls = []

    def fake_install_ytdlp(cb, cancel):
        install_calls.append((cb, cancel))
        cb(None, "Downloading yt-dlp...")
        cb(50, "Installing yt-dlp...")
        return Path("yt-dlp")

    # yt-dlp already exists and reports a version: repair_tools() skips it,
    # but update_ytdlp() must reinstall unconditionally.
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _ready_dep_report())
    monkeypatch.setattr(web_api.deps, "install_ytdlp", fake_install_ytdlp)
    monkeypatch.setattr(web_api.deps, "ytdlp_command", lambda: ["yt-dlp"])

    version_calls = []

    def fake_run(args, **kwargs):
        version_calls.append((list(args), kwargs))
        return SimpleNamespace(stdout="2026.12.06\n", stderr="", returncode=0)

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)

    # Contrast: repair skips the (present, versioned) yt-dlp entirely.
    assert api.repair_tools() == {"started": True}
    repair_state = _poll_console_done(api)
    assert repair_state["done"] is True
    assert install_calls == []

    assert api.update_ytdlp() == {"started": True}
    state = _poll_console_done(api)
    assert len(install_calls) == 1
    assert state["running"] is False
    assert state["done"] is True
    assert state["error"] is None
    assert state["command"] == "yt-dlp updated: 2026.12.06"
    console_lines = api.get_install_console(0)["lines"]
    assert "yt-dlp updated: 2026.12.06" in console_lines
    assert any("Downloading yt-dlp..." in line for line in console_lines)
    # Freshly installed binary was version-checked with a bounded timeout.
    assert version_calls
    assert version_calls[0][0][-1] == "--version"
    assert version_calls[0][1].get("timeout")


def test_update_ytdlp_refuses_while_console_running(api, monkeypatch):
    calls = []
    monkeypatch.setattr(
        web_api.deps, "install_ytdlp", lambda cb, cancel: calls.append((cb, cancel))
    )
    with api._console_lock:
        api._console_state = {
            "running": True,
            "command": "Repairing tools...",
            "done": False,
            "error": None,
        }
    result = api.update_ytdlp()
    assert result == {"error": "Another install is already running."}
    assert calls == []


def test_update_ytdlp_failure_sets_console_error(api, monkeypatch):
    def fake_install_ytdlp(cb, cancel):
        raise RuntimeError("network gone")

    monkeypatch.setattr(web_api.deps, "install_ytdlp", fake_install_ytdlp)
    assert api.update_ytdlp() == {"started": True}
    state = _poll_console_done(api)
    assert state["running"] is False
    assert state["done"] is True
    assert state["error"] == "network gone"
    assert "network gone" in api.get_install_console(0)["lines"]


# ---------------------------------------------------------------------------
# Cookies config, update_ffmpeg, restart_app, windows update flow
# ---------------------------------------------------------------------------

def test_cookies_browser_config_roundtrip_and_validation(api):
    assert api.get_state()["config"]["cookies_browser"] == ""

    result = api.save_settings({"cookies_browser": " Firefox "})
    assert result["ok"] is True
    assert result["config"]["cookies_browser"] == "firefox"
    assert api.get_state()["config"]["cookies_browser"] == "firefox"
    assert app_paths.load_config()["cookies_browser"] == "firefox"

    # Unknown values are silently rejected (previous value kept).
    result2 = api.save_settings({"cookies_browser": "not-a-browser"})
    assert result2["ok"] is True
    assert result2["config"]["cookies_browser"] == "firefox"
    assert app_paths.load_config()["cookies_browser"] == "firefox"

    for browser in ("chrome", "chromium", "edge", "brave", "opera", "vivaldi", "safari", "whale"):
        saved = api.save_settings({"cookies_browser": browser.upper()})
        assert saved["config"]["cookies_browser"] == browser

    cleared = api.save_settings({"cookies_browser": ""})
    assert cleared["config"]["cookies_browser"] == ""
    assert app_paths.load_config()["cookies_browser"] == ""


def test_make_request_passes_cookies_from_browser(api, tmp_path, monkeypatch):
    from dataclasses import dataclass, field as dc_field

    @dataclass
    class FakeRequest:
        url: str
        save_dir: Path
        quality: str = "1080"
        container: str = "mp4"
        playlist_start: object = None
        playlist_end: object = None
        ytdlp_cmd: list = dc_field(default_factory=list)
        ffmpeg_path: object = None
        embed_thumbnail: bool = False
        embed_subtitles: bool = False
        no_playlist: bool = False
        cookies_from_browser: object = None

    monkeypatch.setattr(web_api, "DownloadRequest", FakeRequest)
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    item = _audit_item(api, tmp_path, 1)

    api.config["cookies_browser"] = "firefox"
    req = api._make_request(item)
    assert req.cookies_from_browser == "firefox"

    api.config["cookies_browser"] = ""
    req2 = api._make_request(item)
    assert req2.cookies_from_browser is None


def test_make_request_passes_js_runtime(api, tmp_path, monkeypatch):
    from dataclasses import dataclass, field as dc_field

    @dataclass
    class FakeRequest:
        url: str
        save_dir: Path
        quality: str = "1080"
        container: str = "mp4"
        playlist_start: object = None
        playlist_end: object = None
        ytdlp_cmd: list = dc_field(default_factory=list)
        ffmpeg_path: object = None
        js_runtime: object = None

    monkeypatch.setattr(web_api, "DownloadRequest", FakeRequest)
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(
        web_api.deps, "find_js_runtime", lambda: "node:/usr/bin/node"
    )
    item = _audit_item(api, tmp_path, 1)

    req = api._make_request(item)
    assert req.js_runtime == "node:/usr/bin/node"


def test_make_request_js_runtime_none_when_not_found(api, tmp_path, monkeypatch):
    from dataclasses import dataclass, field as dc_field

    @dataclass
    class FakeRequest:
        url: str
        save_dir: Path
        quality: str = "1080"
        container: str = "mp4"
        playlist_start: object = None
        playlist_end: object = None
        ytdlp_cmd: list = dc_field(default_factory=list)
        ffmpeg_path: object = None
        js_runtime: object = None

    monkeypatch.setattr(web_api, "DownloadRequest", FakeRequest)
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(web_api.deps, "find_js_runtime", lambda: None)
    item = _audit_item(api, tmp_path, 1)

    req = api._make_request(item)
    assert req.js_runtime is None


def test_make_request_drops_js_runtime_for_older_engine(api, tmp_path, monkeypatch):
    from dataclasses import dataclass, field as dc_field

    @dataclass
    class FakeRequest:
        url: str
        save_dir: Path
        quality: str = "1080"
        container: str = "mp4"
        playlist_start: object = None
        playlist_end: object = None
        ytdlp_cmd: list = dc_field(default_factory=list)
        ffmpeg_path: object = None
        # No js_runtime: an older engine must still accept the request.

    monkeypatch.setattr(web_api, "DownloadRequest", FakeRequest)
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(
        web_api.deps, "find_js_runtime", lambda: "node:/usr/bin/node"
    )
    item = _audit_item(api, tmp_path, 1)

    req = api._make_request(item)
    assert req.url == item.url
    assert not hasattr(req, "js_runtime")


def test_update_ffmpeg_installs_even_when_present(api, monkeypatch):
    from types import SimpleNamespace

    install_calls = []

    def fake_install_ffmpeg(cb, cancel):
        install_calls.append((cb, cancel))
        cb(None, "Downloading ffmpeg...")
        cb(100, "ffmpeg installed successfully.")
        return Path("/fake/ffmpeg")

    monkeypatch.setattr(web_api.deps, "install_ffmpeg", fake_install_ffmpeg)
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _ready_dep_report())
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: Path("/fake/ffmpeg"))

    version_calls = []

    def fake_run(args, **kwargs):
        version_calls.append((list(args), kwargs))
        return SimpleNamespace(
            stdout="ffmpeg version 7.1.1 Copyright (c) the FFmpeg developers\nbuilt with gcc\n",
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(web_api.subprocess, "run", fake_run)

    assert api.update_ffmpeg() == {"started": True}
    state = _poll_console_done(api)
    assert len(install_calls) == 1
    assert state["running"] is False
    assert state["done"] is True
    assert state["error"] is None
    assert state["command"] == "ffmpeg updated: ffmpeg version 7.1.1 Copyright (c) the FFmpeg developers"
    assert any(
        "ffmpeg updated: ffmpeg version 7.1.1" in line
        for line in api.get_install_console(0)["lines"]
    )
    assert version_calls
    assert version_calls[0][0][0] == str(Path("/fake/ffmpeg"))
    assert "-version" in version_calls[0][0]
    assert version_calls[0][1].get("timeout")


def test_update_ffmpeg_refuses_while_console_running(api, monkeypatch):
    calls = []
    monkeypatch.setattr(
        web_api.deps, "install_ffmpeg", lambda cb, cancel: calls.append((cb, cancel))
    )
    with api._console_lock:
        api._console_state = {
            "running": True,
            "command": "Updating yt-dlp...",
            "done": False,
            "error": None,
        }
    result = api.update_ffmpeg()
    assert result == {"error": "Another install is already running."}
    assert calls == []


def test_update_ffmpeg_failure_sets_console_error(api, monkeypatch):
    def fake_install_ffmpeg(cb, cancel):
        raise RuntimeError("ffmpeg download failed")

    monkeypatch.setattr(web_api.deps, "install_ffmpeg", fake_install_ffmpeg)
    assert api.update_ffmpeg() == {"started": True}
    state = _poll_console_done(api)
    assert state["running"] is False
    assert state["done"] is True
    assert state["error"] == "ffmpeg download failed"
    assert "ffmpeg download failed" in api.get_install_console(0)["lines"]


def test_update_ffmpeg_fallback_message_when_version_unreadable(api, monkeypatch):
    monkeypatch.setattr(web_api.deps, "install_ffmpeg", lambda cb, cancel: None)
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(web_api.deps, "find_ffmpeg", lambda: None)
    assert api.update_ffmpeg() == {"started": True}
    state = _poll_console_done(api)
    assert state["done"] is True
    assert state["error"] is None
    assert state["command"] == "ffmpeg updated."


class _FakeWindow:
    def __init__(self):
        self.destroy_calls = 0

    def destroy(self):
        self.destroy_calls += 1


class _FakeTimer:
    instances = []

    def __init__(self, delay, function, *args, **kwargs):
        self.delay = delay
        self.function = function
        self.args = args
        _FakeTimer.instances.append(self)

    def start(self):
        self.function(*self.args)


def _setup_restart(api, monkeypatch):
    _FakeTimer.instances = []
    monkeypatch.setattr(web_api.threading, "Timer", _FakeTimer)
    popen_calls = []

    def fake_popen(cmd, *args, **kwargs):
        popen_calls.append((list(cmd), kwargs))
        return object()

    monkeypatch.setattr(web_api.subprocess, "Popen", fake_popen)
    window = _FakeWindow()
    api.set_window(window)
    return window, popen_calls


def _patch_streamget_dir_exists(monkeypatch, exists):
    real_exists = Path.exists

    def fake_exists(self):
        # Compare Path objects so the check also matches on Windows, where
        # str(Path("/usr/share/streamget")) uses backslash separators.
        if self == Path("/usr/share/streamget"):
            return exists
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", fake_exists)


def test_restart_app_linux_installed_launcher(api, monkeypatch):
    window, popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    _patch_streamget_dir_exists(monkeypatch, True)
    monkeypatch.setattr(
        web_api.shutil,
        "which",
        lambda name: "/usr/bin/streamget" if name == "streamget" else None,
    )
    result = api.restart_app()
    assert result == {"ok": True}
    assert popen_calls[0][0] == ["streamget"]
    kwargs = popen_calls[0][1]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["start_new_session"] is True
    assert _FakeTimer.instances[0].delay == 0.3
    assert window.destroy_calls == 1


def test_restart_app_linux_source_fallback(api, monkeypatch):
    window, popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    _patch_streamget_dir_exists(monkeypatch, False)
    monkeypatch.setattr(web_api.shutil, "which", lambda name: None)
    script = Path(web_api.__file__).resolve().parent / "downloader.py"
    result = api.restart_app()
    assert result == {"ok": True}
    assert popen_calls[0][0] == [sys.executable, str(script)]
    assert Path(popen_calls[0][0][1]).exists()
    assert popen_calls[0][1]["start_new_session"] is True
    assert window.destroy_calls == 1


def test_restart_app_windows_frozen_close_only_when_update_pending(api, monkeypatch):
    window, popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with api._update_download_lock:
        api._update_download["restart_required"] = True
    result = api.restart_app()
    assert result == {"ok": True}
    # The updater script relaunches after exit; spawning here would race it.
    assert popen_calls == []
    assert window.destroy_calls == 1


def test_restart_app_windows_frozen_spawns_exe_without_pending_update(api, monkeypatch):
    window, popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with api._update_download_lock:
        api._update_download["restart_required"] = False
    result = api.restart_app()
    assert result == {"ok": True}
    assert popen_calls[0][0] == [sys.executable]
    kwargs = popen_calls[0][1]
    assert kwargs["creationflags"] == getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    assert "start_new_session" not in kwargs
    assert window.destroy_calls == 1


def test_restart_app_windows_source_run(api, monkeypatch):
    window, popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    script = Path(web_api.__file__).resolve().parent / "downloader.py"
    result = api.restart_app()
    assert result == {"ok": True}
    assert popen_calls[0][0] == [sys.executable, str(script)]
    assert window.destroy_calls == 1


def test_restart_app_spawn_failure_keeps_window_open(api, monkeypatch):
    window, _popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    _patch_streamget_dir_exists(monkeypatch, False)
    monkeypatch.setattr(web_api.shutil, "which", lambda name: None)

    def boom(*args, **kwargs):
        raise OSError("spawn boom")

    monkeypatch.setattr(web_api.subprocess, "Popen", boom)
    result = api.restart_app()
    assert "error" in result
    assert "spawn boom" in result["error"]
    assert window.destroy_calls == 0
    assert _FakeTimer.instances == []


def test_apply_windows_update_restart_required_no_autoclose(api, tmp_path, monkeypatch):
    window, popen_calls = _setup_restart(api, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "StreamGet.exe"))

    new_exe = tmp_path / "updates" / "StreamGet.exe"
    new_exe.parent.mkdir(parents=True, exist_ok=True)
    new_exe.write_bytes(b"MZfake")

    api._apply_windows_update(new_exe)

    assert popen_calls
    cmd = popen_calls[0][0]
    assert cmd[0] == "powershell"
    assert "-File" in cmd
    script_text = Path(cmd[-1]).read_text(encoding="utf-8")
    assert "Wait-Process -Id" in script_text
    assert "Copy-Item -Force" in script_text
    assert "Start-Process" in script_text

    with api._update_download_lock:
        state = dict(api._update_download)
    assert state["message"] == "Update downloaded. Restart to finish."
    assert state["restart_required"] is True
    # No auto-close anymore: closing is restart_app()'s job.
    assert window.destroy_calls == 0
    assert _FakeTimer.instances == []


# ---------------------------------------------------------------------------
# Verified requirements gate, watcher, and mid-download tool loss
# ---------------------------------------------------------------------------

def _fake_dep_report(**found_overrides):
    from deps import DependencyReport, DepStatus

    found = {
        "python": True,
        "tkinter": True,
        "ffmpeg": True,
        "ytdlp": True,
        "webview": True,
        "js_runtime": True,
    }
    found.update(found_overrides)

    def status(name, key):
        return DepStatus(
            name,
            found[key],
            "ok" if found[key] else "missing",
            version="1.0" if found[key] else None,
        )

    return DependencyReport(
        python=status("python", "python"),
        tkinter=status("tkinter", "tkinter"),
        ffmpeg=status("ffmpeg", "ffmpeg"),
        ytdlp=status("yt-dlp", "ytdlp"),
        webview=status("webview", "webview"),
        js_runtime=status("js-runtime", "js_runtime"),
    )


def test_no_winget_python_install_logic_remains(api):
    assert not hasattr(web_api, "_winget_python_ps")
    assert not hasattr(api, "install_python")


def test_requirements_status_all_found_and_each_missing(api, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    api._dep_report = _fake_dep_report()
    api._webview2 = None
    ready, missing = api._requirements_status()
    assert ready is True
    assert missing == []

    # Python/tkinter are informational only.
    api._dep_report = _fake_dep_report(python=False, tkinter=False)
    ready, missing = api._requirements_status()
    assert ready is True
    assert missing == []

    for field in ("ytdlp", "ffmpeg", "js_runtime", "webview"):
        api._dep_report = _fake_dep_report(**{field: False})
        ready, missing = api._requirements_status()
        assert ready is False
        assert field in missing

    # Windows: webview2 must be True; False or None counts as missing.
    monkeypatch.setattr(sys, "platform", "win32")
    api._dep_report = _fake_dep_report()
    api._webview2 = False
    ready, missing = api._requirements_status()
    assert ready is False
    assert "webview2" in missing
    api._webview2 = None
    ready, missing = api._requirements_status()
    assert ready is False
    assert "webview2" in missing
    api._webview2 = True
    ready, missing = api._requirements_status()
    assert ready is True
    assert missing == []

    # Non-Windows: webview2 None is not missing.
    monkeypatch.setattr(sys, "platform", "linux")
    api._webview2 = None
    ready, missing = api._requirements_status()
    assert ready is True
    assert "webview2" not in missing


def test_get_state_requirements_and_onboarding_shape(api):
    state = api.get_state()
    assert set(state["requirements"]) == {"ready", "missing", "checking"}
    assert state["requirements"]["ready"] is False
    assert state["requirements"]["missing"] == []
    # No report yet: still checking by definition.
    assert state["requirements"]["checking"] is True
    assert state["onboarding"] == {"open": False, "installing": False, "error": None}

    api._dep_report = _fake_dep_report()
    api._webview2 = True
    api._onboarding_open = True
    api._dep_checking = True
    api.install_state["running"] = True
    api.install_state["error"] = "boom"
    state = api.get_state()
    assert state["requirements"] == {"ready": True, "missing": [], "checking": True}
    assert state["onboarding"] == {"open": True, "installing": True, "error": "boom"}


def test_add_download_blocked_while_gate_open(api, tmp_path):
    api._onboarding_open = True
    result = api.add_download(
        {
            "url": "https://www.youtube.com/watch?v=abc123",
            "save_dir": str(tmp_path),
        }
    )
    assert result == {"error": "Finish the setup first: required tools are being installed."}
    assert api.items == []


def test_open_onboarding_starts_install_automatically(api, monkeypatch):
    calls = []
    monkeypatch.setattr(api, "start_install", lambda: calls.append(True))

    api._open_onboarding(["ytdlp"])
    assert api._onboarding_open is True
    assert calls == [True]
    assert any("ytdlp" in line for line in api.get_logs(0)["lines"])

    # While an install is already running, opening again does not restart it.
    api.install_state["running"] = True
    api._close_onboarding()
    assert api._onboarding_open is False
    api._open_onboarding(["ffmpeg"])
    assert api._onboarding_open is True
    assert calls == [True]


def test_requirements_tick_opens_gate_when_not_ready(api, monkeypatch, gate_probes):
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _fake_dep_report(ytdlp=False))
    calls = []
    monkeypatch.setattr(api, "start_install", lambda: calls.append(True))

    api._requirements_tick()

    assert api._onboarding_open is True
    assert calls == [True]
    assert api.get_state()["requirements"]["ready"] is False
    assert "ytdlp" in api.get_state()["requirements"]["missing"]
    assert any("Reinstalling" in line for line in api.get_logs(0)["lines"])


class _GateFakeEngine:
    pause_supported = True
    resume_supported = True

    def __init__(self):
        self.pause_calls = 0
        self.resume_calls = 0

    def pause(self):
        self.pause_calls += 1
        return True

    def resume(self):
        self.resume_calls += 1
        return True


def test_requirements_tick_closes_gate_and_resumes_paused_item(api, tmp_path, monkeypatch, gate_probes):
    item = _audit_item(api, tmp_path, 1)
    item.status = "downloading"
    api._active_id = 1
    engine = _GateFakeEngine()
    api._active_engine = engine
    api._paused = False

    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _fake_dep_report(ytdlp=False))
    install_calls = []
    monkeypatch.setattr(api, "start_install", lambda: install_calls.append(True))

    api._requirements_tick()
    assert api._onboarding_open is True
    assert engine.pause_calls == 1
    assert item.status == "waiting"
    assert item.status_text == "Waiting for tools…"
    assert api._gate_paused_item == 1
    assert install_calls == [True]

    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _fake_dep_report())
    api._requirements_tick()
    assert api._onboarding_open is False
    assert engine.resume_calls == 1
    assert item.status == "downloading"
    assert api._paused is False
    assert api._gate_paused_item is None
    assert any(
        "All required tools are ready again." in line for line in api.get_logs(0)["lines"]
    )


def test_requirements_tick_requeues_gate_item_when_not_active(api, tmp_path, monkeypatch, gate_probes):
    item = _audit_item(api, tmp_path, 1)
    item.status = "waiting"
    item.status_text = "Waiting for tools…"
    api._onboarding_open = True
    api._gate_paused_item = 1
    api._active_id = None

    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _fake_dep_report())
    start_calls = []
    monkeypatch.setattr(api, "_start_next_locked", lambda: start_calls.append(True))

    api._requirements_tick()

    assert api._onboarding_open is False
    assert item.status == "queued"
    assert api._gate_paused_item is None
    assert start_calls == [True]


def test_requirements_recovered_does_not_resume_user_paused_item(api, tmp_path):
    item = _audit_item(api, tmp_path, 1)
    item.status = "waiting"
    item.status_text = "Waiting for tools…"
    api._active_id = 1
    api._paused = True
    api._onboarding_open = True
    api._gate_paused_item = None
    engine = _GateFakeEngine()
    api._active_engine = engine

    api._requirements_recovered()

    assert engine.resume_calls == 0
    assert api._onboarding_open is False
    assert item.status == "paused"


def test_start_next_blocked_until_requirements_ready(api, tmp_path, monkeypatch, gate_probes):
    item = _audit_item(api, tmp_path, 1)
    monkeypatch.setattr(web_api.deps, "check_dependencies", lambda: _fake_dep_report(ffmpeg=False))
    install_calls = []
    monkeypatch.setattr(api, "start_install", lambda: install_calls.append(True))

    with api.lock:
        api._start_next_locked()

    assert api._active_id is None
    assert item.status == "queued"
    assert item.status_text == "Waiting for tools…"
    assert api._onboarding_open is True
    assert install_calls == [True]


def test_start_install_installs_js_runtime_when_missing(api, monkeypatch, gate_probes):
    calls = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(web_api.deps, "webview_available", lambda: True)
    api._dep_report = _fake_dep_report(js_runtime=False)

    def fake_install_js_runtime(cb, cancel):
        calls.append("js_runtime")
        cb(None, "JavaScript runtime installed.")
        return Path("deno")

    monkeypatch.setattr(web_api.deps, "install_js_runtime", fake_install_js_runtime)
    monkeypatch.setattr(
        web_api.deps, "install_ytdlp", lambda cb, cancel: calls.append("ytdlp")
    )
    monkeypatch.setattr(
        web_api.deps, "install_ffmpeg", lambda cb, cancel: calls.append("ffmpeg")
    )
    monkeypatch.setattr(api, "start_dep_check", lambda: None)

    api.start_install()
    _poll_install_done(api)

    assert calls.count("js_runtime") == 1
    assert api.install_state.get("done") is True
    assert api.install_state.get("error") is None


def test_finish_item_waiting_when_tool_missing(api, tmp_path, monkeypatch):
    from types import SimpleNamespace

    item = _audit_item(api, tmp_path, 1, title="My Video")
    item.status = "downloading"
    api._active_id = 1
    api._active_engine = object()

    monkeypatch.setattr(api, "_requirements_present_fast", lambda: (False, ["ytdlp"]))
    history_calls = []
    monkeypatch.setattr(web_api, "add_history", lambda entry: history_calls.append(entry))
    advance_calls = []
    monkeypatch.setattr(api, "_start_next_locked", lambda: advance_calls.append(True))

    result = SimpleNamespace(
        ok=False, succeeded=0, files=[], errors=["yt-dlp exploded"], returncode=1
    )
    api._finish_item(1, result)

    assert item.status == "waiting"
    assert item.status_text == "Waiting for tools…"
    assert item.errors == ["yt-dlp exploded"]
    assert history_calls == []
    assert advance_calls == []
    assert api._active_id is None
    # Waiting items count as queued.
    assert api.get_state()["counts"]["queued"] == 1


def test_finish_onboarding_refuses_when_not_ready(api):
    api._dep_report = _fake_dep_report(ffmpeg=False)
    api._webview2 = True

    result = api.finish_onboarding()

    assert result == {"ok": False, "error": "Required tools are not ready yet."}
    assert api.get_state()["config"]["onboarded"] is False


def test_retry_install_clears_error_and_starts(api, monkeypatch):
    api.install_state["error"] = "boom"
    api.install_state["running"] = False
    calls = []
    monkeypatch.setattr(api, "start_install", lambda: calls.append(True))

    result = api.retry_install()

    assert result == {"ok": True}
    assert calls == [True]
    assert api.install_state.get("error") is None


def test_requirements_present_fast_reports_missing(api, tmp_path, monkeypatch):
    ytdlp_file = tmp_path / "yt-dlp"
    ytdlp_file.write_bytes(b"fake")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(web_api.deps, "ytdlp_command", lambda: [str(ytdlp_file)])
    monkeypatch.setattr(web_api.deps, "find_ffmpeg", lambda: Path("/usr/bin/ffmpeg"))
    monkeypatch.setattr(web_api.deps, "find_js_runtime", lambda: "deno:/usr/bin/deno")
    monkeypatch.setattr(web_api.deps, "webview_available", lambda: True)
    api._webview2 = None

    ready, missing = api._requirements_present_fast()
    assert ready is True
    assert missing == []

    monkeypatch.setattr(web_api.deps, "ytdlp_command", lambda: None)
    ready, missing = api._requirements_present_fast()
    assert ready is False
    assert missing == ["ytdlp"]


def test_requirements_watcher_start_stop_idempotent(api, monkeypatch):
    monkeypatch.setattr(api, "_requirements_tick", lambda: None)

    thread = api.start_requirements_watcher()
    assert thread is not None
    assert api._requirements_thread is thread
    assert thread.is_alive()

    again = api.start_requirements_watcher()
    assert again is thread

    api.stop_requirements_watcher()
    assert api._requirements_stop.is_set()
    assert api._requirements_thread is None


# ---------------------------------------------------------------------------
# Playlist range routing + "k of N" progress
# ---------------------------------------------------------------------------


def test_add_download_playlist_range_forces_playlist_mode(api):
    # Playlist URL + mode "video" + range -> treated as playlist download.
    result = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "video",
        "start": 2,
        "end": 3,
    })
    assert result.get("ok") is True
    item = api.items[0]
    assert item.playlist_start == 2
    assert item.playlist_end == 3
    assert item.mode == "playlist"


def test_add_download_plain_video_range_ignored(api):
    # A range on a plain single video (no playlist signal) is ignored.
    result = api.add_download({
        "url": "https://www.youtube.com/watch?v=abc123",
        "mode": "video",
        "start": 2,
        "end": 3,
    })
    assert result.get("ok") is True
    item = api.items[0]
    assert item.playlist_start is None
    assert item.playlist_end is None
    assert item.mode == "video"


def test_add_download_playlist_mode_no_range(api):
    result = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
    })
    assert result.get("ok") is True
    item = api.items[0]
    assert item.playlist_start is None
    assert item.playlist_end is None
    assert item.mode == "playlist"


def test_add_download_invalid_range_errors(api):
    # Non-integer start/end
    bad_start = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
        "start": "abc",
    })
    assert "error" in bad_start
    assert "whole number" in bad_start["error"] or "1 or higher" in bad_start["error"]

    bad_end = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
        "end": "xyz",
    })
    assert "error" in bad_end
    assert "whole number" in bad_end["error"] or "1 or higher" in bad_end["error"]

    zero_start = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
        "start": 0,
    })
    assert "error" in zero_start
    assert "1 or higher" in zero_start["error"]

    zero_end = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
        "end": 0,
    })
    assert "error" in zero_end
    assert "1 or higher" in zero_end["error"]

    reversed_range = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
        "start": 5,
        "end": 2,
    })
    assert "error" in reversed_range
    assert "greater than or equal" in reversed_range["error"]


def test_make_request_ranged_playlist_no_playlist_false(api, monkeypatch, tmp_path):
    # A ranged playlist item must produce a request with the range and
    # no_playlist False (i.e. playlist download).
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(web_api.deps, "find_js_runtime", lambda: None)
    item = web_api._Item(
        item_id=1,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        playlist_start=2,
        playlist_end=3,
    )
    req = api._make_request(item)
    assert req is not None
    assert req.playlist_start == 2
    assert req.playlist_end == 3
    assert req.no_playlist is False


def test_handle_engine_event_playlist_item_range_progress(api, tmp_path):
    from engine import Event

    item = web_api._Item(
        item_id=1,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        playlist_start=2,
        playlist_end=3,
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[item.item_id] = item

    # index 2 (absolute) with start=2,end=3,total=10 -> k=1, N=2
    api._handle_engine_event(1, Event(type="playlist_item", playlist_index=2, playlist_count=10))
    assert item.playlist_index == 1
    assert item.playlist_count == 2

    # index 3 -> k=2 of 2
    api._handle_engine_event(1, Event(type="playlist_item", playlist_index=3, playlist_count=10))
    assert item.playlist_index == 2
    assert item.playlist_count == 2

    # A following progress event renders "k of N" in status_text.
    api._handle_engine_event(1, Event(type="progress", percent=45.0, speed="1.2 MiB/s", eta="00:10"))
    assert "2 of 2" in item.status_text
    assert "45%" in item.status_text
    assert "1.2 MiB/s" in item.status_text


def test_handle_engine_event_playlist_item_open_range(api, tmp_path):
    from engine import Event

    # start=2, end=None, total=10 -> N = 9
    item = web_api._Item(
        item_id=2,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        playlist_start=2,
        playlist_end=None,
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[item.item_id] = item

    api._handle_engine_event(2, Event(type="playlist_item", playlist_index=2, playlist_count=10))
    assert item.playlist_index == 1
    assert item.playlist_count == 9


def test_handle_engine_event_playlist_item_unknown_count(api, tmp_path):
    from engine import Event

    # count NA (None) and no stop -> N unknown (None)
    item = web_api._Item(
        item_id=3,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        playlist_start=2,
        playlist_end=None,
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[item.item_id] = item

    api._handle_engine_event(3, Event(type="playlist_item", playlist_index=2, playlist_count=None))
    assert item.playlist_index == 1
    assert item.playlist_count is None

    # status text shows just k when N unknown
    api._handle_engine_event(3, Event(type="progress", percent=10.0))
    assert item.status_text.startswith("1") or " 1 " in item.status_text or "1 ·" in item.status_text
    assert "of" not in item.status_text


def test_handle_engine_event_playlist_item_clamps_stop(api, tmp_path):
    from engine import Event

    # stop beyond playlist size clamps: start=2, stop=99, total=5 -> N=4
    item = web_api._Item(
        item_id=4,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        playlist_start=2,
        playlist_end=99,
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[item.item_id] = item

    api._handle_engine_event(4, Event(type="playlist_item", playlist_index=2, playlist_count=5))
    assert item.playlist_index == 1
    assert item.playlist_count == 4

    api._handle_engine_event(4, Event(type="playlist_item", playlist_index=5, playlist_count=5))
    assert item.playlist_index == 4
    assert item.playlist_count == 4

    api._handle_engine_event(4, Event(type="progress", percent=50.0))
    assert "4 of 4" in item.status_text


# ---------------------------------------------------------------------------
# Playlist group / per-entry tracking (v2.3 grouped queue + history)
# ---------------------------------------------------------------------------

def test_add_download_playlist_sets_group_and_folder(api, monkeypatch, tmp_path):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(web_api.deps, "find_js_runtime", lambda: None)
    result = api.add_download({
        "url": "https://www.youtube.com/playlist?list=PLabc",
        "mode": "playlist",
        "save_dir": str(tmp_path),
        "info": {"title": "My Playlist", "is_playlist": True},
    })
    assert result.get("ok") is True
    item = api.items[0]
    assert item.group_id == f"pl-{item.item_id}"
    assert item.playlist_folder == "My Playlist"
    assert item.mode == "playlist"

    req = api._make_request(item)
    assert req is not None
    assert req.playlist_folder == "My Playlist"
    assert req.no_playlist is False


def test_add_download_single_video_no_playlist_folder(api, monkeypatch, tmp_path):
    monkeypatch.setattr(web_api, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(web_api, "find_ffmpeg", lambda: None)
    monkeypatch.setattr(web_api.deps, "find_js_runtime", lambda: None)
    result = api.add_download({
        "url": "https://www.youtube.com/watch?v=abc123",
        "mode": "video",
        "save_dir": str(tmp_path),
    })
    assert result.get("ok") is True
    item = api.items[0]
    assert item.group_id == ""
    assert item.playlist_folder == ""
    req = api._make_request(item)
    assert req is not None
    # Single video must not pass a playlist folder.
    assert getattr(req, "playlist_folder", None) in (None, "")


def test_handle_engine_event_playlist_entry_lifecycle(api, tmp_path):
    from engine import Event

    # Set up a real playlist folder with a thumbnail sidecar for index 1.
    pl_folder = tmp_path / "My Playlist"
    pl_folder.mkdir(parents=True)
    thumb = pl_folder / "001 - First [abc123] (720p).jpg"
    thumb.write_bytes(b"fakejpg")

    item = web_api._Item(
        item_id=10,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="720",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        group_id="pl-10",
        playlist_folder="My Playlist",
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[item.item_id] = item
        api._active_id = item.item_id

    # playlist_begin creates the entry as downloading.
    api._handle_engine_event(10, Event(type="playlist_begin", playlist_index=1, filename="First"))
    assert item.current_entry == 1
    assert len(item.entries) == 1
    e1 = item.entries[0]
    assert e1["index"] == 1
    assert e1["title"] == "First"
    assert e1["status"] == "downloading"

    # progress updates the active entry.
    api._handle_engine_event(10, Event(type="progress", percent=33.5, speed="1.0MiB/s", eta="00:30", filename="First"))
    assert e1["percent"] == 33.5
    assert e1["speed"] == "1.0MiB/s"
    assert e1["eta"] == "00:30"

    # file_finished marks the entry done and resolves thumb.
    finished_path = str(pl_folder / "001 - First [abc123] (720p).mp4")
    api._handle_engine_event(10, Event(type="file_finished", filepath=finished_path, filename="001 - First [abc123] (720p).mp4"))
    assert e1["status"] == "done"
    assert e1["percent"] == 100.0
    assert e1["filepath"] == finished_path
    assert e1["thumb_path"] == str(thumb)

    # Second entry: begins then errors (no filepath) -> failed with error.
    api._handle_engine_event(10, Event(type="playlist_begin", playlist_index=2, filename="Second"))
    assert item.current_entry == 2
    api._handle_engine_event(10, Event(type="error", message="HTTP Error 403"))
    e2 = [e for e in item.entries if e["index"] == 2][0]
    assert e2["status"] == "failed"
    assert e2["error"] == "HTTP Error 403"
    # item-level errors also recorded.
    assert any("403" in err for err in item.errors)

    # playlist_item mapping still works.
    api._handle_engine_event(10, Event(type="playlist_item", playlist_index=2, playlist_count=2))
    assert item.playlist_index == 2
    assert item.playlist_count == 2


def test_finish_item_playlist_partial_failure_marks_entries(api, tmp_path):
    """One failed entry with one succeeded file -> completed_with_errors, not failed."""
    f1 = tmp_path / "a.mp4"
    f1.write_bytes(b"data")

    item = web_api._Item(
        item_id=20,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        group_id="pl-20",
        playlist_folder="PL",
        entries=[
            {"index": 1, "title": "A", "status": "done", "percent": 100.0, "speed": "", "eta": "", "filepath": str(f1), "error": None, "thumb_path": ""},
            {"index": 2, "title": "B", "status": "downloading", "percent": 50.0, "speed": "", "eta": "", "filepath": "", "error": None, "thumb_path": ""},
        ],
        files=[str(f1)],
        errors=["Some items failed"],
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[item.item_id] = item
        api._active_id = item.item_id

    # Simulate engine result: not ok overall, but 1 succeeded.
    class R:
        ok = False
        succeeded = 1
        files = [str(f1)]
        errors = ["Some items failed"]
        returncode = 1

    api._finish_item(20, R())

    assert item.status == "completed_with_errors"
    statuses = {e["index"]: e["status"] for e in item.entries}
    assert statuses[1] == "done"
    # The still-downloading entry is marked failed (not left dangling).
    assert statuses[2] == "failed"
    assert item.entries[1]["error"]


def test_record_history_grouped_playlist_single_entry(api, tmp_path, monkeypatch):
    recorded = []

    def fake_add_history(entry):
        recorded.append(entry)

    monkeypatch.setattr(web_api, "add_history", fake_add_history)

    f1 = tmp_path / "001 - A.mp4"
    f2 = tmp_path / "002 - B.mp4"
    f3 = tmp_path / "003 - C.mp4"
    for p in (f1, f2, f3):
        p.write_bytes(b"x" * 10)

    item = web_api._Item(
        item_id=30,
        url="https://www.youtube.com/playlist?list=PLabc",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        group_id="pl-30",
        playlist_folder="My PL",
        playlist_start=1,
        playlist_end=3,
        title="My PL",
        files=[str(f1), str(f2), str(f3)],
        entries=[
            {"index": 1, "title": "A", "status": "done", "filepath": str(f1)},
            {"index": 2, "title": "B", "status": "done", "filepath": str(f2)},
            {"index": 3, "title": "C", "status": "done", "filepath": str(f3)},
        ],
    )

    with api.lock:
        api._record_history_locked(item, status="completed")

    # Exactly one grouped history entry for the whole playlist.
    assert len(recorded) == 1
    h = recorded[0]
    assert h["is_playlist"] is True
    assert h["group_id"] == "pl-30"
    assert h["playlist_folder"] == "My PL"
    assert h["playlist_start"] == 1
    assert h["playlist_end"] == 3
    assert h["files"] == [str(f1), str(f2), str(f3)]
    assert h["filepath"] == str(f1)
    assert len(h["entries"]) == 3
    assert h["size_bytes"] == 30


def test_migrate_history_entries_merges_legacy_playlist(api, monkeypatch):
    # Two legacy per-file entries (same url, is_playlist, no group_id) -> one grouped entry.
    legacy = [
        {"url": "https://yt/PL", "title": "Old 1", "filepath": "/tmp/a.mp4", "is_playlist": True, "status": "completed", "size_bytes": 100, "downloaded_at": "2024-01-01T00:00:00Z", "playlist_start": 1, "playlist_end": 2},
        {"url": "https://yt/PL", "title": "Old 2", "filepath": "/tmp/b.mp4", "is_playlist": True, "status": "completed", "size_bytes": 200, "downloaded_at": "2024-01-02T00:00:00Z", "playlist_start": None, "playlist_end": None},
        # non-playlist entry must pass through untouched
        {"url": "https://yt/v", "title": "Single", "filepath": "/tmp/v.mp4", "is_playlist": False, "status": "completed", "size_bytes": 50},
    ]

    merged = web_api._migrate_history_entries(legacy)
    # one grouped playlist + one single
    assert len(merged) == 2
    pl = [e for e in merged if isinstance(e, dict) and e.get("is_playlist")][0]
    single = [e for e in merged if isinstance(e, dict) and not e.get("is_playlist")][0]
    assert pl["files"] == ["/tmp/a.mp4", "/tmp/b.mp4"]
    assert pl["filepath"] == "/tmp/a.mp4"
    assert pl["size_bytes"] == 300
    assert pl["playlist_start"] == 1
    assert pl["playlist_end"] == 2
    assert pl["group_id"]  # assigned
    assert single["title"] == "Single"

    # Malformed entries must not raise and must be preserved.
    messy = [
        "not-a-dict",
        42,
        {"url": "https://yt/PL2", "is_playlist": True, "filepath": "/tmp/c.mp4", "status": "completed"},
        {"is_playlist": True, "filepath": "/tmp/d.mp4", "status": "completed"},  # no url, no group_id
    ]
    out = web_api._migrate_history_entries(messy)
    assert "not-a-dict" in out
    assert 42 in out
    # the two valid playlist dicts become grouped entries (different keys: one has url, other no url -> different groups)
    dicts = [e for e in out if isinstance(e, dict)]
    assert len(dicts) == 2
    assert all(e.get("is_playlist") for e in dicts)


def test_migrate_history_entries_does_not_raise_on_garbage():
    # Should never raise; returns input unchanged on total failure.
    assert web_api._migrate_history_entries(None) is None
    assert web_api._migrate_history_entries("oops") == "oops"


def test_counts_playlists(api, tmp_path, monkeypatch):
    # One queued playlist item + one grouped history playlist = 2 playlist folders.
    pl_item = web_api._Item(
        item_id=1,
        url="https://yt/PL",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        group_id="pl-1",
        playlist_folder="FolderA",
    )
    with api.lock:
        api.items.append(pl_item)
        api._item_by_id[1] = pl_item

    monkeypatch.setattr(web_api, "load_history", lambda: [
        {"is_playlist": True, "group_id": "pl-h1", "playlist_folder": "FolderB", "url": "u", "status": "completed"},
        {"is_playlist": False, "url": "u2", "status": "completed"},
    ])
    state = api.get_state()
    assert state["counts"]["playlists"] == 2
    # Also confirm the item snapshot carries the new fields.
    snap = state["items"][0]
    assert snap["group_id"] == "pl-1"
    assert snap["playlist_folder"] == "FolderA"
    assert snap["entries"] == []
    assert snap["done_count"] == 0


def test_open_playlist_folder_creates_and_opens(api, tmp_path, monkeypatch):
    opened = {}

    def fake_open(path):
        opened["path"] = path
        return True

    monkeypatch.setattr(web_api, "open_path", fake_open)

    item = web_api._Item(
        item_id=5,
        url="https://yt/PL",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        group_id="pl-5",
        playlist_folder="MyFolder",
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[5] = item

    res = api.open_playlist_folder(5)
    assert res.get("ok") is True
    expected = tmp_path / "MyFolder"
    assert expected.exists()
    assert opened["path"] == str(expected)


def test_retry_failed_items_resets_and_requeues(api, tmp_path, monkeypatch):
    started = {"n": 0}

    def fake_start(self_locked=None):
        started["n"] += 1

    # patch the bound method behavior by patching the class method used
    monkeypatch.setattr(web_api.Api, "_start_next_locked", lambda self: started.__setitem__("n", started["n"] + 1))

    item = web_api._Item(
        item_id=7,
        url="https://yt/PL",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        group_id="pl-7",
        playlist_folder="PL",
        status="completed_with_errors",
        status_text="Completed with errors",
        errors=["boom"],
        entries=[
            {"index": 1, "title": "A", "status": "done", "filepath": "/tmp/a.mp4", "error": None, "percent": 100.0, "speed": "", "eta": "", "thumb_path": ""},
            {"index": 2, "title": "B", "status": "failed", "filepath": "", "error": "boom", "percent": 10.0, "speed": "", "eta": "", "thumb_path": ""},
        ],
    )
    with api.lock:
        api.items.append(item)
        api._item_by_id[7] = item
        api._active_id = None

    res = api.retry_failed_items(7)
    assert res.get("ok") is True
    assert res.get("retried") == 1
    assert item.status == "queued"
    assert item.errors == []
    e2 = [e for e in item.entries if e["index"] == 2][0]
    assert e2["status"] == "queued"
    assert e2["error"] is None
    # done entry untouched
    e1 = [e for e in item.entries if e["index"] == 1][0]
    assert e1["status"] == "done"
    assert started["n"] == 1


def test_retry_failed_items_errors_when_active_or_none(api, tmp_path, monkeypatch):
    monkeypatch.setattr(web_api.Api, "_start_next_locked", lambda self: None)

    active = web_api._Item(
        item_id=8,
        url="https://yt/PL",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        status="downloading",
        entries=[{"index": 1, "status": "failed", "filepath": "", "error": "x"}],
    )
    nofail = web_api._Item(
        item_id=9,
        url="https://yt/PL",
        quality="1080",
        container="mp4",
        save_dir=tmp_path,
        mode="playlist",
        is_playlist=True,
        status="done",
        entries=[{"index": 1, "status": "done", "filepath": "/tmp/a.mp4", "error": None}],
    )
    with api.lock:
        for it in (active, nofail):
            api.items.append(it)
            api._item_by_id[it.item_id] = it
        api._active_id = 8

    r1 = api.retry_failed_items(8)
    assert "error" in r1
    with api.lock:
        api._active_id = None
    r2 = api.retry_failed_items(9)
    assert "error" in r2
    r3 = api.retry_failed_items(999)
    assert "error" in r3
