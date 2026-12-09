from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path


def test_runtime_imports_imports_and_covers_uuid() -> None:
    # Fresh-ish import is fine in-process; key assertions are module presence + uuid.
    import runtime_imports

    assert "uuid" in runtime_imports.MODULES
    # All listed modules should be importable on this platform (MODULES is cross-platform).
    for name in runtime_imports.MODULES:
        importlib.import_module(name)
    # Literal imports executed (static-analysis anchor) - uuid must be loaded.
    assert "uuid" in sys.modules
    # sanity: a few other critical ones
    for name in ("ssl", "http.client", "importlib.metadata", "ctypes", "xml.etree.ElementTree"):
        assert name in sys.modules


def test_selftest_logic(tmp_path: Path, monkeypatch) -> None:
    import downloader

    monkeypatch.chdir(tmp_path)
    code = downloader._run_self_test()
    assert code == 0

    result_path = tmp_path / "selftest-result.json"
    assert result_path.exists()
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["failed"] == []
    assert payload["modules_checked"] == len(__import__("runtime_imports").MODULES)
    assert isinstance(payload["webview_present"], bool)
