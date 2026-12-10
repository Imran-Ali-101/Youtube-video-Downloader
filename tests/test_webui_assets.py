"""Tests for bundled webui assets and downloader._webui_index_path / self-test."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def test_webui_assets_exist():
    repo_root = Path(__file__).resolve().parent.parent
    for name in ("index.html", "styles.css", "app.js"):
        asset = repo_root / "webui" / name
        assert asset.is_file(), f"missing webui asset: {asset}"


def test_webui_index_path_resolves_to_repo_when_not_frozen(monkeypatch):
    import downloader

    # Ensure not frozen: remove _MEIPASS if present (monkeypatch restores it).
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    repo_root = Path(__file__).resolve().parent.parent
    expected = repo_root / "webui" / "index.html"
    assert downloader._webui_index_path() == expected


def test_webui_index_path_falls_back_to_flattened_frozen_layout(tmp_path, monkeypatch):
    import downloader

    # PyInstaller --add-data "webui:." flattens contents to the bundle root.
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert downloader._webui_index_path() == tmp_path / "index.html"


def test_selftest_fails_when_webui_missing(tmp_path, monkeypatch):
    import downloader

    missing = tmp_path / "webui" / "index.html"
    monkeypatch.setattr(downloader, "_webui_index_path", lambda: missing)

    result_path = tmp_path / "selftest-result.json"
    code = downloader._run_self_test(result_path)

    assert code == 1
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert payload["webui_index"] is False
    assert any("webui" in item for item in payload["failed"])
