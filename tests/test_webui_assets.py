"""Tests for bundled webui assets and downloader._webui_index_path / self-test."""

from __future__ import annotations

import json
import sys
from html.parser import HTMLParser
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _read_asset(name: str) -> str:
    return (_repo_root() / "webui" / name).read_text(encoding="utf-8")


_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}


class _GateProbe(HTMLParser):
    """Collect the buttons rendered inside #onboardingGate."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.inside = False
        self.found = False
        self.buttons: list[dict] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if not self.inside:
            if attrs.get("id") == "onboardingGate":
                self.inside = True
                self.found = True
                self.depth = 1
            return
        if tag == "button":
            self.buttons.append(attrs)
        if tag not in _VOID_TAGS:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        if self.inside and tag == "button":
            self.buttons.append(dict(attrs))

    def handle_endtag(self, tag):
        if not self.inside or tag in _VOID_TAGS:
            return
        self.depth -= 1
        if self.depth <= 0:
            self.inside = False


def _onboarding_gate_buttons(html_text: str) -> list[dict]:
    probe = _GateProbe()
    probe.feed(html_text)
    probe.close()
    assert probe.found, "onboardingGate was not found in index.html"
    return probe.buttons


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


def test_onboarding_gate_replaces_welcome_modal():
    html = _read_asset("index.html")
    assert 'id="onboardingGate"' in html
    for dep in ("ytdlp", "ffmpeg", "js_runtime", "webview", "webview2"):
        assert f'data-dep="{dep}"' in html, f"missing onboarding row for {dep}"

    # The old skippable modal and the winget button are gone for good.
    for legacy in ("welcomeSkipBtn", "Skip for now", "Install Python (winget)", 'id="welcomeModal"'):
        assert legacy not in html, f"legacy welcome markup still present: {legacy}"


def test_onboarding_gate_cannot_be_dismissed():
    buttons = _onboarding_gate_buttons(_read_asset("index.html"))
    # The only control inside the gate is Retry; nothing can close it.
    assert [attrs.get("id") for attrs in buttons] == ["onboardingRetryBtn"]
    for attrs in buttons:
        haystack = " ".join(str(value or "") for value in attrs.values()).lower()
        for forbidden in ("dismiss", "close", "skip", "cancel"):
            assert forbidden not in haystack, f"dismiss control inside onboarding gate: {haystack}"


def test_onboarding_js_wires_install_and_retry():
    js = _read_asset("app.js")
    assert "start_install" in js
    assert "retry_install" in js
    assert "onboardingGate" in js
    # The gate is driven by get_state() and retires through finish_onboarding.
    assert "requirements" in js
    assert "onboarding" in js
    assert "finish_onboarding" in js


def test_waiting_status_renders_as_neutral():
    js = _read_asset("app.js")
    assert 'status === "waiting"' in js
    assert "Waiting for tools" in js
    # Waiting must never be folded into the failure branch.
    assert 'status === "failed" || status === "cancelled"' in js

def test_playlist_range_sent_and_validated_inline():
    html = _read_asset("index.html")
    js = _read_asset("app.js")
    css = _read_asset("styles.css")

    # Inline error element exists next to the range controls.
    assert 'id="rangeError"' in html
    assert 'role="alert"' in html

    # Range is sent for playlist downloads independent of previewOk.
    assert "wantRange" not in js
    assert "playlistMode" in js
    assert "isPlaylistUrl" in js
    assert "start: playlistMode ? (startRaw || null) : null" in js
    assert "end: playlistMode ? (endRaw || null) : null" in js

    # Inline validation messages.
    assert "Use whole numbers only for the playlist range." in js
    assert "Start must be 1 or higher." in js
    assert "Stop must be greater than or equal to Start." in js

    # Error is cleared on input change and styled for both themes.
    assert "clearRangeError" in js
    assert ".field-error" in css
    assert "var(--danger)" in css


def _js_function_body(js: str, name: str) -> str:
    """Slice one top-level function out of app.js (up to the next function)."""
    start = js.index(f"function {name}(")
    nxt = js.find("\nfunction ", start + 1)
    return js[start:] if nxt == -1 else js[start:nxt]


def test_playlist_folder_card_markup_and_expansion():
    js = _read_asset("app.js")
    css = _read_asset("styles.css")

    # One card component renders header + body; the chevron toggles it.
    assert "playlistFolderCardHTML" in js
    assert "playlist-folder-card" in js
    assert "playlist-folder-header" in js
    assert "playlist-folder-body" in js
    assert "playlist-folder-title" in js
    assert "playlist-range-label" in js
    assert "playlist-count-label" in js
    assert "playlist-aggregate-progress" in js
    assert "aggregate-progress-fill" in js
    assert "playlist-chevron" in js
    assert 'data-action="toggle-playlist"' in js
    assert "aria-expanded" in js
    assert "aria-controls" in js
    # Header thumbnail comes from the item / first entry via thumbHTML.
    assert 'thumbHTML(firstThumb' in js
    assert "entries[0].thumb_path" in js

    # Range label and done/total derivation, with defensive fallbacks.
    assert '"All items"' in js
    assert "Items ${start}-${end}" in js
    assert "playlist_start" in js and "playlist_end" in js
    assert "done_count" in js and "total_count" in js
    assert "(done / total) * 100" in js

    # Expanded state lives in a per-group Set so re-renders keep it open.
    assert "expandedPlaylistGroups" in js
    assert "new Set()" in js
    toggle = _js_function_body(js, "bindControls")
    assert 'action === "toggle-playlist"' in toggle
    assert "expandedPlaylistGroups.has" in toggle
    assert "expandedPlaylistGroups.add" in toggle
    assert "expandedPlaylistGroups.delete" in toggle
    assert 'setAttribute("aria-expanded"' in toggle

    # Chevron rotation + card/entry styling in the token-driven stylesheet.
    for cls in (
        ".playlist-folder-card", ".playlist-folder-header", ".playlist-folder-body",
        ".playlist-chevron", ".playlist-aggregate-progress", ".playlist-entry-row",
        ".entry-index-chip", ".entry-thumb", ".entry-title", ".entry-detail",
        ".entry-error", ".error-text", ".entry-progress",
    ):
        assert cls in css, f"missing playlist CSS: {cls}"
    assert "rotate(180deg)" in css


def test_playlist_entry_rows_render_all_fields():
    js = _read_asset("app.js")
    body = _js_function_body(js, "playlistEntryRowHTML")

    # 3-digit index chip (or "-" when unknown), entry thumbnail, title, pill.
    assert "entry-index-chip" in body
    assert "index-chip" in body
    assert 'padStart(3, "0")' in body
    assert '"-"' in body or " ? \"-\"" in body
    assert 'thumbHTML(e.thumb_path' in body
    assert '"entry-thumb"' in body
    assert "e.title" in body
    assert "e.index" in body
    assert 'pill(status, statusLabel(status))' in body

    # Per-entry progress + downloading detail from percent/speed/eta.
    assert "entry-progress" in body
    assert "e.percent" in body
    assert "e.speed" in body
    assert "e.eta" in body
    assert "ETA " in body
    assert "entry-detail" in body
    assert 'status === "downloading"' in body

    # Failed entries show their error text; waiting stays neutral.
    assert "entry-error" in body
    assert "error-text" in body
    assert "e.error" in body
    assert 'status === "failed"' in body
    assert '"waiting"' in body
    assert "Waiting for tools" in js


def test_playlist_folder_actions_and_api_calls():
    js = _read_asset("app.js")
    card = _js_function_body(js, "playlistFolderCardHTML")

    # The three header actions with their exact labels.
    assert "Open folder" in card
    assert ">Cancel<" in card
    assert "Retry failed" in card
    assert 'data-action="open-playlist-folder"' in card
    assert 'data-action="cancel"' in card
    assert 'data-action="retry-failed"' in card
    assert 'data-action="hist-open-folder"' in card
    assert "playlist_folder" in card

    # Cancel only for active/paused/queued queue items; retry-failed only
    # with a failed entry present and the item not actively downloading.
    assert 'status === "downloading"' in card
    assert 'status === "paused"' in card
    assert 'status === "queued"' in card
    assert "hasFailed" in card
    assert 'status !== "downloading"' in card

    # API wiring behind api(), feature-detected so older backends degrade.
    assert 'typeof a.open_playlist_folder === "function"' in js
    assert "a.open_playlist_folder(" in js
    assert 'typeof a.retry_failed_items === "function"' in js
    assert "a.retry_failed_items(" in js
    assert "a.cancel_item(" in js
    # History cards reuse the existing hist-open-folder handler.
    assert "hist-open-folder" in js


def test_completed_page_filters_out_playlists():
    js = _read_asset("app.js")
    body = _js_function_body(js, "renderCompleted")
    assert "!e.is_playlist" in body
    assert 'startsWith("completed")' in body
    # Playlist videos are never rendered as plain completed rows.
    assert "playlistFolderCardHTML" not in body


def test_playlists_page_dedupes_queue_and_history_groups():
    js = _read_asset("app.js")
    body = _js_function_body(js, "renderPlaylists")

    # Queue playlist items render as folder cards.
    assert "playlistFolderCardHTML" in body
    # A history group matching a queue item is skipped by group_id...
    assert "queueGroupIds" in body
    assert "e.group_id" in body
    # ...or when any of its files[] is already among the queue items' files.
    assert "itemFiles" in body
    assert "e.files.some" in body
    # ...and duplicates within history collapse to one card per group_id.
    assert "seenHistoryGroups" in body


def test_history_page_groups_playlists_and_badges():
    js = _read_asset("app.js")

    # History: grouped playlist entries become one folder card, singles rows.
    history_body = _js_function_body(js, "renderHistory")
    assert "e.is_playlist" in history_body
    assert "playlistFolderCardHTML" in history_body
    assert "historyRowHTML" in history_body

    # Badges: playlists from counts.playlists when present, completed
    # counts single-video completed entries only.
    badges = _js_function_body(js, "renderBadges")
    assert "playlistFolderCount" in badges
    assert "completedSingleCount" in badges
    assert "badgePlaylists" in badges
    assert "badgeCompleted" in badges
    folder_count = _js_function_body(js, "playlistFolderCount")
    assert 'typeof counts.playlists === "number"' in folder_count
    completed_count = _js_function_body(js, "completedSingleCount")
    assert "!e.is_playlist" in completed_count
    assert 'startsWith("completed")' in completed_count


def test_demo_snapshot_has_playlist_fixtures():
    js = _read_asset("app.js")
    demo = _js_function_body(js, "demoSnapshot")

    # One playlist queue item with three entries, one of them failed.
    assert "demo-playlist-group" in demo
    assert "Lo-fi beats playlist" in demo
    assert "playlist_start: 2" in demo
    assert "playlist_end: 4" in demo
    assert "done_count: 1" in demo
    assert "total_count: 3" in demo
    assert demo.count("thumb_path: \"\"") >= 3
    assert 'status: "failed"' in demo
    assert "connection reset" in demo

    # One grouped playlist history entry (one card, many files).
    assert "demo-history-group" in demo
    assert "Archived demo playlist" in demo
    assert "group_id:" in demo
    assert "files: [" in demo
    assert "entries: [" in demo
    assert "playlists: 2" in demo


def test_playlist_folder_css_themes_and_narrow_widths():
    css = _read_asset("styles.css")
    # Token-driven so both light and dark themes pick the styles up.
    for token in ("var(--panel)", "var(--panel-2)", "var(--border)", "var(--chip)", "var(--danger)", "var(--dim)"):
        assert token in css, f"missing theme token: {token}"
    assert "[data-theme=\"light\"]" in css
    assert "[data-theme=\"dark\"]" in css
    # Narrow-width handling for the card header and entry rows.
    assert "@media (max-width: 640px)" in css
    narrow = css[css.index("@media (max-width: 640px)"):]
    assert ".playlist-folder-header" in narrow
    assert ".playlist-entry-row" in narrow
    assert ".entry-thumb" in narrow
    # Entry error text uses the danger token; the index chip is a pill.
    assert ".entry-error" in css
    assert ".index-chip" in css
