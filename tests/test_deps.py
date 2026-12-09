from __future__ import annotations

import io
import os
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
    clear_history,
    config_path,
    history_path,
    load_config,
    load_history,
    save_config,
    update_config,
)
from deps import (
    FFMPEG_URLS,
    YTDLP_URLS,
    DependencyReport,
    DepStatus,
    _extract_binaries,
    _run_version,
    check_dependencies,
    find_ffmpeg,
    install_ffmpeg,
    install_missing,
    install_ytdlp,
    is_frozen,
    ytdlp_command,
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
