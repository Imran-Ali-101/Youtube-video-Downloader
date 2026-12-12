from __future__ import annotations

import io
import os
import sys
import platform
import stat
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app_paths import (
    DEFAULT_CONFIG,
    HISTORY_LIMIT,
    add_history,
    app_data_dir,
    bin_dir,
    child_env,
    clear_history,
    config_path,
    history_path,
    libs_dir,
    load_config,
    load_history,
    save_config,
    update_config,
)
from deps import (
    DENO_URL_TEMPLATE,
    FFMPEG_URLS,
    JS_RUNTIME_NAMES,
    YTDLP_URLS,
    DependencyReport,
    DepStatus,
    _extract_binaries,
    _extract_sdist,
    _extract_wheel,
    _host_platform_tag,
    _manylinux_arch,
    _pypi_wheel_url,
    _run_version,
    _select_wheel,
    check_dependencies,
    check_webview2,
    ffmpeg_linux_arch,
    ffmpeg_url,
    find_ffmpeg,
    find_js_runtime,
    install_ffmpeg,
    install_js_runtime,
    install_missing,
    install_webview_stack,
    install_ytdlp,
    is_frozen,
    js_runtime_url,
    webview_available,
    ytdlp_command,
    ytdlp_url,
)


# ---------------------------------------------------------------------------
# app_paths tests
# ---------------------------------------------------------------------------


def test_app_data_dir_creates_directory(tmp_path: Path) -> None:
    # Monkeypatch platform-specific env/home resolution by patching app_data_dir? 
    # The contract says "all path funcs must call app_data_dir() dynamically (tests monkeypatch app_paths.app_data_dir)".
    # So we test the other funcs via monkeypatching app_data_dir.
    # For app_data_dir itself, just verify it returns a Path and exists in a controlled env.
    with patch.dict(os.environ, {"XDG_DATA_HOME": str(tmp_path / "xdg")}, clear=False):
        with patch("platform.system", return_value="Linux"):
            p = app_data_dir()
            assert p.exists()
            assert p.name == "StreamGet"
            assert str(p).startswith(str(tmp_path / "xdg"))


def test_path_helpers_use_app_data_dir(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with patch("app_paths.app_data_dir", return_value=app_dir):
        assert config_path() == app_dir / "config.json"
        assert history_path() == app_dir / "history.json"
        b = bin_dir()
        assert b == app_dir / "bin"
        assert b.exists()


def test_load_config_defaults_and_merge(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with patch("app_paths.app_data_dir", return_value=app_dir):
        # missing file -> defaults
        cfg = load_config()
        assert cfg == DEFAULT_CONFIG
        assert cfg is not DEFAULT_CONFIG

        # save + load roundtrip
        save_config({"theme": "dark", "quality": "720"})
        cfg2 = load_config()
        assert cfg2["theme"] == "dark"
        assert cfg2["quality"] == "720"
        # defaults preserved for missing keys
        assert cfg2["container"] == DEFAULT_CONFIG["container"]
        assert cfg2["onboarded"] == DEFAULT_CONFIG["onboarded"]


def test_update_config_merges_and_persists(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with patch("app_paths.app_data_dir", return_value=app_dir):
        out = update_config(theme="light", onboarded=True)
        assert out["theme"] == "light"
        assert out["onboarded"] is True
        cfg = load_config()
        assert cfg["theme"] == "light"
        assert cfg["onboarded"] is True
        # original defaults still present
        assert cfg["quality"] == DEFAULT_CONFIG["quality"]


def test_load_config_handles_bad_json(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "config.json").write_text("{not json", encoding="utf-8")
    with patch("app_paths.app_data_dir", return_value=app_dir):
        cfg = load_config()
        assert cfg == DEFAULT_CONFIG


def test_history_roundtrip_newest_first_and_cap(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with patch("app_paths.app_data_dir", return_value=app_dir):
        assert load_history() == []  # missing file

        add_history({"url": "https://example.com/1", "title": "First"})
        add_history({"url": "https://example.com/2", "title": "Second"})
        history = load_history()
        assert [h["title"] for h in history] == ["Second", "First"]

        # cap
        for i in range(HISTORY_LIMIT + 5):
            add_history({"url": f"https://example.com/{i}", "title": f"Entry {i}"})
        history2 = load_history()
        assert len(history2) == HISTORY_LIMIT
        # newest entry should be the last inserted
        assert history2[0]["title"] == f"Entry {HISTORY_LIMIT + 4}"


def test_clear_history(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with patch("app_paths.app_data_dir", return_value=app_dir):
        add_history({"url": "https://example.com/1", "title": "First"})
        assert load_history() != []
        clear_history()
        assert load_history() == []


def test_load_history_handles_bad_json(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "history.json").write_text("not-json", encoding="utf-8")
    with patch("app_paths.app_data_dir", return_value=app_dir):
        assert load_history() == []


# ---------------------------------------------------------------------------
# deps tests
# ---------------------------------------------------------------------------


def test_is_frozen_bool() -> None:
    assert isinstance(is_frozen(), bool)


def test_find_ffmpeg_prefers_managed_bin(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    system = platform.system()
    exe = "ffmpeg.exe" if system == "Windows" else "ffmpeg"
    managed = app_dir / "bin" / exe
    managed.write_text("fake", encoding="utf-8")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        # even if shutil.which would find something else, managed bin wins
        with patch("deps.shutil.which", return_value="/usr/bin/ffmpeg"):
            found = find_ffmpeg()
    assert found == managed


def test_find_ffmpeg_falls_back_to_path(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.shutil.which", return_value="/usr/bin/ffmpeg"):
            with patch("deps.is_frozen", return_value=False):
                found = find_ffmpeg()
    assert found == Path("/usr/bin/ffmpeg")


def test_ytdlp_command_managed_bin_first(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    system = platform.system()
    exe = "yt-dlp.exe" if system == "Windows" else "yt-dlp"
    managed = app_dir / "bin" / exe
    managed.write_text("fake", encoding="utf-8")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.shutil.which", return_value="/usr/bin/yt-dlp"):
            cmd = ytdlp_command()
    assert cmd == [str(managed)]


def test_ytdlp_command_module_fallback(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.shutil.which", return_value=None):
            with patch("deps.is_frozen", return_value=False):
                with patch("deps.importlib.util.find_spec", return_value=object()):
                    cmd = ytdlp_command()
    assert cmd == [os.sys.executable, "-m", "yt_dlp"]


def test_ytdlp_command_none_when_missing(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.shutil.which", return_value=None):
            with patch("deps.is_frozen", return_value=False):
                with patch("deps.importlib.util.find_spec", return_value=None):
                    cmd = ytdlp_command()
    assert cmd is None


def test_check_dependencies_shape_and_never_raises(tmp_path: Path) -> None:
    # Make detection deterministic but exercise real code paths safely.
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.shutil.which", return_value=None):
            with patch("deps._run_version", return_value="fake-version"):
                report = check_dependencies()
    assert isinstance(report, DependencyReport)
    assert isinstance(report.python, DepStatus)
    assert isinstance(report.tkinter, DepStatus)
    assert isinstance(report.ffmpeg, DepStatus)
    assert isinstance(report.ytdlp, DepStatus)
    assert isinstance(report.webview, DepStatus)
    assert isinstance(report.js_runtime, DepStatus)
    assert report.python.found is True
    # ready is a bool property
    assert isinstance(report.ready, bool)


def test_check_dependencies_never_raises_on_probe_errors(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.find_ffmpeg", side_effect=RuntimeError("boom")):
            with patch("deps.ytdlp_command", side_effect=RuntimeError("boom2")):
                # should not raise
                report = check_dependencies()
    assert isinstance(report, DependencyReport)
    assert report.python.found is True
    assert report.ffmpeg.found is False
    assert report.ytdlp.found is False


def test_extract_binaries_zip_safety(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    archive = tmp_path / "ffmpeg.zip"

    with zipfile.ZipFile(archive, "w") as zf:
        # legitimate nested binary
        zf.writestr("ffmpeg-7.0/bin/ffmpeg.exe", b"fake-ffmpeg")
        zf.writestr("ffmpeg-7.0/bin/ffprobe.exe", b"fake-ffprobe")
        # traversal / disallowed
        zf.writestr("../../evil.exe", b"evil")
        zf.writestr("ffmpeg-7.0/bin/evil.exe", b"evil2")
        zf.writestr("README.txt", b"ignore")

    _extract_binaries(archive, dest)

    assert (dest / "ffmpeg.exe").exists()
    assert (dest / "ffmpeg.exe").read_bytes() == b"fake-ffmpeg"
    assert (dest / "ffprobe.exe").exists()
    # evil file must not be written outside dest
    assert not (tmp_path / "evil.exe").exists()
    assert not (dest / "evil.exe").exists()
    assert not (dest / "README.txt").exists()


def test_extract_binaries_tar_safety(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    dest.mkdir()
    archive = tmp_path / "ffmpeg.tar.xz"

    with tarfile.open(archive, "w:xz") as tf:
        # regular ffmpeg binary
        data = b"fake-ffmpeg-linux"
        info = tarfile.TarInfo(name="ffmpeg-7.0-amd64-static/ffmpeg")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

        # disallowed name
        bad = b"evil"
        info2 = tarfile.TarInfo(name="ffmpeg-7.0-amd64-static/evil")
        info2.size = len(bad)
        tf.addfile(info2, io.BytesIO(bad))

    _extract_binaries(archive, dest)
    assert (dest / "ffmpeg").exists()
    assert (dest / "ffmpeg").read_bytes() == b"fake-ffmpeg-linux"
    assert not (dest / "evil").exists()


def test_url_constants() -> None:
    assert "Windows" in YTDLP_URLS
    assert "Linux" in YTDLP_URLS
    assert YTDLP_URLS["Windows"].startswith("https://")
    assert YTDLP_URLS["Linux"].startswith("https://")

    assert "Windows" in FFMPEG_URLS
    assert "Linux" in FFMPEG_URLS
    assert FFMPEG_URLS["Windows"].startswith("https://")
    assert FFMPEG_URLS["Linux"].startswith("https://")


def test_ffmpeg_linux_url_arch_mapping() -> None:
    base = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-{}-static.tar.xz"

    assert ffmpeg_linux_arch("x86_64") == "amd64"
    assert ffmpeg_linux_arch("amd64") == "amd64"
    assert ffmpeg_linux_arch("aarch64") == "arm64"
    assert ffmpeg_linux_arch("arm64") == "arm64"
    assert ffmpeg_linux_arch("armv7l") == "armhf"
    assert ffmpeg_linux_arch("armv6l") == "armhf"
    assert ffmpeg_linux_arch("armhf") == "armhf"
    # Unknown architectures fall back to amd64.
    assert ffmpeg_linux_arch("mips64") == "amd64"
    assert ffmpeg_linux_arch(None) == ffmpeg_linux_arch(platform.machine())

    assert ffmpeg_url("Linux", "x86_64") == base.format("amd64")
    assert ffmpeg_url("Linux", "aarch64") == base.format("arm64")
    assert ffmpeg_url("Linux", "armv7l") == base.format("armhf")
    assert ffmpeg_url("Linux", "riscv64") == base.format("amd64")

    # platform.machine() is used when no machine is passed.
    with patch("deps.platform.machine", return_value="aarch64"):
        assert ffmpeg_url("Linux") == base.format("arm64")

    # Windows URL is unchanged.
    assert ffmpeg_url("Windows") == FFMPEG_URLS["Windows"]
    assert ffmpeg_url("Plan9") is None


def test_install_ffmpeg_uses_arch_specific_url(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    seen: dict[str, str] = {}

    def fake_download(url, dest_tmp, on_progress=None, cancel=None) -> None:
        seen["url"] = url
        dest_tmp.write_bytes(b"fake archive")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.platform.machine", return_value="aarch64"):
                with patch("deps._download", side_effect=fake_download):
                    with patch("deps._extract_binaries", return_value=None):
                        with patch("deps._run_version", return_value="ffmpeg version 7.0"):
                            install_ffmpeg()

    assert seen["url"].endswith("ffmpeg-release-arm64-static.tar.xz")


def test_install_ytdlp_unsupported_platform_raises(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Plan9"):
            with pytest.raises(RuntimeError, match="Unsupported platform"):
                install_ytdlp()


def test_install_ffmpeg_unsupported_platform_raises(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Plan9"):
            with pytest.raises(RuntimeError, match="Unsupported platform"):
                install_ffmpeg()


def test_install_missing_installs_only_missing(tmp_path: Path) -> None:
    # No real downloads: patch install_ytdlp/install_ffmpeg
    report = DependencyReport(
        python=DepStatus("python", True),
        tkinter=DepStatus("tkinter", True),
        ffmpeg=DepStatus("ffmpeg", False),
        ytdlp=DepStatus("yt-dlp", True),
    )
    calls: list[str] = []
    with patch("deps.install_ytdlp", side_effect=lambda *a, **k: calls.append("ytdlp")):
        with patch("deps.install_ffmpeg", side_effect=lambda *a, **k: calls.append("ffmpeg")):
            install_missing(report)
    assert calls == ["ffmpeg"]


def test__run_version_passes_no_window_kwargs() -> None:
    captured: dict = {}

    class R:
        returncode = 0
        stdout = "v1\n"

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return R()

    with patch("deps.subprocess_no_window", return_value={"creationflags": 134217728}):
        with patch("deps.subprocess.run", side_effect=fake_run):
            out = _run_version(["x"])
    assert out == "v1"
    assert captured["creationflags"] == 134217728


# ---------------------------------------------------------------------------
# app_paths additions
# ---------------------------------------------------------------------------


def test_libs_dir_and_child_env(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    with patch("app_paths.app_data_dir", return_value=app_dir):
        ld = libs_dir()
        assert ld == app_dir / "libs"
        assert ld.exists()
    env = child_env()
    assert env.get("PYTHONUNBUFFERED") == "1"
    # inherits PATH
    assert env.get("PATH") == os.environ.get("PATH")
    # is a copy
    env["__TEST__"] = "x"
    assert "__TEST__" not in os.environ


# ---------------------------------------------------------------------------
# webview helpers
# ---------------------------------------------------------------------------


def test_select_wheel() -> None:
    # cp311 win exact picks
    names = [
        "pkg-1.0-cp311-cp311-win_amd64.whl",
        "pkg-1.0-cp312-cp312-win_amd64.whl",
        "pkg-1.0-py3-none-any.whl",
    ]
    assert _select_wheel(names, python_tag="311", platform_tag="win_amd64") == "pkg-1.0-cp311-cp311-win_amd64.whl"

    # abi3 fallback win
    names2 = [
        "pkg-1.0-cp39-abi3-win_amd64.whl",
        "pkg-1.0-py3-none-any.whl",
    ]
    assert _select_wheel(names2, python_tag="311", platform_tag="win_amd64") == "pkg-1.0-cp39-abi3-win_amd64.whl"

    # py3-none-any fallback
    names3 = ["pkg-1.0-py3-none-any.whl", "pkg-1.0-py2.py3-none-any.whl"]
    assert _select_wheel(names3, python_tag="311", platform_tag="win_amd64") == "pkg-1.0-py3-none-any.whl"

    # linux manylinux abi3
    names4 = [
        "pkg-1.0-cp37-abi3-manylinux_2_17_x86_64.whl",
        "pkg-1.0-py3-none-any.whl",
    ]
    assert _select_wheel(names4, python_tag="311", platform_tag="manylinux_2_17_x86_64") == "pkg-1.0-cp37-abi3-manylinux_2_17_x86_64.whl"

    # returns None when only incompatible cp312 win on cp311 request
    names5 = ["pkg-1.0-cp312-cp312-win_amd64.whl"]
    assert _select_wheel(names5, python_tag="311", platform_tag="win_amd64") is None

    # pythonnet multi-tag wheel (real-world shape): py3-none-any platform? no - pythonnet uses cp311+ tags
    names6 = [
        "pythonnet-3.2.1-cp311.cp312.cp313.cp314.cp315-none-any.whl",
        "pythonnet-3.2.1-py3-none-any.whl",
    ]
    assert _select_wheel(names6, python_tag="311", platform_tag="win_amd64") == "pythonnet-3.2.1-cp311.cp312.cp313.cp314.cp315-none-any.whl"

    # exact cp311 platform wheel preferred over py3-none-any when both present
    names7 = [
        "pkg-1.0-py3-none-any.whl",
        "pkg-1.0-cp311-cp311-win_amd64.whl",
    ]
    assert _select_wheel(names7, python_tag="311", platform_tag="win_amd64") == "pkg-1.0-cp311-cp311-win_amd64.whl"

    # cp312-only wheel is not ok for 311
    names8 = ["pkg-1.0-cp312-cp312-win_amd64.whl"]
    assert _select_wheel(names8, python_tag="311", platform_tag="win_amd64") is None

    # abi3 win wheel accepted for 311 (cp37-abi3)
    names9 = ["pkg-1.0-cp37-abi3-win_amd64.whl"]
    assert _select_wheel(names9, python_tag="311", platform_tag="win_amd64") == "pkg-1.0-cp37-abi3-win_amd64.whl"

    # manylinux_2_28_x86_64 is NOT accepted when the host is manylinux_2_17_x86_64
    # (the wheel requires glibc 2.28, the host only guarantees 2.17).
    names10 = ["pkg-1.0-cp311-cp311-manylinux_2_28_x86_64.whl"]
    assert _select_wheel(names10, python_tag="311", platform_tag="manylinux_2_17_x86_64") is None

    # ...so the compatible 2_17 wheel is chosen when both are offered.
    names11 = [
        "pkg-1.0-cp311-cp311-manylinux_2_28_x86_64.whl",
        "pkg-1.0-cp311-cp311-manylinux_2_17_x86_64.whl",
    ]
    assert (
        _select_wheel(names11, python_tag="311", platform_tag="manylinux_2_17_x86_64")
        == "pkg-1.0-cp311-cp311-manylinux_2_17_x86_64.whl"
    )

    # An older glibc requirement is fine on a newer host.
    names12 = ["pkg-1.0-cp311-cp311-manylinux_2_17_x86_64.whl"]
    assert (
        _select_wheel(names12, python_tag="311", platform_tag="manylinux_2_28_x86_64")
        == "pkg-1.0-cp311-cp311-manylinux_2_17_x86_64.whl"
    )


def test_manylinux_arch_mapping() -> None:
    assert _manylinux_arch("x86_64") == "x86_64"
    assert _manylinux_arch("amd64") == "x86_64"
    assert _manylinux_arch("aarch64") == "aarch64"
    assert _manylinux_arch("arm64") == "aarch64"
    assert _manylinux_arch("armv7l") == "armv7l"
    # Unknown architectures fall back to x86_64.
    assert _manylinux_arch("mips64") == "x86_64"

    assert _host_platform_tag(windows=True) == "win_amd64"
    with patch("deps.platform.machine", return_value="aarch64"):
        with patch("deps.sys.platform", "linux"):
            assert _host_platform_tag() == "manylinux_2_17_aarch64"
    with patch("deps.platform.machine", return_value="armv7l"):
        with patch("deps.sys.platform", "linux"):
            assert _host_platform_tag() == "manylinux_2_17_armv7l"


def test_select_wheel_arch_matching() -> None:
    aarch64 = ["pkg-1.0-cp311-cp311-manylinux_2_17_aarch64.whl"]
    assert _select_wheel(aarch64, python_tag="311", platform_tag="manylinux_2_17_aarch64") == aarch64[0]

    # x86_64 wheels must not be selected on an aarch64 host.
    x86 = ["pkg-1.0-cp311-cp311-manylinux_2_17_x86_64.whl"]
    assert _select_wheel(x86, python_tag="311", platform_tag="manylinux_2_17_aarch64") is None

    armv7 = ["pkg-1.0-cp311-cp311-manylinux_2_17_armv7l.whl"]
    assert _select_wheel(armv7, python_tag="311", platform_tag="manylinux_2_17_armv7l") == armv7[0]

    # Exact tag and "any" still work for non-manylinux platforms.
    assert _select_wheel(["pkg-1.0-cp311-cp311-win_amd64.whl"], python_tag="311", platform_tag="win_amd64") == "pkg-1.0-cp311-cp311-win_amd64.whl"
    assert _select_wheel(["pkg-1.0-py3-none-any.whl"], python_tag="311", platform_tag="manylinux_2_17_aarch64") == "pkg-1.0-py3-none-any.whl"

    # Legacy manylinux2014 (glibc 2.17) remains accepted on a 2_17 host.
    legacy = ["pkg-1.0-cp311-cp311-manylinux2014_aarch64.whl"]
    assert _select_wheel(legacy, python_tag="311", platform_tag="manylinux_2_17_aarch64") == legacy[0]


def test_extract_wheel_safety(tmp_path: Path) -> None:
    dest = tmp_path / "libs"
    dest.mkdir()
    wheel = tmp_path / "fake.whl"
    with zipfile.ZipFile(wheel, "w") as zf:
        zf.writestr("webview/__init__.py", "# fake webview\n")
        zf.writestr("webview/util.py", "x=1\n")
        # traversal
        zf.writestr("../evil.py", "evil=1\n")
        zf.writestr("sub/../../evil2.py", "evil=2\n")
        # absolute-like
        zf.writestr("/abs.py", "abs=1\n")

    _extract_wheel(wheel, dest)

    assert (dest / "webview" / "__init__.py").exists()
    assert (dest / "webview" / "util.py").exists()
    # nothing outside dest
    assert not (tmp_path / "evil.py").exists()
    assert not (tmp_path / "evil2.py").exists()
    assert not (dest / "abs.py").exists()


def test_extract_sdist_strips_prefix_and_skips_metadata(tmp_path: Path) -> None:
    dest = tmp_path / "libs"
    dest.mkdir()
    sdist = tmp_path / "proxy_tools-0.1.0.tar.gz"

    with tarfile.open(sdist, "w:gz") as tf:
        def add(name: str, content: bytes) -> None:
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))

        add("proxy_tools-0.1.0/setup.py", b"from setuptools import setup\nsetup()\n")
        add("proxy_tools-0.1.0/PKG-INFO", b"meta\n")
        add("proxy_tools-0.1.0/README.rst", b"readme\n")
        add("proxy_tools-0.1.0/proxy_tools/__init__.py", b"# proxy tools\n")
        add("proxy_tools-0.1.0/proxy_tools/core.py", b"VALUE=1\n")
        add("proxy_tools-0.1.0/proxy_tools.egg-info/PKG-INFO", b"egg\n")
        # traversal attempt
        evil = b"evil=1\n"
        info = tarfile.TarInfo(name="../evil.py")
        info.size = len(evil)
        tf.addfile(info, io.BytesIO(evil))

    _extract_sdist(sdist, dest)

    assert (dest / "proxy_tools" / "__init__.py").exists()
    assert (dest / "proxy_tools" / "core.py").read_bytes() == b"VALUE=1\n"
    # metadata stripped
    assert not (dest / "setup.py").exists()
    assert not (dest / "PKG-INFO").exists()
    assert not (dest / "README.rst").exists()
    assert not (dest / "proxy_tools.egg-info").exists()
    # traversal blocked
    assert not (tmp_path / "evil.py").exists()


def test_install_webview_stack_with_patches(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    (app_dir / "libs").mkdir(parents=True)

    # build a fake wheel containing a webview package
    def make_fake_wheel(path: Path) -> None:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("webview/__init__.py", "__version__='0.0.test'\n")
            zf.writestr("webview/util.py", "def ok():\n    return True\n")
            zf.writestr("proxy_tools/__init__.py", "# proxy\n")
            zf.writestr("fakepkg-0.0.0.dist-info/METADATA", "Name: fake\n")

    def fake_download(url: str, dest_tmp: Path, on_progress=None, cancel=None) -> None:
        make_fake_wheel(dest_tmp)

    def fake_pypi_wheel_url(package: str, *, python_tag: str, platform_tag: str) -> str:
        return f"https://example.invalid/{package}-0.0.0-py3-none-any.whl"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps._pypi_wheel_url", side_effect=fake_pypi_wheel_url):
            with patch("deps._download", side_effect=fake_download):
                # ensure our fake import is fresh
                for mod_name in list(sys.modules.keys()):
                    if mod_name == "webview" or mod_name.startswith("webview."):
                        del sys.modules[mod_name]
                result = install_webview_stack()

    assert result == app_dir / "libs"
    assert (app_dir / "libs" / "webview" / "__init__.py").exists()
    # import should work from libs
    if str(app_dir / "libs") not in sys.path:
        sys.path.insert(0, str(app_dir / "libs"))
    import importlib
    importlib.invalidate_caches()
    for mod_name in list(sys.modules.keys()):
        if mod_name == "webview" or mod_name.startswith("webview."):
            del sys.modules[mod_name]
    import webview  # noqa
    assert hasattr(webview, "__version__")


def test_install_webview_stack_sdist_fallback_and_skip_markers(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    (app_dir / "libs").mkdir(parents=True)

    def make_fake_webview_wheel(path: Path) -> None:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("webview/__init__.py", "__version__='0.0.test'\n")
            zf.writestr("webview/util.py", "def ok():\n    return True\n")

    def make_fake_proxy_sdist(path: Path) -> None:
        with tarfile.open(path, "w:gz") as tf:
            def add(name: str, content: bytes) -> None:
                info = tarfile.TarInfo(name=name)
                info.size = len(content)
                tf.addfile(info, io.BytesIO(content))
            add("proxy_tools-0.1.0/setup.py", b"from setuptools import setup\nsetup()\n")
            add("proxy_tools-0.1.0/PKG-INFO", b"meta\n")
            add("proxy_tools-0.1.0/proxy_tools/__init__.py", b"__version__='0.1.0'\n")
            add("proxy_tools-0.1.0/proxy_tools.egg-info/PKG-INFO", b"egg\n")

    def fake_download(url: str, dest_tmp: Path, on_progress=None, cancel=None) -> None:
        name = os.path.basename(url.split("?")[0]).lower()
        if name.endswith(".whl"):
            make_fake_webview_wheel(dest_tmp)
        elif name.endswith(".tar.gz"):
            make_fake_proxy_sdist(dest_tmp)
        else:
            raise AssertionError(f"unexpected download url: {url}")

    def fake_pypi_wheel_url(package: str, *, python_tag: str, platform_tag: str) -> str:
        if package == "proxy_tools":
            return "https://example.invalid/proxy_tools-0.1.0.tar.gz"
        return f"https://example.invalid/{package}-0.0.0-py3-none-any.whl"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps._pypi_wheel_url", side_effect=fake_pypi_wheel_url):
            with patch("deps._download", side_effect=fake_download):
                for mod_name in list(sys.modules.keys()):
                    if mod_name == "webview" or mod_name.startswith("webview."):
                        del sys.modules[mod_name]
                result = install_webview_stack()

        assert result == app_dir / "libs"
        assert (app_dir / "libs" / "webview" / "__init__.py").exists()
        assert (app_dir / "libs" / "proxy_tools" / "__init__.py").exists()
        assert (app_dir / "libs" / ".installed-pywebview").exists()
        assert (app_dir / "libs" / ".installed-proxy_tools").exists()
        # metadata should not be dumped at libs root
        assert not (app_dir / "libs" / "setup.py").exists()

        # second call should skip downloads entirely
        def fail_download(*a, **k):
            raise AssertionError("download should not be called when markers exist")

        with patch("deps._pypi_wheel_url", side_effect=AssertionError("resolver should not be called")):
            with patch("deps._download", side_effect=fail_download):
                result2 = install_webview_stack()
        assert result2 == app_dir / "libs"


def test_install_webview_stack_verification_failure_writes_no_markers(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    libs = app_dir / "libs"
    libs.mkdir(parents=True)
    resolved: list[str] = []

    def make_fake_wheel(path: Path) -> None:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("webview/__init__.py", "__version__='0.0.test'\n")

    def fake_download(url: str, dest_tmp: Path, on_progress=None, cancel=None) -> None:
        make_fake_wheel(dest_tmp)

    def fake_pypi_wheel_url(package: str, *, python_tag: str, platform_tag: str) -> str:
        resolved.append(package)
        return f"https://example.invalid/{package}-0.0.0-py3-none-any.whl"

    try:
        # Pin to Linux so the package list is deterministic (Windows adds
        # pythonnet/clr_loader/cffi/pycparser) and the assertion stays stable.
        with patch("deps.sys.platform", "linux"):
            with patch("app_paths.app_data_dir", return_value=app_dir):
                # Verification (import webview) fails: no marker may be written.
                with patch("deps._pypi_wheel_url", side_effect=fake_pypi_wheel_url):
                    with patch("deps._download", side_effect=fake_download):
                        with patch("deps._import_webview", side_effect=RuntimeError("boom")):
                            with pytest.raises(RuntimeError, match="could not be imported"):
                                install_webview_stack()

                assert not list(libs.glob(".installed-*"))

                # A retry must download again (no stale marker), then write markers
                # only after verification succeeds.
                with patch("deps._pypi_wheel_url", side_effect=fake_pypi_wheel_url):
                    with patch("deps._download", side_effect=fake_download):
                        with patch("deps._import_webview", return_value=object()):
                            install_webview_stack()

                assert (libs / ".installed-pywebview").exists()
                # Four packages, downloaded once in the failing call and once in the retry.
                assert resolved == [
                    "pywebview",
                    "bottle",
                    "proxy_tools",
                    "typing_extensions",
                    "pywebview",
                    "bottle",
                    "proxy_tools",
                    "typing_extensions",
                ]
    finally:
        try:
            sys.path.remove(str(libs))
        except ValueError:
            pass


def test_check_webview2_non_windows() -> None:
    with patch("deps.sys.platform", "linux"):
        assert check_webview2() is None


def test_check_webview2_detects_per_user_localappdata_install(tmp_path: Path) -> None:
    local = tmp_path / "Local"
    version_dir = local / "Microsoft" / "EdgeWebView" / "Application" / "120.0.0.0"
    version_dir.mkdir(parents=True)
    (version_dir / "msedgewebview2.exe").write_bytes(b"fake")

    env = {
        "LOCALAPPDATA": str(local),
        "ProgramFiles": str(tmp_path / "pf"),
        "ProgramFiles(x86)": str(tmp_path / "pf86"),
    }
    with patch("deps.sys.platform", "win32"):
        with patch.dict(os.environ, env, clear=False):
            # winreg is unavailable on non-Windows test hosts; force the registry
            # branch to be skipped so only the directory candidates are exercised.
            with patch.dict(sys.modules, {"winreg": None}):
                assert check_webview2() is True

        # Empty LOCALAPPDATA tree -> not found.
        empty = tmp_path / "empty-local"
        empty.mkdir()
        env_empty = dict(env, LOCALAPPDATA=str(empty))
        with patch.dict(os.environ, env_empty, clear=False):
            with patch.dict(sys.modules, {"winreg": None}):
                assert check_webview2() is False


def test_check_webview2_checks_hkcu_registry(tmp_path: Path) -> None:
    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    opened: list[tuple[int, str]] = []

    class FakeWinreg:
        HKEY_LOCAL_MACHINE = 1
        HKEY_CURRENT_USER = 2

        def OpenKey(self, root, path):
            opened.append((root, path))
            if root == self.HKEY_CURRENT_USER and "EdgeUpdate" in path:
                return FakeKey()
            raise FileNotFoundError(path)

        def QueryValueEx(self, key, name):
            return ("120.0.0.0", 1)

    local = tmp_path / "empty-local"
    local.mkdir()
    env = {
        "LOCALAPPDATA": str(local),
        "ProgramFiles": str(tmp_path / "pf"),
        "ProgramFiles(x86)": str(tmp_path / "pf86"),
    }
    with patch("deps.sys.platform", "win32"):
        with patch.dict(os.environ, env, clear=False):
            with patch.dict(sys.modules, {"winreg": FakeWinreg()}):
                assert check_webview2() is True

    hkcu_checks = [
        (root, path)
        for root, path in opened
        if root == FakeWinreg.HKEY_CURRENT_USER and "EdgeUpdate" in path
    ]
    assert hkcu_checks
def test_install_webview_stack_package_sets_linux_and_windows(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    (app_dir / "libs").mkdir(parents=True)

    def make_fake_webview_wheel(path: Path) -> None:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("webview/__init__.py", "__version__='0.0.test'\n")
            zf.writestr("webview/util.py", "def ok():\n    return True\n")

    def fake_download(url: str, dest_tmp: Path, on_progress=None, cancel=None) -> None:
        # every artifact can be a wheel containing webview; import only needs webview
        make_fake_webview_wheel(dest_tmp)

    requested: list[str] = []

    def fake_pypi_wheel_url(package: str, *, python_tag: str, platform_tag: str) -> str:
        requested.append(package)
        return f"https://example.invalid/{package}-0.0.0-py3-none-any.whl"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        # Linux package set
        with patch("deps.sys.platform", "linux"):
            with patch("deps._pypi_wheel_url", side_effect=fake_pypi_wheel_url):
                with patch("deps._download", side_effect=fake_download):
                    for mod_name in list(sys.modules.keys()):
                        if mod_name == "webview" or mod_name.startswith("webview."):
                            del sys.modules[mod_name]
                    install_webview_stack()
    assert requested == ["pywebview", "bottle", "proxy_tools", "typing_extensions"]

    # Windows package set (fresh app dir)
    requested2: list[str] = []
    app_dir2 = tmp_path / "app2"
    (app_dir2 / "bin").mkdir(parents=True)
    (app_dir2 / "libs").mkdir(parents=True)

    def fake_pypi_wheel_url2(package: str, *, python_tag: str, platform_tag: str) -> str:
        requested2.append(package)
        return f"https://example.invalid/{package}-0.0.0-py3-none-any.whl"

    with patch("app_paths.app_data_dir", return_value=app_dir2):
        with patch("deps.sys.platform", "win32"):
            with patch("deps._pypi_wheel_url", side_effect=fake_pypi_wheel_url2):
                with patch("deps._download", side_effect=fake_download):
                    for mod_name in list(sys.modules.keys()):
                        if mod_name == "webview" or mod_name.startswith("webview."):
                            del sys.modules[mod_name]
                    install_webview_stack()
    assert requested2 == [
        "pywebview",
        "bottle",
        "proxy_tools",
        "typing_extensions",
        "pythonnet",
        "clr_loader",
        "cffi",
        "pycparser",
    ]



def test_check_dependencies_requires_successful_version_probe(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    fake_ffmpeg = tmp_path / "bin" / "ffmpeg"
    fake_ffmpeg.parent.mkdir(parents=True, exist_ok=True)
    fake_ffmpeg.write_text("fake", encoding="utf-8")
    fake_ytdlp = tmp_path / "bin" / "yt-dlp"
    fake_ytdlp.write_text("fake", encoding="utf-8")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        # Both binaries exist but version probe fails (e.g. dead shebang / missing interpreter).
        with patch("deps.find_ffmpeg", return_value=fake_ffmpeg):
            with patch("deps.ytdlp_command", return_value=[str(fake_ytdlp)]):
                with patch("deps._run_version", return_value=None):
                    report = check_dependencies()

    assert report.ffmpeg.found is False
    assert report.ffmpeg.path == str(fake_ffmpeg)
    assert report.ffmpeg.version is None
    assert "could not be run" in report.ffmpeg.detail
    assert str(fake_ffmpeg) in report.ffmpeg.detail

    assert report.ytdlp.found is False
    assert report.ytdlp.path == str(fake_ytdlp)
    assert report.ytdlp.version is None
    assert "could not be run" in report.ytdlp.detail
    assert str(fake_ytdlp) in report.ytdlp.detail

    # ready must not be true when probes fail
    assert report.ready is False


def test_check_dependencies_found_when_version_probe_succeeds(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    fake_ffmpeg = tmp_path / "bin" / "ffmpeg"
    fake_ffmpeg.parent.mkdir(parents=True, exist_ok=True)
    fake_ffmpeg.write_text("fake", encoding="utf-8")
    fake_ytdlp = tmp_path / "bin" / "yt-dlp"
    fake_ytdlp.write_text("fake", encoding="utf-8")

    def fake_version(cmd, timeout=5.0):
        if "ffmpeg" in str(cmd[0]).lower():
            return "ffmpeg version 6.0"
        return "2026.01.01"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.find_ffmpeg", return_value=fake_ffmpeg):
            with patch("deps.ytdlp_command", return_value=[str(fake_ytdlp)]):
                with patch("deps._run_version", side_effect=fake_version):
                    with patch("deps.webview_available", return_value=True):
                        report = check_dependencies()

    assert report.ffmpeg.found is True
    assert report.ffmpeg.version == "ffmpeg version 6.0"
    assert report.ytdlp.found is True
    assert report.ytdlp.version == "2026.01.01"


def test_download_reports_progress_every_1_percent(tmp_path: Path, monkeypatch) -> None:
    from deps import PROGRESS_STEP, _download
    import urllib.request

    assert PROGRESS_STEP == 1

    total = 1000
    chunks = [b"x" * 10 for _ in range(100)]  # 100 chunks * 10 bytes = 1000
    it = iter(chunks)

    class FakeResponse:
        headers = {"Content-Length": str(total)}

        def read(self, n=-1):
            try:
                return next(it)
            except StopIteration:
                return b""

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(req, timeout=30):
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    calls: list[tuple[int | None, str]] = []

    def on_progress(percent, msg):
        calls.append((percent, msg))

    dest = tmp_path / "out.bin"
    _download("https://example.com/file.bin", dest, on_progress=on_progress)

    assert dest.read_bytes() == b"x" * total

    # First call is the "Starting download" marker.
    assert calls[0][0] is None
    assert "Starting download" in calls[0][1]

    progress_calls = [(p, m) for p, m in calls[1:-1]]
    percents = [p for p, _m in progress_calls]

    # Every 1% step should be reported (no 10-step gaps).
    assert percents == list(range(1, 101))
    for prev, cur in zip(percents, percents[1:]):
        assert cur - prev == 1

    # Final call is the completion line.
    assert calls[-1][0] == 100
    assert calls[-1][1].startswith("Download complete:")


# ---------------------------------------------------------------------------
# yt-dlp asset resolution
# ---------------------------------------------------------------------------


def test_ytdlp_url_linux_arch_mapping() -> None:
    x86_64_url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux"
    aarch64_url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux_aarch64"

    assert YTDLP_URLS["Linux"] == x86_64_url
    assert ytdlp_url("Linux", "x86_64") == x86_64_url
    assert ytdlp_url("Linux", "amd64") == x86_64_url
    assert ytdlp_url("Linux", "i686") == x86_64_url
    assert ytdlp_url("Linux", "aarch64") == aarch64_url
    assert ytdlp_url("Linux", "arm64") == aarch64_url
    # platform.machine() casing varies between platforms
    assert ytdlp_url("Linux", "AARCH64") == aarch64_url

    # platform.machine() is used when no machine is passed.
    with patch("deps.platform.machine", return_value="aarch64"):
        assert ytdlp_url("Linux") == aarch64_url
    with patch("deps.platform.machine", return_value="x86_64"):
        assert ytdlp_url("Linux") == x86_64_url

    # Other platforms keep their existing assets.
    assert ytdlp_url("Windows") == YTDLP_URLS["Windows"]
    assert ytdlp_url("Windows").endswith("yt-dlp.exe")
    assert ytdlp_url("Darwin") == YTDLP_URLS["Darwin"]
    assert ytdlp_url("Plan9") is None

    # platform.system() is used when no system is passed.
    with patch("deps.platform.system", return_value="Plan9"):
        assert ytdlp_url() is None


def test_install_ytdlp_uses_aarch64_asset_on_aarch64(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    seen: dict[str, str] = {}

    def fake_download(url, dest_tmp, on_progress=None, cancel=None) -> None:
        seen["url"] = url
        dest_tmp.write_bytes(b"fake binary")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.platform.machine", return_value="aarch64"):
                with patch("deps._download", side_effect=fake_download):
                    with patch("deps._run_version", return_value="2026.01.01"):
                        target = install_ytdlp()

    assert seen["url"] == (
        "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux_aarch64"
    )
    # Managed file name stays extension-less on Linux (ytdlp_command() relies on it).
    assert target == app_dir / "bin" / "yt-dlp"
    assert target.exists()


# ---------------------------------------------------------------------------
# JavaScript runtime detection
# ---------------------------------------------------------------------------


def test_js_runtime_names_preference_order() -> None:
    assert JS_RUNTIME_NAMES == ("deno", "node", "bun", "qjs")


def test_find_js_runtime_managed_bin_wins_over_path(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    managed = app_dir / "bin" / "node"
    managed.write_text("fake", encoding="utf-8")

    def fake_which(name: str) -> str | None:
        # Only node exists on PATH, and the managed copy must still be preferred.
        return "/usr/bin/node" if name == "node" else None

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.shutil.which", side_effect=fake_which):
                found = find_js_runtime()

    assert found == f"node:{os.path.abspath(str(managed))}"


def test_find_js_runtime_prefers_deno_over_node(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)

    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.shutil.which", side_effect=fake_which):
                found = find_js_runtime()

    assert found == f"deno:{os.path.abspath('/usr/bin/deno')}"


def test_find_js_runtime_path_fallback(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)

    def fake_which(name: str) -> str | None:
        return "/opt/nodejs/bin/node" if name == "node" else None

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.shutil.which", side_effect=fake_which):
                found = find_js_runtime()

    assert found == f"node:{os.path.abspath('/opt/nodejs/bin/node')}"


def test_find_js_runtime_none_when_missing(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.shutil.which", return_value=None):
                assert find_js_runtime() is None


def test_find_js_runtime_result_shape(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.shutil.which", return_value="node"):
                found = find_js_runtime()

    assert found is not None
    name, _, path = found.partition(":")
    assert name in JS_RUNTIME_NAMES
    assert os.path.isabs(path)


def test_find_js_runtime_uses_exe_suffix_on_windows(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    managed = app_dir / "bin" / "deno.exe"
    managed.write_text("fake", encoding="utf-8")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Windows"):
            with patch("deps.shutil.which", return_value=None):
                found = find_js_runtime()

    assert found == f"deno:{os.path.abspath(str(managed))}"


def test_find_js_runtime_never_raises(tmp_path: Path) -> None:
    with patch("app_paths.app_data_dir", side_effect=RuntimeError("no app dir")):
        with patch("deps.platform.system", side_effect=RuntimeError("boom")):
            with patch("deps.shutil.which", side_effect=RuntimeError("boom2")):
                assert find_js_runtime() is None


# ---------------------------------------------------------------------------
# Deno download URL and managed installation
# ---------------------------------------------------------------------------


def test_js_runtime_url_assets() -> None:
    def url(asset: str) -> str:
        return DENO_URL_TEMPLATE.format(asset=asset)

    # Windows
    assert js_runtime_url("Windows", "x86_64") == url("deno-x86_64-pc-windows-msvc.zip")
    assert js_runtime_url("Windows", "amd64") == url("deno-x86_64-pc-windows-msvc.zip")
    assert js_runtime_url("Windows", "AMD64") == url("deno-x86_64-pc-windows-msvc.zip")
    assert js_runtime_url("Windows", "aarch64") == url("deno-aarch64-pc-windows-msvc.zip")
    assert js_runtime_url("Windows", "arm64") == url("deno-aarch64-pc-windows-msvc.zip")
    assert js_runtime_url("Windows", "ARM64") == url("deno-aarch64-pc-windows-msvc.zip")

    # Linux
    assert js_runtime_url("Linux", "x86_64") == url("deno-x86_64-unknown-linux-gnu.zip")
    assert js_runtime_url("Linux", "amd64") == url("deno-x86_64-unknown-linux-gnu.zip")
    assert js_runtime_url("Linux", "riscv64") == url("deno-x86_64-unknown-linux-gnu.zip")
    assert js_runtime_url("Linux", "aarch64") == url("deno-aarch64-unknown-linux-gnu.zip")
    assert js_runtime_url("Linux", "arm64") == url("deno-aarch64-unknown-linux-gnu.zip")
    assert js_runtime_url("Linux", "AARCH64") == url("deno-aarch64-unknown-linux-gnu.zip")

    # Unsupported systems
    assert js_runtime_url("Darwin", "x86_64") is None
    assert js_runtime_url("Plan9") is None

    # Defaults come from platform.system() / platform.machine().
    with patch("deps.platform.machine", return_value="aarch64"):
        assert js_runtime_url("Linux") == url("deno-aarch64-unknown-linux-gnu.zip")
        assert js_runtime_url("Windows") == url("deno-aarch64-pc-windows-msvc.zip")
    with patch("deps.platform.system", return_value="Linux"):
        with patch("deps.platform.machine", return_value="x86_64"):
            assert js_runtime_url() == url("deno-x86_64-unknown-linux-gnu.zip")
    with patch("deps.platform.system", return_value="Darwin"):
        assert js_runtime_url() is None


def test_install_js_runtime_already_installed_fast_path(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    target = app_dir / "bin" / "deno"
    target.write_bytes(b"fake-deno")

    def fail_download(*args, **kwargs):
        raise AssertionError("download should not be called when deno is already installed")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps._run_version", return_value="deno 2.0.0"):
                with patch("deps._download", side_effect=fail_download):
                    result = install_js_runtime()

    assert result == target
    assert result.read_bytes() == b"fake-deno"


def test_install_js_runtime_fresh_install(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    bindir = app_dir / "bin"
    bindir.mkdir(parents=True)
    seen: dict[str, str] = {}
    progress: list[tuple[int | None, str]] = []

    def fake_download(url, dest_tmp, on_progress=None, cancel=None) -> None:
        seen["url"] = url
        with zipfile.ZipFile(dest_tmp, "w") as zf:
            zf.writestr("deno", b"fake-deno")
            zf.writestr("../evil", b"evil")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.platform.machine", return_value="x86_64"):
                with patch("deps._download", side_effect=fake_download):
                    with patch("deps._run_version", return_value="deno 2.0.0"):
                        result = install_js_runtime(
                            on_progress=lambda pct, msg: progress.append((pct, msg))
                        )

    assert seen["url"] == DENO_URL_TEMPLATE.format(
        asset="deno-x86_64-unknown-linux-gnu.zip"
    )
    assert result == bindir / "deno"
    assert result.read_bytes() == b"fake-deno"
    # Traversal member must not be written outside (or inside) bin.
    assert not (app_dir / "evil").exists()
    assert not (tmp_path / "evil").exists()
    assert not (bindir / "evil").exists()
    # No partial archive/binary left behind besides the installed deno.
    assert [p.name for p in bindir.iterdir()] == ["deno"]
    # Final progress call reports completion.
    assert progress[-1] == (100, "JavaScript runtime installed.")


def test_install_js_runtime_verification_failure_unlinks_target(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    bindir = app_dir / "bin"
    bindir.mkdir(parents=True)

    def fake_download(url, dest_tmp, on_progress=None, cancel=None) -> None:
        with zipfile.ZipFile(dest_tmp, "w") as zf:
            zf.writestr("deno", b"not-a-real-deno")

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Linux"):
            with patch("deps.platform.machine", return_value="x86_64"):
                with patch("deps._download", side_effect=fake_download):
                    with patch("deps._run_version", return_value=None):
                        with pytest.raises(RuntimeError, match="Deno installation verification failed"):
                            install_js_runtime()

    assert not (bindir / "deno").exists()
    # No partial archive left behind.
    assert list(bindir.iterdir()) == []


def test_install_js_runtime_unsupported_platform_raises(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.platform.system", return_value="Darwin"):
            with pytest.raises(RuntimeError, match="Unsupported platform"):
                install_js_runtime()


def test_check_dependencies_js_runtime_found_and_ready(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    fake_ffmpeg = tmp_path / "bin" / "ffmpeg"
    fake_ffmpeg.parent.mkdir(parents=True, exist_ok=True)
    fake_ffmpeg.write_text("fake", encoding="utf-8")
    fake_ytdlp = tmp_path / "bin" / "yt-dlp"
    fake_ytdlp.write_text("fake", encoding="utf-8")

    def fake_version(cmd, timeout=5.0):
        exe = str(cmd[0]).lower()
        if exe.endswith("node") or exe.endswith("deno"):
            return "v20.0.0"
        if "ffmpeg" in exe:
            return "ffmpeg version 6.0"
        return "2026.01.01"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.find_ffmpeg", return_value=fake_ffmpeg):
            with patch("deps.ytdlp_command", return_value=[str(fake_ytdlp)]):
                with patch("deps.find_js_runtime", return_value="node:/usr/bin/node"):
                    with patch("deps._run_version", side_effect=fake_version):
                        with patch("deps.webview_available", return_value=True):
                            report = check_dependencies()

    assert report.js_runtime.found is True
    assert report.js_runtime.path == "/usr/bin/node"
    assert report.js_runtime.version == "v20.0.0"
    assert report.js_runtime.detail == "/usr/bin/node"
    assert report.ready is True


def test_check_dependencies_js_runtime_probe_failure_not_ready(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True)
    fake_ffmpeg = tmp_path / "bin" / "ffmpeg"
    fake_ffmpeg.parent.mkdir(parents=True, exist_ok=True)
    fake_ffmpeg.write_text("fake", encoding="utf-8")
    fake_ytdlp = tmp_path / "bin" / "yt-dlp"
    fake_ytdlp.write_text("fake", encoding="utf-8")
    windows_node = r"C:\Tools\node.exe"

    def fake_version(cmd, timeout=5.0):
        if str(cmd[0]) == windows_node:
            return None
        exe = str(cmd[0]).lower()
        if "ffmpeg" in exe:
            return "ffmpeg version 6.0"
        return "2026.01.01"

    with patch("app_paths.app_data_dir", return_value=app_dir):
        with patch("deps.find_ffmpeg", return_value=fake_ffmpeg):
            with patch("deps.ytdlp_command", return_value=[str(fake_ytdlp)]):
                with patch(
                    "deps.find_js_runtime", return_value=f"node:{windows_node}"
                ):
                    with patch("deps._run_version", side_effect=fake_version):
                        with patch("deps.webview_available", return_value=True):
                            report = check_dependencies()

    # Windows drive letter survives splitting on the first colon.
    assert report.js_runtime.path == windows_node
    assert report.js_runtime.detail == windows_node
    assert report.js_runtime.version is None
    assert report.js_runtime.found is False
    # Everything else is found, so js_runtime alone keeps ready False.
    assert report.ffmpeg.found is True
    assert report.ytdlp.found is True
    assert report.webview.found is True
    assert report.ready is False

