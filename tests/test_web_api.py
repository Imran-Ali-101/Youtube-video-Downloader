"""Offline tests for web_api pure helpers and Api validation/snapshot."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from web_api import Api, _fmt_duration, _is_playlist_url, _parse_info_output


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
