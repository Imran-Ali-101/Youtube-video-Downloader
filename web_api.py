"""JavaScript API bridge for the StreamGet pywebview UI.

`Api` instances are passed to pywebview as `js_api`; methods named here are
callable from JS as `window.pywebview.api.<name>(...)`. This module never
imports webview itself and does no Tk work, so it stays importable and
testable headlessly. Worker threads mutate the in-memory snapshot under a
lock; JS polls `get_state()`.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import html
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import deps
from app_paths import (
    APP_VERSION,
    add_history,
    app_data_dir,
    clear_history,
    load_config,
    load_history,
    open_path,
    subprocess_no_window,
    thumbs_dir,
    update_config,
)

try:  # backend contract (lands with the v2.3 backend upgrade)
    from app_paths import child_env, libs_dir
except ImportError:  # pragma: no cover - pre-upgrade fallback

    def libs_dir() -> Path:
        result = app_data_dir() / "libs"
        result.mkdir(parents=True, exist_ok=True)
        return result

    def child_env() -> dict[str, str]:
        return dict(os.environ)


from deps import find_ffmpeg, ytdlp_command
from engine import DownloadRequest, DownloaderEngine, Event, sanitize_path_component

_INFO_TEMPLATE = "%(title)s\x1f%(uploader)s\x1f%(duration)s\x1f%(thumbnail)s\x1f%(playlist_count)s"
_PLAYLIST_INFO_TEMPLATE = "%(playlist_title)s\x1f%(uploader)s\x1f%(duration)s\x1f%(thumbnail)s\x1f%(playlist_count)s"
_ALLOWED_QUALITIES = {"best", "4320", "2160", "1440", "1080", "720", "480", "360"}
_ALLOWED_CONTAINERS = {"mp4", "webm", "best"}
_ALLOWED_COOKIES_BROWSERS = {
    "",
    "firefox",
    "chrome",
    "chromium",
    "edge",
    "brave",
    "opera",
    "vivaldi",
    "safari",
    "whale",
}
_THUMB_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _fmt_duration(sec) -> str:
    """Format seconds as H:MM:SS or M:SS. None/invalid -> ""."""
    if sec is None:
        return ""
    try:
        total = int(float(sec))
    except Exception:
        return ""
    if total < 0:
        total = 0
    hours = total // 3600
    minutes = (total % 3600) // 60
    seconds = total % 60
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _int_or_none(value) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() in {"NA", "NONE", "NULL"}:
        return None
    try:
        return int(float(text))
    except Exception:
        return None


def _float_or_none(value) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() in {"NA", "NONE", "NULL"}:
        return None
    try:
        return float(text)
    except Exception:
        return None


def _str_or_none(value) -> str | None:
    """Return stripped text, or None for missing markers (NA/NONE/NULL/N/A/empty)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() in {"NA", "NONE", "NULL", "N/A"}:
        return None
    return text


def _wait_bounded(proc, timeout: float):
    """Wait for a process with a timeout, tolerating fakes without a timeout arg.

    Re-raises subprocess.TimeoutExpired from the real (bounded) wait.
    """
    wait = getattr(proc, "wait", None)
    if not callable(wait):
        return getattr(proc, "returncode", None)
    try:
        params = inspect.signature(wait).parameters
    except Exception:
        params = {}
    accepts_timeout = "timeout" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_timeout:
        return wait(timeout=timeout)
    if params:
        # Introspectable wait() with no timeout parameter (simple fakes).
        return wait()
    try:
        return wait(timeout=timeout)
    except TypeError:
        return wait()


def _parse_info_output(text: str | None) -> dict[str, Any] | None:
    """Parse the first unit-separator template line from yt-dlp --print output."""
    if not text:
        return None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "\x1f" not in line:
            continue
        parts = line.split("\x1f")
        if len(parts) < 5:
            continue
        title, uploader, duration_raw, thumbnail, count_raw = [p.strip() for p in parts[:5]]
        duration = _float_or_none(duration_raw)
        count = _int_or_none(count_raw)
        return {
            "title": _str_or_none(title),
            "uploader": _str_or_none(uploader),
            "duration": duration,
            "duration_label": _fmt_duration(duration),
            "thumbnail": _str_or_none(thumbnail),
            "count": count,
            "playlist_count": count,
        }
    return None


def _is_playlist_url(url: str) -> bool:
    return "list=" in (url or "")


def _decode_output(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def _last_error_warning_line(*texts) -> str:
    last = ""
    for text in texts:
        for line in _decode_output(text).splitlines():
            cleaned = line.strip()
            if "ERROR" in cleaned or "WARNING" in cleaned:
                last = cleaned
    return last


def _safe_int(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except Exception:
        text = str(value).strip()
        if not text:
            return None
        try:
            return int(float(text))
        except Exception:
            return None


def _shorten(text: str, limit: int = 120) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _date_label(iso_text: str) -> str:
    raw = (iso_text or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y %H:%M")
    except Exception:
        return raw[:16].replace("T", " ")


def _migrate_history_entries(entries) -> list[dict]:
    """Group legacy per-file playlist history entries into one grouped entry.

    Safe at display time: never raises and returns the input unchanged on any
    unexpected problem. Non-playlist entries pass through untouched.
    """
    try:
        if not isinstance(entries, list):
            return entries
        out: list[dict] = []
        groups: dict[str, dict] = {}
        group_order: list[str] = []
        legacy_counter = 0
        for raw in entries:
            if not isinstance(raw, dict):
                # Preserve malformed entries as-is (do not raise).
                out.append(raw)
                continue
            if not raw.get("is_playlist"):
                out.append(raw)
                continue

            group_id = raw.get("group_id")
            if not group_id:
                url = raw.get("url")
                if url:
                    group_id = f"legacy-url:{url}"
                else:
                    legacy_counter += 1
                    group_id = f"legacy-{legacy_counter}"
            group_id = str(group_id)

            if group_id not in groups:
                # Seed a grouped entry.
                seed_files: list[str] = []
                fp = raw.get("filepath")
                if isinstance(fp, str) and fp:
                    seed_files.append(fp)
                for f in (raw.get("files") or []):
                    if isinstance(f, str) and f and f not in seed_files:
                        seed_files.append(f)
                seed_entries = []
                for e in (raw.get("entries") or []):
                    if isinstance(e, dict):
                        seed_entries.append(dict(e))
                grouped = {
                    "url": raw.get("url", ""),
                    "title": raw.get("title") or raw.get("playlist_folder") or "Playlist",
                    "filepath": seed_files[0] if seed_files else (fp if isinstance(fp, str) else ""),
                    "files": seed_files,
                    "entries": seed_entries,
                    "quality": raw.get("quality", "best"),
                    "status": raw.get("status", "completed"),
                    "size_bytes": raw.get("size_bytes") or 0,
                    "downloaded_at": raw.get("downloaded_at", ""),
                    "thumb_path": raw.get("thumb_path", "") or "",
                    "is_playlist": True,
                    "group_id": raw.get("group_id") or group_id,
                    "playlist_folder": raw.get("playlist_folder") or "",
                    "playlist_start": raw.get("playlist_start"),
                    "playlist_end": raw.get("playlist_end"),
                }
                groups[group_id] = grouped
                group_order.append(group_id)
                out.append(grouped)
                continue

            g = groups[group_id]
            # Merge files.
            for src in (raw.get("files") or []):
                if isinstance(src, str) and src and src not in g["files"]:
                    g["files"].append(src)
            fp = raw.get("filepath")
            if isinstance(fp, str) and fp and fp not in g["files"]:
                g["files"].append(fp)
            if g["files"]:
                g["filepath"] = g["files"][0]
            # Merge per-video entries (unique by index).
            existing_indexes = {
                e.get("index") for e in g.get("entries", []) if isinstance(e, dict)
            }
            for e in (raw.get("entries") or []):
                if not isinstance(e, dict):
                    continue
                idx = e.get("index")
                if idx in existing_indexes:
                    continue
                g.setdefault("entries", []).append(dict(e))
                existing_indexes.add(idx)
            # Sum sizes (best-effort).
            try:
                g["size_bytes"] = int(g.get("size_bytes") or 0) + int(raw.get("size_bytes") or 0)
            except Exception:
                pass
            # Keep first non-None range.
            if g.get("playlist_start") is None and raw.get("playlist_start") is not None:
                g["playlist_start"] = raw.get("playlist_start")
            if g.get("playlist_end") is None and raw.get("playlist_end") is not None:
                g["playlist_end"] = raw.get("playlist_end")
            # Prefer newest metadata.
            g["downloaded_at"] = raw.get("downloaded_at") or g.get("downloaded_at", "")
            g["title"] = raw.get("title") or g.get("title") or "Playlist"
            g["thumb_path"] = raw.get("thumb_path") or g.get("thumb_path") or ""
            g["status"] = raw.get("status") or g.get("status") or "completed"
            if not g.get("playlist_folder") and raw.get("playlist_folder"):
                g["playlist_folder"] = raw.get("playlist_folder")
            if not g.get("group_id"):
                g["group_id"] = raw.get("group_id") or group_id

        # Normalize group_id for legacy seeds that had no group_id.
        for gid in group_order:
            g = groups[gid]
            if not g.get("group_id"):
                g["group_id"] = gid
        return out
    except Exception:
        return entries


# ---------------------------------------------------------------------------
# Update check (GitHub Releases)
# ---------------------------------------------------------------------------

UPDATE_REPO = "Imran-Ali-101/Youtube-video-Downloader"
UPDATE_API = f"https://api.github.com/repos/{UPDATE_REPO}/releases?per_page=10"
UPDATE_URL = f"https://github.com/{UPDATE_REPO}/releases/latest"
UPDATE_ATOM = f"https://github.com/{UPDATE_REPO}/releases.atom"
UPDATE_ASSET_BASE = f"https://github.com/{UPDATE_REPO}/releases/latest/download"


def _parse_version_text(text: str) -> tuple[int, ...] | None:
    """Return a version tuple parsed from text, or None.

    Strategy (kept simple & documented): prefer an explicit 'v'/'version'
    marker followed by major.minor[.patch...]; otherwise accept the first
    bare major.minor[.patch] number. Requires at least major.minor so that
    ambiguous single numbers like 'v1' are not treated as versions.
    """
    if not text:
        return None
    m = re.search(r"(?i)(?:\bversion\s*|v)(\d+(?:\.\d+){1,3})", text)
    if not m:
        m = re.search(r"\b(\d+\.\d+(?:\.\d+)?)\b", text)
    if not m:
        return None
    try:
        return tuple(int(part) for part in m.group(1).split("."))
    except Exception:
        return None


def _compare_versions(local: str, remote: str) -> int:
    """Compare version strings: -1 if local<remote, 0 if equal, 1 if local>remote.

    Tuples are zero-padded to the same length. Unparsable input yields 0.
    """
    local_t = _parse_version_text(local)
    remote_t = _parse_version_text(remote)
    if local_t is None or remote_t is None:
        return 0
    size = max(len(local_t), len(remote_t))
    local_p = local_t + (0,) * (size - len(local_t))
    remote_p = remote_t + (0,) * (size - len(remote_t))
    if local_p < remote_p:
        return -1
    if local_p > remote_p:
        return 1
    return 0


def _release_from_json(text: str) -> dict | None:
    """Pick the first non-draft, non-prerelease release from a GitHub API JSON list.

    Version is parsed preferring a body heading like '## StreamGet vX.Y.Z',
    then the release name, then the tag name. Returns None if no valid
    release with a parseable version is found.
    """
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    for entry in data:
        if not isinstance(entry, dict):
            continue
        if entry.get("draft") or entry.get("prerelease"):
            continue
        body = str(entry.get("body") or "")
        name = str(entry.get("name") or "")
        tag = str(entry.get("tag_name") or "")
        version = None
        m = re.search(r"(?im)^#+\s*StreamGet\s+v?(\d+(?:\.\d+)+)", body)
        if m:
            try:
                version = ".".join(str(int(p)) for p in m.group(1).split("."))
            except Exception:
                version = None
        if not version:
            for source in (name, tag, body):
                parsed = _parse_version_text(source)
                if parsed is not None:
                    version = ".".join(str(p) for p in parsed)
                    break
        if not version:
            continue
        assets_raw = entry.get("assets")
        assets: list[str] = []
        if isinstance(assets_raw, list):
            for asset in assets_raw:
                if isinstance(asset, dict):
                    aname = asset.get("name")
                    if isinstance(aname, str) and aname:
                        assets.append(aname)
        url = str(entry.get("html_url") or "") or UPDATE_URL
        notes = body[:2000]
        return {
            "version": version,
            "url": url,
            "notes": notes,
            "assets": assets,
        }
    return None


def _release_from_atom(text: str) -> dict | None:
    """Parse the first entry of the GitHub releases Atom feed.

    Returns the same dict shape as _release_from_json
    ({version, url, notes, assets}), or None on any parse error.
    """
    try:
        if text is None:
            return None
        if isinstance(text, (bytes, bytearray)):
            text = bytes(text).decode("utf-8", errors="replace")
        if not str(text).strip():
            return None
        root = ET.fromstring(str(text).encode("utf-8"))
        ns = "http://www.w3.org/2005/Atom"
        entries = root.findall(f".//{{{ns}}}entry")
        if not entries:
            entries = root.findall(".//entry")
            ns = ""
        if not entries:
            return None
        entry = entries[0]

        def child_text(tag: str) -> str:
            el = entry.find(f"{{{ns}}}{tag}") if ns else None
            if el is None:
                el = entry.find(tag)
            if el is None:
                return ""
            return "".join(el.itertext())

        title = child_text("title")
        content = child_text("content")
        version = None
        for source in (content, title):
            if not source:
                continue
            m = re.search(r"(?i)StreamGet\s+v?(\d+(?:\.\d+)+)", source)
            if m:
                try:
                    version = ".".join(str(int(p)) for p in m.group(1).split("."))
                except Exception:
                    version = None
                if version:
                    break
        if not version:
            for source in (content, title):
                parsed = _parse_version_text(source or "")
                if parsed is not None:
                    version = ".".join(str(p) for p in parsed)
                    break
        if not version:
            return None
        links = entry.findall(f"{{{ns}}}link") if ns else entry.findall("link")
        if not links:
            links = entry.findall("link")
        url = ""
        first_href = ""
        for link in links:
            href = link.get("href") or ""
            if not href:
                continue
            if not first_href:
                first_href = href
            if link.get("rel") == "alternate":
                url = href
                break
        url = url or first_href or UPDATE_URL
        # Version above was extracted from the raw content; now strip the
        # HTML tags/entities so notes render as plain text (e.g. in a <pre>).
        notes_text = re.sub(r"<[^>]+>", " ", content or "")
        notes_text = html.unescape(notes_text)
        notes_text = re.sub(r"<[^>]+>", " ", notes_text)
        tidy_lines = []
        for line in notes_text.splitlines():
            collapsed = re.sub(r"\s+", " ", line).strip()
            if collapsed:
                tidy_lines.append(collapsed)
        notes = "\n".join(tidy_lines)[:2000]
        return {
            "version": version,
            "url": url,
            "notes": notes,
            "assets": [],
        }
    except Exception:
        return None


def _header_get(headers, name: str):
    if headers is None:
        return None
    for key in (name, name.lower()):
        try:
            value = headers.get(key)  # type: ignore[attr-defined]
        except Exception:
            value = None
        if value is not None and value != "":
            return value
    try:
        keys = headers.keys()  # type: ignore[attr-defined]
    except Exception:
        keys = []
    try:
        for k in list(keys):
            if str(k).lower() == name.lower():
                try:
                    value = headers[k]  # type: ignore[index]
                except Exception:
                    continue
                if value is not None and value != "":
                    return value
    except Exception:
        pass
    try:
        return headers[name]  # type: ignore[index]
    except Exception:
        return None


def _response_etag(resp) -> str | None:
    headers = getattr(resp, "headers", None)
    if headers is None:
        try:
            info = getattr(resp, "info", None)
            if callable(info):
                headers = info()
        except Exception:
            headers = None
    etag = _header_get(headers, "ETag")
    return str(etag) if etag else None


_ORIGINAL_APP_DATA_DIR = app_data_dir
_ORIGINAL_YTDLP_COMMAND = ytdlp_command
_ORIGINAL_FIND_FFMPEG = find_ffmpeg


def _resolve_app_data_dir() -> Path:
    current = globals().get("app_data_dir")
    if current is not None and current is not _ORIGINAL_APP_DATA_DIR:
        return current()
    mod = sys.modules.get("app_paths")
    mod_fn = getattr(mod, "app_data_dir", None) if mod is not None else None
    if mod_fn is not None and mod_fn is not _ORIGINAL_APP_DATA_DIR:
        return mod_fn()
    return (current or mod_fn or _ORIGINAL_APP_DATA_DIR)()


def _update_cache_path() -> Path:
    return _resolve_app_data_dir() / "update_cache.json"


_UPDATE_CACHE_LOCK = threading.Lock()


def _load_update_cache() -> dict | None:
    try:
        with _UPDATE_CACHE_LOCK:
            path = _update_cache_path()
            if not path.exists():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return None
            if not isinstance(data.get("result"), dict):
                return None
            etag = data.get("etag")
            return {
                "etag": str(etag) if etag else None,
                "result": data.get("result"),
                "saved_at": str(data.get("saved_at") or ""),
            }
    except Exception:
        return None


def _save_update_cache(etag, result) -> None:
    try:
        with _UPDATE_CACHE_LOCK:
            path = _update_cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "etag": str(etag) if etag else None,
                "result": result if isinstance(result, dict) else dict(result),
                "saved_at": datetime.now(timezone.utc).isoformat(),
            }
            tmp_path = path.parent / f".{path.name}.tmp{os.getpid()}-{threading.get_ident()}"
            try:
                tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                os.replace(tmp_path, path)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
    except Exception:
        pass


def _friendly_update_error(exc) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", None)
        try:
            code = int(code)  # type: ignore[arg-type]
        except Exception:
            pass
        if code in (403, 429):
            headers = getattr(exc, "headers", None) or getattr(exc, "hdrs", None)
            reset = _header_get(headers, "X-RateLimit-Reset")
            if reset is not None and str(reset).strip() != "":
                try:
                    when = datetime.fromtimestamp(float(str(reset).strip())).strftime("%H:%M")
                    return f"GitHub rate limit reached (HTTP {code}). Try again at {when}."
                except Exception:
                    pass
            return f"GitHub rate limit reached (HTTP {code}). Try again in a few minutes."
        return f"Update check failed (HTTP {code})."
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (OSError, TimeoutError)):
            return "No internet connection."
        return str(exc)
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "No internet connection."
    return str(exc)


def _update_asset_name(platform: str | None = None) -> str | None:
    plat = sys.platform if platform is None else str(platform)
    if plat.startswith("win"):
        return "StreamGet.exe"
    if plat.startswith("linux"):
        return "StreamGet_Linux.deb"
    return None


def _full_result_from_cached(cached) -> dict | None:
    if not isinstance(cached, dict):
        return None
    if "version" in cached and "latest" not in cached and "available" not in cached:
        latest = cached.get("version")
        latest_str = str(latest) if latest else None
        assets = cached.get("assets")
        return {
            "available": bool(latest_str) and _compare_versions(APP_VERSION, latest_str) < 0,
            "checking": False,
            "current": APP_VERSION,
            "latest": latest_str,
            "url": str(cached.get("url") or UPDATE_URL),
            "notes": str(cached.get("notes") or ""),
            "assets": list(assets) if isinstance(assets, list) else [],
            "error": None,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
    if any(k in cached for k in ("latest", "available", "current", "url", "notes", "assets")):
        assets = cached.get("assets")
        latest_value = cached.get("latest") if cached.get("latest") is not None else cached.get("version")
        if "available" in cached:
            available_value = bool(cached.get("available", False))
        else:
            available_value = bool(latest_value) and _compare_versions(APP_VERSION, str(latest_value)) < 0
        return {
            "available": available_value,
            "checking": False,
            "current": str(cached.get("current") or APP_VERSION),
            "latest": latest_value,
            "url": str(cached.get("url") or UPDATE_URL),
            "notes": str(cached.get("notes") or ""),
            "assets": list(assets) if isinstance(assets, list) else [],
            "error": cached.get("error"),
            "checked_at": str(cached.get("checked_at") or datetime.now(timezone.utc).isoformat()),
        }
    return None


# ---------------------------------------------------------------------------
# Windows "install to apps list" helpers
# ---------------------------------------------------------------------------

def _install_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / "StreamGet"


def _installed_exe() -> Path:
    return _install_dir() / "StreamGet.exe"


def _start_menu_lnk() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "StreamGet.lnk"


def _uninstall_reg_key() -> str:
    return r"Software\Microsoft\Windows\CurrentVersion\Uninstall\StreamGet"


def _needs_replace(src: Path, dest: Path) -> bool:
    """Return True when the installed copy should be replaced by src.

    Rule (mtime-only, documented): replace when dest is missing, or when src is
    newer than dest by more than 2 seconds. Same-version/different-size cases are
    not compared (mtime is the source of truth) so a freshly downloaded build with
    a newer mtime wins when the app is updated from this app.
    """
    if not dest.exists():
        return True
    try:
        return src.stat().st_mtime > (dest.stat().st_mtime + 2)
    except Exception:
        return True


def _shortcut_ps(lnk: Path, target: Path) -> str:
    """PowerShell script that creates a Start Menu shortcut pointing at target.

    The shortcut always targets the installed exe (target), never the downloaded
    source path.
    """
    return (
        f'$ws = New-Object -ComObject WScript.Shell; '
        f'$s = $ws.CreateShortcut("{lnk}"); '
        f'$s.TargetPath = "{target}"; '
        f'$s.WorkingDirectory = "{target.parent}"; '
        f'$s.IconLocation = "{target}"; '
        f'$s.Save()'
    )


def _write_start_menu_shortcut(target: Path) -> dict:
    try:
        lnk = _start_menu_lnk()
        lnk.parent.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return {"ok": False, "error": f"Could not create Start Menu shortcut: {exc}"}
    # Unconditionally delete stale shortcut first so it can never keep pointing
    # at an old/downloaded location.
    try:
        lnk.unlink(missing_ok=True)
    except Exception:
        pass
    ps = _shortcut_ps(lnk, target)
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            timeout=60,
            **subprocess_no_window(),
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "error": f"Could not create Start Menu shortcut (timed out): {exc}",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Could not create Start Menu shortcut: {exc}"}
    returncode = getattr(result, "returncode", 0)
    if returncode not in (0, None):
        return {
            "ok": False,
            "error": f"Could not create Start Menu shortcut (powershell exit {returncode}).",
        }
    return {"ok": True}


def _registry_key_missing() -> bool:
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _uninstall_reg_key()):
            return False
    except Exception:
        return True


def _write_uninstall_registry(dest: Path) -> None:
    try:
        import winreg  # type: ignore

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _uninstall_reg_key()) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "StreamGet")
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
            winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "Md. Imran Ali")
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(dest.parent))
            winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, str(dest))
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{dest}" --uninstall')
            winreg.SetValueEx(key, "QuietUninstallString", 0, winreg.REG_SZ, f'"{dest}" --uninstall')
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
            try:
                size_kb = int(dest.stat().st_size / 1024)
            except Exception:
                size_kb = 0
            winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, size_kb)
    except Exception:
        # Registry is best-effort; the copy + shortcut still make it discoverable.
        pass


def _install_copy_and_shortcut(src: Path, dest: Path) -> dict:
    """Copy src to the installed location and (re)write shortcut + registry.

    Does not relaunch/close the running app. Returns a result dict.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".exe.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        # If dest is locked by another running instance, keep the app usable.
        raise
    shortcut_result = _write_start_menu_shortcut(dest)
    if isinstance(shortcut_result, dict) and not shortcut_result.get("ok", True):
        return {
            "ok": False,
            "installed": False,
            "error": shortcut_result.get("error")
            or "Could not create Start Menu shortcut.",
        }
    _write_uninstall_registry(dest)
    return {"ok": True, "installed": True, "location": str(dest.parent)}


@dataclass
class _Item:
    item_id: int
    url: str
    quality: str
    container: str
    save_dir: Path
    mode: str = "video"
    is_playlist: bool = False
    playlist_start: int | None = None
    playlist_end: int | None = None
    # Current playlist item position (1-based within the selected range) and
    # the range total (N). None when unknown (e.g. count not reported).
    playlist_index: int | None = None
    playlist_count: int | None = None
    open_after: bool = False
    embed_thumbnail: bool = False
    embed_subtitles: bool = False
    title: str | None = None
    thumb_path: str = ""
    status: str = "queued"
    status_text: str = "Queued"
    percent: float | None = None
    speed: str = ""
    eta: str = ""
    current_file: str = ""
    files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    group_id: str = ""
    playlist_folder: str = ""
    entries: list[dict] = field(default_factory=list)
    current_entry: int | None = None
    added_at: datetime = field(default_factory=lambda: datetime.now())
    cancel_event: threading.Event = field(default_factory=threading.Event)
    pause_event: threading.Event = field(default_factory=lambda: _set_pause_event())
    pause_pending: bool = False


def _set_pause_event() -> threading.Event:
    event = threading.Event()
    event.set()
    return event


class Api:
    """pywebview js_api object for StreamGet."""

    _REQUIREMENTS_POLL_SECONDS = 5.0

    def __init__(self):
        self.config = load_config()
        self.items: list[_Item] = []
        self._item_by_id: dict[int, _Item] = {}
        self._next_id = 1
        self.lock = threading.RLock()
        self._dep_report = None
        self._dep_checking = False
        self._webview2: bool | None = None
        self._onboarding_open = False
        self._gate_paused_item: int | None = None
        self._requirements_thread: threading.Thread | None = None
        self._requirements_stop = threading.Event()
        self._window = None
        self.install_state: dict[str, Any] = {
            "running": False,
            "percent": None,
            "message": "",
            "error": None,
            "done": False,
        }
        self._install_cancel = threading.Event()
        self._log_lines: list[str] = []
        self._console_lines: list[str] = []
        self._console_lock = threading.Lock()
        self._console_state: dict[str, Any] = {"running": False, "command": "", "done": False, "error": None}
        self._active_id: int | None = None
        self._active_engine = None
        self._paused = False
        self._stop_all = False
        self._last_update: dict[str, Any] | None = None
        self._update_download: dict[str, Any] = {
            "running": False,
            "percent": None,
            "message": "",
            "done": False,
            "error": None,
            "path": "",
            "restart_required": False,
        }
        self._update_download_lock = threading.Lock()

    def set_window(self, window) -> None:
        self._window = window

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------
    def _log(self, message: str) -> None:
        if not message:
            return
        line = str(message).rstrip()
        with self.lock:
            self._log_lines.append(line)
            excess = len(self._log_lines) - 800
            if excess > 0:
                del self._log_lines[:excess]

    def get_logs(self, offset: int = 0) -> dict:
        try:
            start = int(offset)
        except Exception:
            start = 0
        with self.lock:
            lines = list(self._log_lines)
        if start < 0 or start > len(lines):
            start = 0
        return {"lines": lines[start:], "total": len(lines)}

    def clear_logs(self):
        with self.lock:
            self._log_lines = []

    # ------------------------------------------------------------------
    # Snapshot for JS polling
    # ------------------------------------------------------------------
    def _config_snapshot(self) -> dict[str, Any]:
        cfg = self.config
        return {
            "quality": str(cfg.get("quality", "1080")),
            "container": str(cfg.get("container", "mp4")),
            "last_folder": str(cfg.get("last_folder", "")),
            "theme": str(cfg.get("theme", "system")),
            "open_after": bool(cfg.get("open_after", False)),
            "embed_thumbnail": bool(cfg.get("embed_thumbnail", False)),
            "embed_subtitles": bool(cfg.get("embed_subtitles", False)),
            "cookies_browser": str(cfg.get("cookies_browser", "")),
            "onboarded": bool(cfg.get("onboarded", False)),
        }

    @staticmethod
    def _dep_dict(status) -> dict[str, Any] | None:
        if status is None:
            return None
        return {
            "name": str(getattr(status, "name", "") or ""),
            "found": bool(getattr(status, "found", False)),
            "detail": str(getattr(status, "detail", "") or ""),
            "path": str(getattr(status, "path", "") or ""),
            "version": (str(status.version) if getattr(status, "version", None) is not None else None),
        }

    def _deps_snapshot(self) -> dict[str, Any] | None:
        report = self._dep_report
        if report is None:
            return None
        ready = getattr(report, "ready", None)
        return {
            "python": self._dep_dict(getattr(report, "python", None)),
            "tkinter": self._dep_dict(getattr(report, "tkinter", None)),
            "webview": self._dep_dict(getattr(report, "webview", None)),
            "ffmpeg": self._dep_dict(getattr(report, "ffmpeg", None)),
            "ytdlp": self._dep_dict(getattr(report, "ytdlp", None)),
            "js_runtime": self._dep_dict(getattr(report, "js_runtime", None)),
            "ready": bool(ready) if ready is not None else False,
        }

    @staticmethod
    def _item_snapshot(item: _Item) -> dict[str, Any]:
        added_iso = item.added_at.isoformat()
        done_count = (
            sum(1 for e in item.entries if isinstance(e, dict) and e.get("filepath"))
            if item.entries
            else len(item.files)
        )
        total_count = item.playlist_count if item.playlist_count is not None else (
            len(item.entries) if item.entries else None
        )
        return {
            "id": item.item_id,
            "url": item.url,
            "title": item.title or "",
            "is_playlist": bool(item.is_playlist),
            "playlist_index": item.playlist_index,
            "playlist_count": item.playlist_count,
            "group_id": item.group_id or "",
            "playlist_folder": item.playlist_folder or "",
            "playlist_start": item.playlist_start,
            "playlist_end": item.playlist_end,
            "entries": [dict(e) for e in item.entries],
            "done_count": done_count,
            "total_count": total_count,
            "quality": item.quality,
            "container": item.container,
            "status": item.status,
            "status_text": item.status_text,
            "percent": item.percent,
            "speed": item.speed,
            "eta": item.eta,
            "remaining": item.current_file or "",
            "files": list(item.files),
            "errors": list(item.errors),
            "added_at": added_iso,
            "thumb_path": item.thumb_path or "",
            "date_label": _date_label(added_iso),
            "save_dir": str(item.save_dir),
        }

    def get_state(self) -> dict:
        with self.lock:
            items = [self._item_snapshot(item) for item in self.items]
            counts = {
                "active": sum(1 for i in self.items if i.status in {"downloading", "paused"}),
                "completed": sum(
                    1 for i in self.items if i.status in {"done", "completed_with_errors"}
                ),
                "failed": sum(1 for i in self.items if i.status in {"failed", "cancelled"}),
                "queued": sum(1 for i in self.items if i.status in {"queued", "waiting"}),
            }
            requirements_ready, requirements_missing = self._requirements_status()
            snapshot = {
                "app_version": APP_VERSION,
                "config": self._config_snapshot(),
                "deps": self._deps_snapshot(),
                "deps_checking": bool(self._dep_checking),
                "requirements": {
                    "ready": bool(requirements_ready),
                    "missing": list(requirements_missing),
                    # Before the first completed check there is no report
                    # yet, so we are still checking by definition.
                    "checking": bool(self._dep_checking) or self._dep_report is None,
                },
                "onboarding": {
                    "open": bool(getattr(self, "_onboarding_open", False)),
                    "installing": bool(self.install_state.get("running")),
                    "error": self.install_state.get("error"),
                },
                "items": items,
                "install": dict(self.install_state),
                "webview2": self._webview2,
                "counts": counts,
            }
        try:
            history = load_history()
        except Exception:
            history = []
        history = _migrate_history_entries(history)
        clean_history = []
        for entry in history:
            if isinstance(entry, dict):
                copied = dict(entry)
                copied.setdefault("thumb_path", "")
                clean_history.append(copied)
        snapshot["history"] = clean_history
        # Playlist folder count = queue playlist items + grouped history playlists.
        try:
            queue_playlist_folders = {
                (i.get("playlist_folder") or i.get("group_id") or str(i.get("id")))
                for i in items
                if i.get("is_playlist")
            }
            history_playlist_folders = {
                (h.get("playlist_folder") or h.get("group_id") or str(idx))
                for idx, h in enumerate(clean_history)
                if isinstance(h, dict) and h.get("is_playlist")
            }
            snapshot["counts"]["playlists"] = len(queue_playlist_folders | history_playlist_folders)
        except Exception:
            snapshot["counts"]["playlists"] = sum(1 for i in items if i.get("is_playlist"))
        snapshot["update"] = dict(self._last_update) if self._last_update else {
            "available": False,
            "checking": False,
            "current": APP_VERSION,
            "latest": None,
            "url": UPDATE_URL,
            "notes": "",
            "error": None,
        }
        download_lock = getattr(self, "_update_download_lock", None)
        if download_lock is not None:
            with download_lock:
                # Read the attribute inside the lock: download_update()
                # replaces the whole dict under this lock, so a reference
                # captured beforehand could be stale.
                current_download = getattr(self, "_update_download", None) or {
                    "running": False,
                    "percent": None,
                    "message": "",
                    "done": False,
                    "error": None,
                    "path": "",
                    "restart_required": False,
                }
                snapshot["update"]["download"] = dict(current_download)
        else:
            snapshot["update"]["download"] = dict(
                getattr(self, "_update_download", None)
                or {
                    "running": False,
                    "percent": None,
                    "message": "",
                    "done": False,
                    "error": None,
                    "path": "",
                    "restart_required": False,
                }
            )
        try:
            snapshot["install_info"] = self.install_info()
        except Exception:
            snapshot["install_info"] = {}
        with self._console_lock:
            snapshot["install_console"] = dict(self._console_state)
        return snapshot

    # ------------------------------------------------------------------
    # Fetch info
    # ------------------------------------------------------------------
    def fetch_info(self, url: str) -> dict:
        empty = {
            "title": None,
            "uploader": None,
            "duration_label": "",
            "thumbnail": None,
            "is_playlist": False,
            "count": None,
            "error": None,
        }
        clean_url = (url or "").strip()
        if not clean_url:
            return {**empty, "error": "Enter a video or playlist link first."}
        cmd = ytdlp_command()
        if not cmd:
            return {
                **empty,
                "error": "yt-dlp is not installed yet. Open Settings & Paths to install tools.",
            }
        is_playlist = _is_playlist_url(clean_url)
        info_template = _PLAYLIST_INFO_TEMPLATE if is_playlist else _INFO_TEMPLATE
        args = [*cmd, "--skip-download", "--no-warnings", "--print", info_template]
        if is_playlist:
            args.append("--flat-playlist")
        args += ["--", clean_url]

        def _log_tail(*outs) -> None:
            for out in outs:
                text_out = _decode_output(out)
                for line in text_out.splitlines()[-10:]:
                    stripped = line.strip()
                    if stripped:
                        self._log(stripped)

        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=120,
                **subprocess_no_window(),
            )
        except subprocess.TimeoutExpired as exc:
            stderr_text = _decode_output(getattr(exc, "stderr", None))
            stdout_text = _decode_output(
                getattr(exc, "stdout", None) or getattr(exc, "output", None)
            )
            error_line = _last_error_warning_line(stderr_text, stdout_text)
            _log_tail(stderr_text, stdout_text)
            if error_line:
                message = f"Could not fetch info (timed out after 120s): {error_line}"
            else:
                message = "Could not fetch info (timed out). Check the link and your connection."
            self._log(f"Fetch info failed: {message}")
            return {**empty, "error": message}
        except Exception as exc:
            message = f"Could not fetch info: {exc}"
            self._log(f"Fetch info failed: {message}")
            return {**empty, "error": message}

        parsed = _parse_info_output(_decode_output(getattr(result, "stdout", "")))
        if parsed is not None:
            count = parsed.get("count")
            clean_title = _str_or_none(parsed.get("title"))
            returncode = getattr(result, "returncode", 0)
            try:
                nonzero_exit = returncode is not None and int(returncode) != 0
            except Exception:
                nonzero_exit = bool(returncode)
            # A non-zero exit with no real title is a failure, not a success
            # with NA fields: fall through to the error-line handling below.
            if not (nonzero_exit and clean_title is None):
                if nonzero_exit:
                    _log_tail(getattr(result, "stderr", ""), getattr(result, "stdout", ""))
                return {
                    "title": clean_title,
                    "uploader": _str_or_none(parsed.get("uploader")),
                    "duration_label": parsed.get("duration_label") or "",
                    "thumbnail": _str_or_none(parsed.get("thumbnail")),
                    "is_playlist": bool(_is_playlist_url(clean_url) or (count and int(count) > 1)),
                    "count": count,
                    "error": None,
                }

        error_line = _last_error_warning_line(
            getattr(result, "stderr", ""), getattr(result, "stdout", "")
        )
        _log_tail(getattr(result, "stderr", ""), getattr(result, "stdout", ""))
        message = error_line or "Could not fetch info for that link."
        self._log(f"Fetch info failed: {message}")
        return {**empty, "error": message}

    # ------------------------------------------------------------------
    # Adding downloads + thumbnail meta
    # ------------------------------------------------------------------
    def add_download(self, payload: dict) -> dict:
        if getattr(self, "_onboarding_open", False):
            return {"error": "Finish the setup first: required tools are being installed."}
        if not isinstance(payload, dict):
            return {"error": "Invalid download request."}
        url = str(payload.get("url") or "").strip()
        if not url:
            return {"error": "Enter a video or playlist link first."}
        if not (url.startswith("http://") or url.startswith("https://")):
            return {"error": "Link must start with http:// or https://."}

        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in {"video", "playlist"}:
            mode = "playlist" if _is_playlist_url(url) else "video"

        start = _safe_int(payload.get("start"))
        end = _safe_int(payload.get("end"))
        if payload.get("start") not in (None, "") and (start is None or start < 1):
            return {"error": "Playlist start must be a whole number (1 or higher)."}
        if payload.get("end") not in (None, "") and (end is None or end < 1):
            return {"error": "Playlist end must be a whole number (1 or higher)."}
        if start is not None and end is not None and end < start:
            return {"error": "Stop must be greater than or equal to Start."}

        with self.lock:
            cfg = dict(self.config)
        quality = str(payload.get("quality") or cfg.get("quality", "1080")).strip().lower()
        if quality not in _ALLOWED_QUALITIES:
            quality = "1080"
        container = str(payload.get("container") or cfg.get("container", "mp4")).strip().lower()
        if container not in _ALLOWED_CONTAINERS:
            container = "mp4"
        save_raw = str(payload.get("save_dir") or cfg.get("last_folder") or "").strip()
        save_dir = Path(save_raw).expanduser() if save_raw else Path.home() / "Videos"
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return {
                "error": f"Save folder is not usable: {save_dir} ({exc}). "
                "Choose a writable folder."
            }
        try:
            if not save_dir.is_dir():
                return {
                    "error": f"Save folder is not usable: {save_dir} is not a folder. "
                    "Choose a writable folder."
                }
        except Exception as exc:
            return {
                "error": f"Save folder is not usable: {save_dir} ({exc}). "
                "Choose a writable folder."
            }

        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        title = str(info.get("title") or "").strip() or None
        thumb_url = str(info.get("thumbnail") or "").strip() or None
        is_playlist = bool(info.get("is_playlist")) or _is_playlist_url(url) or mode == "playlist"

        # A range means "download this slice of the playlist" even if the
        # requested mode was "video". A range on a plain single video is
        # ignored (no range stored, no playlist mode forced).
        has_range = start is not None or end is not None
        playlist_mode = mode == "playlist" or (is_playlist and has_range)
        item_mode = "playlist" if playlist_mode else "video"
        item_playlist_start = start if playlist_mode else None
        item_playlist_end = end if playlist_mode else None

        item = _Item(
            item_id=0,
            url=url,
            quality=quality,
            container=container,
            save_dir=save_dir,
            mode=item_mode,
            is_playlist=is_playlist or playlist_mode,
            playlist_start=item_playlist_start,
            playlist_end=item_playlist_end,
            open_after=bool(payload.get("open_after", cfg.get("open_after", False))),
            embed_thumbnail=bool(payload.get("embed_thumbnail", cfg.get("embed_thumbnail", False))),
            embed_subtitles=bool(payload.get("embed_subtitles", cfg.get("embed_subtitles", False))),
            title=title,
            added_at=datetime.now(),
        )
        with self.lock:
            item.item_id = self._next_id
            self._next_id += 1
            if playlist_mode:
                item.group_id = f"pl-{item.item_id}"
                item.playlist_folder = sanitize_path_component(
                    title or f"Playlist {item.item_id}"
                )
            self.items.append(item)
            self._item_by_id[item.item_id] = item
        self._log(f"Queued: {url}")
        self._start_meta_fetch(item, thumb_url)
        return {"ok": True, "id": item.item_id}

    def _start_meta_fetch(self, item: _Item, thumb_url: str | None) -> None:
        def worker() -> None:
            found_path = ""
            found_title = None
            if thumb_url:
                try:
                    found_path = self._download_thumb_url(item.url, thumb_url)
                except Exception as exc:
                    self._log(f"Thumbnail download failed: {exc}")
                    found_path = ""
            if not found_path:
                try:
                    found_path, found_title = self._fetch_thumb_via_ytdlp(item)
                except Exception as exc:
                    self._log(f"Thumbnail fetch failed: {exc}")
                    found_path = found_path or ""
            with self.lock:
                if found_title and not item.title:
                    item.title = found_title
                if found_path:
                    item.thumb_path = found_path

        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            pass

    def _download_thumb_url(self, page_url: str, thumb_url: str) -> str:
        key = hashlib.sha1(page_url.encode("utf-8")).hexdigest()[:16]
        suffix = Path(urllib.parse.urlparse(thumb_url).path).suffix.lower()
        if suffix not in _THUMB_MIME:
            suffix = ".jpg"
        if suffix == ".jpeg":
            suffix = ".jpg"
        request = urllib.request.Request(
            thumb_url, headers={"User-Agent": "Mozilla/5.0 (StreamGet/2.2)"}
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read()
        if not data:
            return ""
        dest = thumbs_dir() / f"{key}{suffix}"
        dest.write_bytes(data)
        return str(dest)

    def _fetch_thumb_via_ytdlp(self, item: _Item) -> tuple[str, str | None]:
        cmd = ytdlp_command()
        if not cmd:
            return "", None
        key = hashlib.sha1(item.url.encode("utf-8")).hexdigest()[:16]
        tdir = thumbs_dir()
        args = [
            *cmd,
            "--skip-download",
            "--no-playlist",
            "--write-thumbnail",
            "--no-progress",
            "-o",
            str(tdir / f"{key}.%(ext)s"),
            "--print",
            "%(title)s",
            "--",
            item.url,
        ]
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=90,
            **subprocess_no_window(),
        )
        title = None
        for line in (result.stdout or "").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("[") and "ERROR" not in cleaned:
                title = cleaned
                break
        candidates = sorted(p for p in tdir.glob(key + ".*") if p.is_file())
        pngs = [p for p in candidates if p.suffix.lower() == ".png"]
        chosen = pngs[0] if pngs else (candidates[0] if candidates else None)
        return (str(chosen) if chosen else ""), title

    # ------------------------------------------------------------------
    # Queue runner (sequential, one engine at a time)
    # ------------------------------------------------------------------
    def start_downloads(self):
        with self.lock:
            self._stop_all = False
            if self._active_id is None:
                self._start_next_locked()
        return {"ok": True}

    def _make_request(self, item: _Item):
        cmd = ytdlp_command()
        if not cmd:
            return None
        candidate_kwargs = dict(
            url=item.url,
            save_dir=item.save_dir,
            quality=item.quality,
            container=item.container,
            playlist_start=item.playlist_start,
            playlist_end=item.playlist_end,
            ytdlp_cmd=cmd,
            ffmpeg_path=find_ffmpeg(),
            js_runtime=deps.find_js_runtime(),
            embed_thumbnail=item.embed_thumbnail,
            embed_subtitles=item.embed_subtitles,
            no_playlist=(item.mode != "playlist"),
            cookies_from_browser=(self.config.get("cookies_browser") or None),
            playlist_folder=(
                (item.playlist_folder or None) if item.mode == "playlist" else None
            ),
        )
        # Compatibility: an older engine's DownloadRequest may not accept
        # every flag. Keep only the kwargs it actually declares (instead of
        # a blind TypeError retry that drops every flag), so supported
        # flags such as embed_thumbnail are never lost.
        allowed_fields: set[str] | None = None
        try:
            allowed_fields = {f.name for f in fields(DownloadRequest)}
        except Exception:
            try:
                params = inspect.signature(DownloadRequest).parameters
                if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                    allowed_fields = set(candidate_kwargs)
                else:
                    allowed_fields = set(params) - {"self"}
            except Exception:
                allowed_fields = None
        if allowed_fields is not None:
            candidate_kwargs = {
                key: value for key, value in candidate_kwargs.items() if key in allowed_fields
            }
        return DownloadRequest(**candidate_kwargs)

    @staticmethod
    def _call_download(engine, req, cancel_event, pause_event):
        try:
            params = inspect.signature(engine.download).parameters
        except Exception:
            params = {}
        if "pause_event" in params:
            return engine.download(req, cancel_event, pause_event)
        return engine.download(req, cancel_event)

    def _start_next_locked(self) -> None:
        if self._active_id is not None:
            return
        # Re-verify requirements immediately before starting an item. The
        # caller holds the lock; this check is the gate that keeps a
        # download from starting with a tool missing or unverified.
        first_candidate = None
        for candidate in self.items:
            if candidate.status in {"queued", "waiting"}:
                first_candidate = candidate
                break
        if first_candidate is None:
            self._active_engine = None
            return
        fresh_report = None
        try:
            fresh_report = deps.check_dependencies()
        except Exception:
            fresh_report = None
        if fresh_report is not None:
            self._dep_report = fresh_report
        if sys.platform.startswith("win"):
            try:
                self._webview2 = deps.check_webview2()
            except Exception:
                pass
        gate_ready, gate_missing = self._requirements_status()
        if not gate_ready:
            first_candidate.status = "queued"
            first_candidate.status_text = "Waiting for tools…"
            self._open_onboarding(gate_missing)
            return
        # Iterative loop (not recursion): a long queue of items that all
        # fail immediately (e.g. yt-dlp missing) must not grow the stack.
        while True:
            next_item = None
            for candidate in self.items:
                if candidate.status in {"queued", "waiting"}:
                    next_item = candidate
                    break
            if next_item is None:
                self._active_engine = None
                return

            item = next_item
            item.cancel_event = threading.Event()
            item.pause_event = _set_pause_event()
            pending_pause = bool(getattr(item, "pause_pending", False))
            item.pause_pending = False
            if pending_pause:
                # Consume a pause requested while queued/starting: the
                # engine's initial pause gate sees the cleared event.
                item.pause_event.clear()
            item.status = "paused" if pending_pause else "downloading"
            item.status_text = "Paused" if pending_pause else "Starting…"
            item.files = []
            item.errors = []
            item.percent = None
            item.speed = ""
            item.eta = ""
            item.current_file = ""
            self._active_id = item.item_id
            self._paused = pending_pause

            req = self._make_request(item)
            if req is None:
                self._log("yt-dlp was not found. Open Settings & Paths to install tools.")
                item.status = "failed"
                item.status_text = "yt-dlp not found. Run setup in Settings & Paths."
                item.errors = ["yt-dlp not found — run setup"]
                self._active_id = None
                self._active_engine = None
                if self._stop_all:
                    return
                continue

            item_id = item.item_id

            def on_event(event: Event) -> None:
                self._handle_engine_event(item_id, event)

            engine = DownloaderEngine(on_event)
            self._active_engine = engine
            cancel_event = item.cancel_event
            pause_event = item.pause_event

            def worker() -> None:
                try:
                    result = self._call_download(engine, req, cancel_event, pause_event)
                except Exception as exc:
                    self._fail_item(item_id, str(exc))
                    return
                self._finish_item(item_id, result)

            try:
                threading.Thread(target=worker, daemon=True).start()
            except Exception as exc:
                self._fail_item(item_id, str(exc))
            return

    @staticmethod
    def _entry_for_index(item: _Item, index: int | None) -> dict | None:
        if index is None:
            return None
        for entry in item.entries:
            if entry.get("index") == index:
                return entry
        return None

    @staticmethod
    def _find_entry_thumb(item: _Item, filepath: str) -> str:
        """Find a thumbnail image for a finished playlist entry file."""
        if not filepath:
            return ""
        try:
            video_path = Path(filepath)
            folder = item.save_dir / (item.playlist_folder or "")
            if not folder.exists():
                folder = video_path.parent
            stem = video_path.stem
            # Prefer an image with the same stem (yt-dlp writes sidecar thumbs).
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                candidate = folder / f"{stem}{ext}"
                if candidate.exists():
                    return str(candidate)
            # Fallback: any image containing the [video id] token from the filename.
            m = re.search(r"\[([^\[\]]+)\](?=\s*(?:\(|$))", stem)
            if m:
                vid = m.group(1)
                for p in sorted(folder.iterdir()):
                    if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"} and f"[{vid}]" in p.name:
                        return str(p)
        except Exception:
            return ""
        return ""

    def _progress_text(self, item: _Item, paused: bool | None = None) -> str:
        if paused is None:
            paused = item.status == "paused"
        parts: list[str] = []
        # Show "k of N" (range count) when a playlist item position is known.
        if item.playlist_index is not None:
            if item.playlist_count is not None:
                parts.append(f"{item.playlist_index} of {item.playlist_count}")
            else:
                parts.append(str(item.playlist_index))
        if item.percent is not None:
            try:
                parts.append(f"{item.percent:.0f}%")
            except Exception:
                pass
        if item.speed:
            parts.append(item.speed)
        parts.append(f"remaining {item.eta or '—'}")
        text = " · ".join(parts)
        return f"Paused · {text}" if paused else text

    def _handle_engine_event(self, item_id: int, event: Event) -> None:
        with self.lock:
            item = self._item_by_id.get(item_id)
            if item is None:
                return
            if event.type == "playlist_begin":
                index = event.playlist_index
                if index is not None:
                    item.current_entry = index
                    entry = self._entry_for_index(item, index)
                    if entry is None:
                        entry = {
                            "index": index,
                            "title": event.filename or "",
                            "status": "downloading",
                            "percent": None,
                            "speed": "",
                            "eta": "",
                            "filepath": "",
                            "error": None,
                            "thumb_path": "",
                        }
                        item.entries.append(entry)
                    else:
                        entry["title"] = event.filename or entry.get("title") or ""
                        entry["status"] = "downloading"
                        entry.setdefault("percent", None)
                        entry.setdefault("speed", "")
                        entry.setdefault("eta", "")
                        entry.setdefault("filepath", "")
                        entry.setdefault("error", None)
                        entry.setdefault("thumb_path", "")
            elif event.type == "progress":
                item.speed = event.speed or ""
                item.eta = event.eta or ""
                if event.percent is not None:
                    try:
                        item.percent = max(0.0, min(100.0, float(event.percent)))
                    except Exception:
                        item.percent = 0.0
                if event.filename:
                    item.current_file = event.filename
                item.status = (
                    "paused" if self._paused and self._active_id == item_id else "downloading"
                )
                if item.percent is not None or item.speed or item.eta:
                    item.status_text = self._progress_text(item, paused=item.status == "paused")
                else:
                    item.status_text = "Paused" if item.status == "paused" else "Downloading…"
                if item.current_entry is not None:
                    entry = self._entry_for_index(item, item.current_entry)
                    if entry is not None:
                        entry["percent"] = item.percent
                        entry["speed"] = item.speed
                        entry["eta"] = item.eta
                        if item.status == "paused":
                            entry["status"] = "downloading"
            elif event.type == "playlist_item":
                # Map the absolute playlist index to "k of N" within the
                # selected range. N is the range count (not the full playlist).
                start = item.playlist_start or 1
                total = event.playlist_count
                stop = item.playlist_end
                if stop is not None:
                    n = stop - start + 1
                    if total is not None:
                        n = min(stop, total) - start + 1
                elif total is not None:
                    n = total - start + 1
                else:
                    n = None
                n = max(0, n) if n is not None else None
                k = event.playlist_index - start + 1 if event.playlist_index is not None else None
                item.playlist_index = k
                item.playlist_count = n
                # Do not touch percent/errors/status here; the next progress
                # event (or the existing status) renders the updated text.
            elif event.type == "log":
                if event.message:
                    self._log(event.message)
            elif event.type == "error":
                message = event.message or "Download error"
                item.errors.append(message)
                if item.current_entry is not None:
                    entry = self._entry_for_index(item, item.current_entry)
                    if entry is not None and not entry.get("filepath"):
                        entry["error"] = message
                        entry["status"] = "failed"
                self._log(message)
            elif event.type == "file_finished":
                if event.filepath:
                    item.files.append(event.filepath)
                    name = event.filename or Path(event.filepath).name
                    item.current_file = name
                    item.status_text = name
                    if item.current_entry is not None:
                        entry = self._entry_for_index(item, item.current_entry)
                        if entry is not None:
                            entry["filepath"] = event.filepath
                            entry["status"] = "done"
                            entry["percent"] = 100.0
                            entry["error"] = None
                            entry["thumb_path"] = self._find_entry_thumb(item, event.filepath)
                            if not entry.get("title"):
                                entry["title"] = name
                    self._log(f"File finished: {name}")
            elif event.type == "finished":
                if event.message:
                    self._log(event.message)

    def _fail_item(self, item_id: int, error: str) -> None:
        with self.lock:
            item = self._item_by_id.get(item_id)
            if item is None:
                return
            item.errors.append(error)
            item.status = "failed"
            item.status_text = _shorten(error, 120)
            self._log(f"Download failed: {error}")
            if self._active_id == item_id:
                self._active_id = None
                self._active_engine = None
                self._paused = False
                if not self._stop_all:
                    self._start_next_locked()

    def _finish_item(self, item_id: int, result: Any) -> None:
        # Phase 1 (under lock): update item state, snapshot everything the
        # history/open I/O needs, and advance the queue. Disk I/O and
        # open_path() happen in phase 2, after the lock is released, so the
        # global lock is never held across them.
        history_item: _Item | None = None
        history_status: str | None = None
        path_to_open: str | None = None
        with self.lock:
            item = self._item_by_id.get(item_id)
            if item is None:
                if self._active_id == item_id:
                    self._active_id = None
                    self._active_engine = None
                    self._paused = False
                return

            try:
                result_files = list(getattr(result, "files", []) or [])
            except Exception:
                result_files = []
            try:
                result_errors = list(getattr(result, "errors", []) or [])
            except Exception:
                result_errors = []

            # Result files are authoritative (resolved actual paths).
            item.files = result_files
            for err in result_errors:
                if err and err not in item.errors:
                    item.errors.append(err)

            cancelled = any("cancelled" in str(e).lower() for e in item.errors) or (
                getattr(result, "returncode", None) is None
                and not getattr(result, "ok", False)
                and item.cancel_event.is_set()
            )
            ok = bool(getattr(result, "ok", False))
            succeeded = int(getattr(result, "succeeded", 0) or 0)

            # A failed (not cancelled, nothing succeeded) download while a
            # required tool is now missing was interrupted by the tool
            # disappearing, not by a bad link/file: park it as waiting so
            # recovery can retry it instead of failing it permanently.
            waiting_for_tools = False
            if not ok and not cancelled and succeeded == 0:
                try:
                    tools_present, _tools_missing = self._requirements_present_fast()
                except Exception:
                    tools_present = True
                if not tools_present:
                    waiting_for_tools = True

            if waiting_for_tools:
                item.status = "waiting"
                item.status_text = "Waiting for tools…"
            elif cancelled and not ok:
                item.status = "cancelled"
                first_err = item.errors[0] if item.errors else "Cancelled"
                item.status_text = _shorten(first_err, 120) or "Cancelled"
            elif ok:
                item.status = "done"
                if succeeded == 1 and item.files:
                    item.status_text = Path(item.files[0]).name
                    item.current_file = item.status_text
                else:
                    item.status_text = f"Done — {succeeded} file(s) downloaded"
                history_status = "completed"
                if item.open_after and succeeded == 1 and item.files:
                    path_to_open = item.files[0]
            elif succeeded > 0 and not ok:
                item.status = "completed_with_errors"
                first_err = item.errors[0] if item.errors else "Some items failed"
                item.status_text = f"Completed with errors — {_shorten(first_err, 70)}"
                history_status = "completed_with_errors"
            else:
                item.status = "failed"
                first_err = item.errors[0] if item.errors else "Download failed"
                item.status_text = _shorten(first_err, 120)

            # Playlist per-entry finalization: keep the group outcome truthful.
            # A single failed video never fails the whole playlist when others
            # succeeded (the existing completed_with_errors branch above).
            if item.mode == "playlist" and item.entries:
                if cancelled and not ok:
                    final_entry_status = "failed"
                elif waiting_for_tools:
                    final_entry_status = "waiting"
                elif ok:
                    final_entry_status = "done"
                else:
                    final_entry_status = "failed"
                for entry in item.entries:
                    if entry.get("status") == "downloading":
                        entry["status"] = final_entry_status
                        if final_entry_status == "done":
                            entry["percent"] = 100.0
                        elif final_entry_status == "failed" and not entry.get("error"):
                            entry["error"] = item.errors[0] if item.errors else "Download failed"

            if item.status in {"done", "completed_with_errors"}:
                item.percent = 100.0

            if history_status is not None:
                history_item = copy.copy(item)
                history_item.files = list(item.files)
                history_item.errors = list(item.errors)

            was_active = self._active_id == item_id
            if was_active:
                self._active_id = None
                self._active_engine = None
                self._paused = False
                # Waiting items are not complete: do not advance the queue
                # as if this item finished. Recovery requeues and retries it.
                if not self._stop_all and not waiting_for_tools:
                    self._start_next_locked()

        # Phase 2 (lock released): history writes (disk I/O) and opening the
        # downloaded file. Uses only the snapshot taken under the lock.
        if history_item is not None and history_status is not None:
            try:
                self._record_history_locked(history_item, status=history_status)
            except Exception:
                pass
        if path_to_open is not None:
            try:
                open_path(path_to_open)
            except Exception as exc:
                self._log(f"Could not open downloaded file: {exc}")

    def _record_history_locked(self, item: _Item, *, status: str) -> None:
        # Playlist items are recorded as a single grouped history entry.
        if item.mode == "playlist":
            total_size = 0
            for path_str in item.files:
                try:
                    path = Path(path_str)
                    if path.exists():
                        total_size += path.stat().st_size
                except Exception:
                    pass
            files = list(item.files)
            entry = {
                "url": item.url,
                "title": item.title or item.playlist_folder or f"Playlist {item.item_id}",
                "filepath": files[0] if files else "",
                "files": files,
                "entries": [dict(e) for e in item.entries],
                "quality": item.quality,
                "status": status,
                "size_bytes": total_size,
                "downloaded_at": datetime.now(timezone.utc).isoformat(),
                "thumb_path": item.thumb_path or "",
                "is_playlist": True,
                "group_id": item.group_id or f"pl-{item.item_id}",
                "playlist_folder": item.playlist_folder or "",
                "playlist_start": item.playlist_start,
                "playlist_end": item.playlist_end,
            }
            try:
                add_history(entry)
            except Exception:
                pass
            return

        for path_str in item.files:
            try:
                path = Path(path_str)
                size_bytes = path.stat().st_size if path.exists() else 0
            except Exception:
                size_bytes = 0
            entry = {
                "url": item.url,
                "title": item.title or Path(path_str).stem,
                "filepath": str(path_str),
                "quality": item.quality,
                "status": status,
                "size_bytes": size_bytes,
                "downloaded_at": datetime.now(timezone.utc).isoformat(),
                "thumb_path": item.thumb_path or "",
                "is_playlist": bool(item.is_playlist),
            }
            try:
                add_history(entry)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Per-item controls
    # ------------------------------------------------------------------
    def pause_item(self, item_id: int) -> bool:
        with self.lock:
            item = self._item_by_id.get(item_id)
            if item is None:
                return False
            if self._active_id != item_id:
                # Queued (not started yet): remember the pause request so
                # _start_next_locked consumes it (cleared pause_event hits
                # the engine's initial pause gate) instead of losing it.
                if item.status == "queued":
                    item.pause_pending = True
                    item.status_text = "Paused"
                    self._log("Download paused.")
                    return True
                return False
            if self._paused:
                return True
            engine = self._active_engine
            ok = False
            if engine is not None:
                try:
                    ok = bool(engine.pause())
                except Exception:
                    ok = False
            if not ok and engine is not None and getattr(engine, "pause_supported", True) is False:
                self._log("Pause is not supported on this system for this download.")
                return False
            # Engine pause() returns False when the download is still
            # starting (no process / pause event not registered yet).
            # Clearing item.pause_event consumes the request: it is the
            # very event the engine registers, and its initial pause gate
            # waits on it before spawning yt-dlp.
            self._paused = True
            item.pause_event.clear()
            item.status = "paused"
            item.status_text = (
                self._progress_text(item, paused=True)
                if (item.percent is not None or item.speed or item.eta)
                else "Paused"
            )
            self._log("Download paused.")
            return True

    def resume_item(self, item_id: int) -> bool:
        with self.lock:
            item = self._item_by_id.get(item_id)
            if item is None:
                return False
            if self._active_id != item_id:
                if getattr(item, "pause_pending", False):
                    item.pause_pending = False
                    item.status_text = "Queued"
                    self._log("Download resumed.")
                    return True
                return False
            if not self._paused:
                return True
            engine = self._active_engine
            ok = False
            if engine is not None:
                try:
                    ok = bool(engine.resume())
                except Exception:
                    ok = False
            if not ok and engine is not None and getattr(engine, "resume_supported", True) is False:
                return False
            # Still starting (engine has not registered its pause event
            # yet): setting item.pause_event is enough -- it is the event
            # the engine will register and wait on.
            self._paused = False
            item.pause_event.set()
            item.status = "downloading"
            item.status_text = (
                self._progress_text(item, paused=False)
                if (item.percent is not None or item.speed or item.eta)
                else "Downloading…"
            )
            self._log("Download resumed.")
            return True

    def cancel_item(self, item_id: int) -> bool:
        with self.lock:
            if self._active_id != item_id:
                return False
            item = self._item_by_id.get(item_id)
            if item is None:
                return False
            item.cancel_event.set()
            if self._paused and self._active_engine is not None:
                try:
                    self._active_engine.resume()
                except Exception:
                    pass
                item.pause_event.set()
                self._paused = False
            self._log(f"Cancel requested: {item.url}")
            return True

    def remove_item(self, item_id: int) -> bool:
        with self.lock:
            if self._active_id == item_id:
                return False
            item = self._item_by_id.pop(item_id, None)
            if item is None:
                return False
            self.items = [i for i in self.items if i.item_id != item_id]
            return True

    def retry_item(self, item_id: int) -> bool:
        with self.lock:
            item = self._item_by_id.get(item_id)
            if item is None or self._active_id == item_id:
                return False
            if item.status not in {"failed", "cancelled"}:
                return False
            item.status = "queued"
            item.status_text = "Queued"
            item.files = []
            item.errors = []
            item.percent = None
            item.speed = ""
            item.eta = ""
            item.current_file = ""
            item.cancel_event = threading.Event()
            item.pause_event = _set_pause_event()
            item.pause_pending = False
            self._stop_all = False
            if self._active_id is None:
                self._start_next_locked()
            return True

    def pause_all(self) -> bool:
        with self.lock:
            if self._active_id is None:
                return False
            return self.pause_item(self._active_id)

    def cancel_all(self) -> bool:
        with self.lock:
            self._stop_all = True
            if self._active_id is None:
                self._log("Stop requested. No active download.")
                return False
            return self.cancel_item(self._active_id)

    # ------------------------------------------------------------------
    # Files, folders, thumbnails, history
    # ------------------------------------------------------------------
    def browse_folder(self) -> str | None:
        window = self._window
        if window is None:
            return None
        try:
            import webview

            result = window.create_file_dialog(webview.FOLDER_DIALOG)
        except Exception as exc:
            self._log(f"Could not open folder picker: {exc}")
            return None
        if not result:
            return None
        try:
            path = str(result[0])
        except Exception:
            return None
        with self.lock:
            try:
                self.config = update_config(last_folder=path)
            except Exception:
                pass
        self._log(f"Save folder set to: {path}")
        return path

    def open_any(self, path: str) -> dict:
        if not path:
            return {"error": "No path given."}
        target = Path(str(path)).expanduser()
        if not target.exists():
            return {"error": f"File not found: {path}"}
        try:
            open_path(target)
        except Exception as exc:
            return {"error": str(exc)}
        return {"ok": True}

    def open_path_api(self, path: str) -> dict:
        return self.open_any(path)

    def open_playlist_folder(self, item_id: int) -> dict:
        with self.lock:
            item = self._item_by_id.get(int(item_id))
            if item is None:
                return {"error": "Playlist not found."}
            if not item.is_playlist and item.mode != "playlist":
                return {"error": "This item is not a playlist."}
            folder = item.save_dir / (
                item.playlist_folder
                or sanitize_path_component(item.title or f"Playlist {item.item_id}")
            )
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return {"error": f"Could not create playlist folder: {exc}"}
        ok = bool(open_path(str(folder)))
        if not ok:
            return {"error": "Could not open the playlist folder."}
        return {"ok": True}

    def retry_failed_items(self, item_id: int) -> dict:
        with self.lock:
            item = self._item_by_id.get(int(item_id))
            if item is None:
                return {"error": "Playlist not found."}
            if self._active_id == item_id or item.status in {"downloading", "paused"}:
                return {"error": "Cannot retry while the playlist is active."}
            failed = [
                e for e in item.entries
                if isinstance(e, dict) and e.get("status") == "failed"
            ]
            if not failed:
                return {"error": "No failed items to retry."}
            for e in failed:
                e["status"] = "queued"
                e["error"] = None
            # Clear item-level error state so the re-run reflects the new attempt.
            item.errors = []
            item.status = "queued"
            item.status_text = "Queued"
            item.cancel_event = threading.Event()
            item.pause_event = _set_pause_event()
            item.pause_pending = False
            item.current_entry = None
            item.percent = None
            item.speed = ""
            item.eta = ""
            self._stop_all = False
            retried = len(failed)
            if self._active_id is None:
                self._start_next_locked()
        return {"ok": True, "retried": retried}

    def get_thumb(self, path: str) -> str | None:
        if not path:
            return None
        try:
            resolved = Path(str(path)).expanduser().resolve()
            base = thumbs_dir().resolve()
            resolved.relative_to(base)
        except Exception:
            return None
        mime = _THUMB_MIME.get(resolved.suffix.lower())
        if mime is None:
            return None
        try:
            if not resolved.is_file():
                return None
            data = resolved.read_bytes()
        except Exception:
            return None
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def clear_history_api(self):
        try:
            clear_history()
        except Exception:
            pass
        self._log("History cleared.")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Settings / theme
    # ------------------------------------------------------------------
    def set_theme(self, theme: str):
        clean = str(theme or "").strip().lower()
        if clean not in {"light", "dark"}:
            with self.lock:
                return str(self.config.get("theme", "system"))
        with self.lock:
            try:
                self.config = update_config(theme=clean)
            except Exception:
                self.config = {**self.config, "theme": clean}
        return clean

    def finish_onboarding(self) -> dict:
        requirements_ready, _missing = self._requirements_status()
        if not requirements_ready:
            return {"ok": False, "error": "Required tools are not ready yet."}
        with self.lock:
            try:
                self.config = update_config(onboarded=True)
            except Exception:
                self.config = {**self.config, "onboarded": True}
        self._close_onboarding()
        return {"ok": True, "onboarded": True}

    def save_settings(self, payload: dict):
        if not isinstance(payload, dict):
            return {"error": "Invalid settings."}
        updates: dict[str, Any] = {}
        if "quality" in payload:
            quality = str(payload.get("quality") or "").strip().lower()
            if quality in _ALLOWED_QUALITIES:
                updates["quality"] = quality
        if "container" in payload:
            container = str(payload.get("container") or "").strip().lower()
            if container in _ALLOWED_CONTAINERS:
                updates["container"] = container
        if "last_folder" in payload:
            folder = str(payload.get("last_folder") or "").strip()
            if folder:
                updates["last_folder"] = folder
        for key in ("open_after", "embed_thumbnail", "embed_subtitles"):
            if key in payload:
                updates[key] = bool(payload.get(key))
        if "theme" in payload:
            theme_value = str(payload.get("theme") or "").strip().lower()
            if theme_value in {"light", "dark"}:
                updates["theme"] = theme_value
        if "cookies_browser" in payload:
            cookies_value = str(payload.get("cookies_browser") or "").strip().lower()
            if cookies_value in _ALLOWED_COOKIES_BROWSERS:
                updates["cookies_browser"] = cookies_value
        with self.lock:
            if updates:
                try:
                    self.config = update_config(**updates)
                except Exception:
                    self.config = {**self.config, **updates}
            config_out = self._config_snapshot()
        return {"ok": True, "config": config_out}

    # ------------------------------------------------------------------
    # Dependency check + tool installation
    # ------------------------------------------------------------------
    def _requirements_status(self) -> tuple[bool, list[str]]:
        """Verified readiness from the latest dep report.

        Ready only when ytdlp, ffmpeg, js_runtime and webview were all
        found (their version probes exited 0). On Windows webview2 must
        also be True. Python/tkinter are informational, not requirements.
        With no report yet the gate has not been verified: not ready,
        with no missing names to list.
        """
        report = getattr(self, "_dep_report", None)
        if report is None:
            return (False, [])
        missing: list[str] = []
        for field_name in ("ytdlp", "ffmpeg", "js_runtime", "webview"):
            status = getattr(report, field_name, None)
            if isinstance(status, bool):
                found = status
            else:
                found = bool(getattr(status, "found", False))
            if not found:
                missing.append(field_name)
        if sys.platform.startswith("win") and getattr(self, "_webview2", None) is not True:
            missing.append("webview2")
        return (not missing, missing)

    def _requirements_present_fast(self) -> tuple[bool, list[str]]:
        """Existence-only readiness check (no version subprocesses).

        Used after a failed download to detect a tool that disappeared
        mid-download quickly.
        """
        missing: list[str] = []
        # yt-dlp: honour a web_api-level patch of ytdlp_command, else deps.
        try:
            module_cmd_fn = globals().get("ytdlp_command")
            if module_cmd_fn is not None and module_cmd_fn is not _ORIGINAL_YTDLP_COMMAND:
                cmd = module_cmd_fn()
            else:
                cmd = deps.ytdlp_command()
        except Exception:
            cmd = None
        ytdlp_present = False
        if cmd:
            first = cmd[0] if isinstance(cmd, (list, tuple)) else cmd
            first_text = str(first or "")
            if first_text:
                try:
                    if Path(first_text).exists():
                        ytdlp_present = True
                    elif "/" not in first_text and "\\" not in first_text:
                        # A bare command name: ytdlp_command() only returns
                        # it when it resolved the tool, so treat as present.
                        ytdlp_present = True
                except Exception:
                    ytdlp_present = False
        if not ytdlp_present:
            missing.append("ytdlp")
        # ffmpeg: honour a web_api-level patch of find_ffmpeg, else deps.
        try:
            module_ffmpeg_fn = globals().get("find_ffmpeg")
            if module_ffmpeg_fn is not None and module_ffmpeg_fn is not _ORIGINAL_FIND_FFMPEG:
                ffmpeg_path = module_ffmpeg_fn()
            else:
                ffmpeg_path = deps.find_ffmpeg()
        except Exception:
            ffmpeg_path = None
        if not ffmpeg_path:
            missing.append("ffmpeg")
        try:
            js_runtime = deps.find_js_runtime()
        except Exception:
            js_runtime = None
        if not js_runtime:
            missing.append("js_runtime")
        try:
            webview_present = bool(deps.webview_available())
        except Exception:
            webview_present = False
        if not webview_present:
            missing.append("webview")
        if sys.platform.startswith("win") and getattr(self, "_webview2", None) is not True:
            missing.append("webview2")
        return (not missing, missing)

    def _open_onboarding(self, missing=None) -> None:
        if missing is None:
            _ready, missing = self._requirements_status()
        if isinstance(missing, str):
            missing_list = [missing] if missing else []
        else:
            missing_list = list(missing) if missing else []
        with self.lock:
            self._onboarding_open = True
        if missing_list:
            self._log(f"Required tools are missing: {', '.join(missing_list)}.")
        else:
            self._log("Required tools are missing.")
        with self.lock:
            install_running = bool(self.install_state.get("running"))
        if not install_running:
            self.start_install()

    def _close_onboarding(self) -> None:
        with self.lock:
            self._onboarding_open = False

    def _requirements_lost(self, missing) -> None:
        if isinstance(missing, str):
            missing_list = [missing] if missing else []
        else:
            missing_list = list(missing) if missing else []
        with self.lock:
            if getattr(self, "_onboarding_open", False):
                # Gate already open: just ensure an install is running.
                if not self.install_state.get("running"):
                    self.start_install()
                return
            self._onboarding_open = True
            active_id = self._active_id
            if active_id is not None:
                item = self._item_by_id.get(active_id)
                if item is not None:
                    already_gate_paused = getattr(self, "_gate_paused_item", None) == active_id
                    user_paused = bool(self._paused) and not already_gate_paused
                    engine = self._active_engine
                    if engine is not None and getattr(engine, "pause_supported", True):
                        try:
                            engine.pause()
                        except Exception:
                            pass
                    try:
                        item.pause_event.clear()
                    except Exception:
                        pass
                    if not user_paused:
                        self._gate_paused_item = active_id
                        self._paused = True
                    item.status = "waiting"
                    item.status_text = "Waiting for tools…"
            if not self.install_state.get("running"):
                self.start_install()
            self._log(
                f"Required tools are missing: {', '.join(missing_list)}. Reinstalling."
                if missing_list
                else "Required tools are missing. Reinstalling."
            )

    def _requirements_recovered(self) -> None:
        with self.lock:
            gate_was_open = bool(getattr(self, "_onboarding_open", False))
            gate_item_id = getattr(self, "_gate_paused_item", None)
            waiting_items = [item for item in self.items if item.status == "waiting"]
            if not gate_was_open and gate_item_id is None and not waiting_items:
                return
            self._close_onboarding()
            should_start_next = False
            if gate_item_id is not None:
                self._gate_paused_item = None
                gate_item = self._item_by_id.get(gate_item_id)
                if gate_item is not None:
                    if self._active_id == gate_item_id:
                        if self._paused or gate_item.status in {"waiting", "paused"}:
                            engine = self._active_engine
                            if engine is not None:
                                try:
                                    engine.resume()
                                except Exception:
                                    pass
                            try:
                                gate_item.pause_event.set()
                            except Exception:
                                pass
                            self._paused = False
                            gate_item.status = "downloading"
                            gate_item.status_text = (
                                self._progress_text(gate_item, paused=False)
                                if (gate_item.percent is not None or gate_item.speed or gate_item.eta)
                                else "Downloading…"
                            )
                        elif gate_item.status == "waiting":
                            gate_item.status = "queued"
                            gate_item.status_text = "Queued"
                    elif gate_item.status in {"waiting", "paused"}:
                        gate_item.status = "queued"
                        gate_item.status_text = "Queued"
                        should_start_next = True
            # Requeue any other waiting items (for example one parked by
            # _finish_item when its tool vanished). An item the user
            # paused themselves stays paused and is not resumed.
            for waiting_item in waiting_items:
                if gate_item_id is not None and waiting_item.item_id == gate_item_id:
                    continue
                if self._active_id == waiting_item.item_id:
                    if self._paused:
                        waiting_item.status = "paused"
                        waiting_item.status_text = (
                            self._progress_text(waiting_item, paused=True)
                            if (waiting_item.percent is not None or waiting_item.speed or waiting_item.eta)
                            else "Paused"
                        )
                    elif waiting_item.status == "waiting":
                        waiting_item.status = "downloading"
                    continue
                if waiting_item.status == "waiting":
                    waiting_item.status = "queued"
                    waiting_item.status_text = "Queued"
                    should_start_next = True
            self._log("All required tools are ready again.")
            if should_start_next and self._active_id is None and any(
                item.status == "queued" for item in self.items
            ):
                self._start_next_locked()

    def _requirements_tick(self) -> None:
        with self.lock:
            if self.install_state.get("running"):
                return
        try:
            report = deps.check_dependencies()
        except Exception as exc:
            self._log(f"Requirements check failed: {exc}")
            return
        if report is None:
            return
        webview2_value = None
        try:
            checker = getattr(deps, "check_webview2", None)
            if callable(checker):
                webview2_value = checker()
        except Exception:
            webview2_value = None
        with self.lock:
            self._dep_report = report
            self._webview2 = webview2_value
            ready, missing = self._requirements_status()
        if ready:
            self._requirements_recovered()
        else:
            self._requirements_lost(missing)

    def _requirements_watcher_loop(self) -> None:
        while not self._requirements_stop.is_set():
            try:
                self._requirements_tick()
            except Exception as exc:
                try:
                    self._log(f"Requirements watcher failed: {exc}")
                except Exception:
                    pass
            self._requirements_stop.wait(self._REQUIREMENTS_POLL_SECONDS)

    def start_requirements_watcher(self):
        with self.lock:
            thread = getattr(self, "_requirements_thread", None)
            if thread is not None:
                try:
                    if thread.is_alive():
                        return thread
                except Exception:
                    return thread
            stop_event = getattr(self, "_requirements_stop", None)
            if stop_event is None:
                stop_event = threading.Event()
                self._requirements_stop = stop_event
            stop_event.clear()
            thread = threading.Thread(target=self._requirements_watcher_loop, daemon=True)
            self._requirements_thread = thread
        thread.start()
        return thread

    def stop_requirements_watcher(self) -> None:
        stop_event = getattr(self, "_requirements_stop", None)
        if stop_event is not None:
            stop_event.set()
        with self.lock:
            self._requirements_thread = None

    def retry_install(self) -> dict:
        with self.lock:
            try:
                self.install_state["error"] = None
            except Exception:
                pass
        self.start_install()
        return {"ok": True}

    def start_dep_check(self) -> None:
        with self.lock:
            if self._dep_checking:
                return
            self._dep_checking = True

        def worker() -> None:
            report = None
            error_text = ""
            try:
                report = deps.check_dependencies()
            except Exception as exc:
                error_text = str(exc)
            webview2_value = None
            try:
                checker = getattr(deps, "check_webview2", None)
                if callable(checker):
                    webview2_value = checker()
            except Exception:
                webview2_value = None
            with self.lock:
                if report is not None:
                    self._dep_report = report
                self._webview2 = webview2_value
                self._dep_checking = False
            if error_text:
                self._log(f"Dependency check failed: {error_text}")
            elif report is not None:
                check_ready, check_missing = self._requirements_status()
                if check_ready:
                    self._log("Dependency check: python, yt-dlp, ffmpeg and webview are available.")
                    self._close_onboarding()
                else:
                    self._log("Dependency check: some tools are missing. Open Settings & Paths.")
                    self._open_onboarding(check_missing)

        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            with self.lock:
                self._dep_checking = False

    def start_install(self) -> None:
        with self.lock:
            if self.install_state.get("running"):
                return
            self._install_cancel.clear()
            self.install_state = {
                "running": True,
                "percent": None,
                "message": "Installing tools…",
                "error": None,
                "done": False,
            }
            report = self._dep_report
        cancel_event = self._install_cancel

        def cb(percent, msg) -> None:
            with self.lock:
                if percent is not None:
                    try:
                        self.install_state["percent"] = max(0, min(100, int(percent)))
                    except Exception:
                        pass
                if msg:
                    self.install_state["message"] = str(msg)
            if msg:
                self._log(str(msg))

        def worker() -> None:
            error_text: str | None = None
            try:
                # 0. Install pywebview stack if missing.
                if not deps.webview_available():
                    cb(None, "Installing interface libraries…")
                    deps.install_webview_stack(cb, cancel_event.is_set)

                current_report = report
                if current_report is None:
                    current_report = deps.check_dependencies()
                    with self.lock:
                        self._dep_report = current_report

                if os.name == "nt":
                    checker = getattr(deps, "check_webview2", None)
                    if callable(checker) and checker() is False:
                        installer = getattr(deps, "install_webview2_runtime", None)
                        if not callable(installer):
                            raise RuntimeError("WebView2 installer is not available.")
                        cb(None, "Installing Microsoft Edge WebView2 Runtime…")
                        installer(cb, cancel_event.is_set)

                missing = any(
                    not getattr(getattr(current_report, field_name, None), "found", False)
                    for field_name in ("ytdlp", "ffmpeg", "js_runtime")
                )
                unverified: list[str] = []
                for field_name, fn_name in (
                    ("ytdlp", "install_ytdlp"),
                    ("ffmpeg", "install_ffmpeg"),
                    ("js_runtime", "install_js_runtime"),
                ):
                    status = getattr(current_report, field_name, None)
                    if status is not None and getattr(status, "found", False):
                        version = getattr(status, "version", None)
                        if version is None or str(version).strip() == "":
                            unverified.append(fn_name)

                if missing:
                    deps.install_missing(current_report, cb, cancel_event.is_set)
                    # install_missing() only handles yt-dlp/ffmpeg; install
                    # the JavaScript runtime in the same run when missing.
                    js_status = getattr(current_report, "js_runtime", None)
                    if js_status is None or not getattr(js_status, "found", False):
                        if cancel_event.is_set():
                            raise RuntimeError("Download cancelled.")
                        deps.install_js_runtime(cb, cancel_event.is_set)
                for fn_name in unverified:
                    if cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
                    getattr(deps, fn_name)(cb, cancel_event.is_set)

                if cancel_event.is_set():
                    raise RuntimeError("Download cancelled.")

                with self.lock:
                    self.install_state = {
                        "running": False,
                        "percent": 100,
                        "message": "All tools ready.",
                        "error": None,
                        "done": True,
                    }
                self._log("All tools ready.")
            except Exception as exc:
                error_text = str(exc) or "Install failed."
                with self.lock:
                    self.install_state = {
                        "running": False,
                        "percent": self.install_state.get("percent"),
                        "message": error_text,
                        "error": error_text,
                        "done": False,
                    }
                self._log(error_text)
            finally:
                with self.lock:
                    if self.install_state.get("running"):
                        self.install_state["running"] = False
            self.start_dep_check()

        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception as exc:
            with self.lock:
                self.install_state = {
                    "running": False,
                    "percent": None,
                    "message": str(exc),
                    "error": str(exc),
                    "done": False,
                }

    def cancel_install(self) -> None:
        self._install_cancel.set()
        self._log("Cancelling install…")

    # ------------------------------------------------------------------
    # Install console (PowerShell / repair tools)
    # ------------------------------------------------------------------
    def _console_append(self, line: str) -> None:
        text = str(line).rstrip("\n").rstrip("\r")
        with self._console_lock:
            self._console_lines.append(text)
            excess = len(self._console_lines) - 800
            if excess > 0:
                del self._console_lines[:excess]
        self._log(text)

    def get_install_console(self, offset: int = 0) -> dict:
        try:
            start = int(offset)
        except Exception:
            start = 0
        if start < 0:
            start = 0
        with self._console_lock:
            lines = list(self._console_lines)
            total = len(lines)
        if start > total:
            start = 0
        return {"lines": lines[start:], "total": total}

    def clear_install_console(self) -> dict:
        with self._console_lock:
            self._console_lines = []
        return {"ok": True}

    def open_powershell(self) -> dict:
        try:
            if not sys.platform.startswith("win"):
                return {"error": "PowerShell is only available on Windows."}
            install_dir = _install_dir()
            try:
                install_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
            subprocess.Popen(
                ["powershell", "-NoExit", "-Command", f'Set-Location -LiteralPath "{install_dir}"'],
                creationflags=creationflags,
            )
            return {"ok": True}
        except Exception as exc:
            return {"error": str(exc)}

    def repair_tools(self) -> dict:
        try:
            with self._console_lock:
                if self._console_state.get("running"):
                    return {"error": "Another install is already running."}
                self._console_state = {"running": True, "command": "Repairing tools...", "done": False, "error": None}
            cancel_event = threading.Event()

            def worker() -> None:
                try:
                    report = deps.check_dependencies()
                    targets: list[tuple[str, str]] = []
                    for field_name, fn_name in (("ytdlp", "install_ytdlp"), ("ffmpeg", "install_ffmpeg")):
                        status = getattr(report, field_name, None)
                        if status is None:
                            targets.append((field_name, fn_name))
                            continue
                        version = getattr(status, "version", None)
                        if (not getattr(status, "found", False)) or (version is None or str(version).strip() == ""):
                            targets.append((field_name, fn_name))

                    if not targets:
                        self._console_append("No tool repair needed.")

                    for field_name, fn_name in targets:
                        with self._console_lock:
                            self._console_state["command"] = f"Repairing {field_name}..."
                        self._console_append(f"Repairing {field_name}...")

                        def cb(percent, msg, _name=field_name):
                            prefix = "" if percent is None else str(percent)
                            line = f"{prefix} {msg}".strip()
                            if line:
                                self._console_append(line)

                        getattr(deps, fn_name)(cb, cancel_event.is_set)

                    self._console_append("Repair finished.")
                except Exception as exc:
                    err = str(exc) or "Repair failed."
                    self._console_append(err)
                    with self._console_lock:
                        self._console_state["error"] = err
                finally:
                    with self._console_lock:
                        self._console_state["running"] = False
                        self._console_state["done"] = True

            threading.Thread(target=worker, daemon=True).start()
            return {"started": True}
        except Exception as exc:
            return {"error": str(exc)}

    def update_ytdlp(self) -> dict:
        """Explicitly (re)install the latest yt-dlp, even if one is present.

        Unlike repair_tools(), this never skips based on the currently
        installed version: an old-but-working yt-dlp can fail downloads
        (e.g. YouTube HTTP 403s fixed in newer releases), so refreshing it
        must be possible on demand.
        """
        try:
            with self._console_lock:
                if self._console_state.get("running"):
                    return {"error": "Another install is already running."}
                self._console_state = {"running": True, "command": "Updating yt-dlp...", "done": False, "error": None}
            cancel_event = threading.Event()

            def worker() -> None:
                try:
                    def cb(percent, msg):
                        prefix = "" if percent is None else str(percent)
                        line = f"{prefix} {msg}".strip()
                        if line:
                            self._console_append(line)

                    # Unconditional: never skip based on the current version.
                    deps.install_ytdlp(cb, cancel_event.is_set)

                    version_text = ""
                    try:
                        # deps.ytdlp_command() is canonical; honour a
                        # web_api-level patch of ytdlp_command too (the
                        # convention used by older fetch_info tests).
                        _module_cmd_fn = globals().get("ytdlp_command")
                        if (
                            _module_cmd_fn is not None
                            and _module_cmd_fn is not _ORIGINAL_YTDLP_COMMAND
                        ):
                            cmd = _module_cmd_fn()
                        else:
                            cmd = deps.ytdlp_command()
                        if cmd:
                            version_result = subprocess.run(
                                [*cmd, "--version"],
                                capture_output=True,
                                text=True,
                                timeout=10,
                                **subprocess_no_window(),
                            )
                            for ver_line in _decode_output(
                                getattr(version_result, "stdout", "")
                            ).splitlines():
                                cleaned = ver_line.strip()
                                if cleaned:
                                    version_text = cleaned
                                    break
                    except Exception:
                        version_text = ""
                    message = (
                        f"yt-dlp updated: {version_text}" if version_text else "yt-dlp updated."
                    )
                    self._console_append(message)
                    with self._console_lock:
                        self._console_state["command"] = message
                except Exception as exc:
                    err = str(exc) or "yt-dlp update failed."
                    self._console_append(err)
                    with self._console_lock:
                        self._console_state["error"] = err
                finally:
                    with self._console_lock:
                        self._console_state["running"] = False
                        self._console_state["done"] = True

            threading.Thread(target=worker, daemon=True).start()
            return {"started": True}
        except Exception as exc:
            return {"error": str(exc)}

    def update_ffmpeg(self) -> dict:
        """Explicitly (re)install the latest ffmpeg, even if one is present.

        Mirrors update_ytdlp(): the install is unconditional (never skipped
        based on the currently installed version) and the freshly installed
        binary is version-checked afterwards when possible.
        """
        try:
            with self._console_lock:
                if self._console_state.get("running"):
                    return {"error": "Another install is already running."}
                self._console_state = {"running": True, "command": "Updating ffmpeg...", "done": False, "error": None}
            cancel_event = threading.Event()

            def worker() -> None:
                try:
                    def cb(percent, msg):
                        prefix = "" if percent is None else str(percent)
                        line = f"{prefix} {msg}".strip()
                        if line:
                            self._console_append(line)

                    # Unconditional: never skip based on the current version.
                    install_result = deps.install_ffmpeg(cb, cancel_event.is_set)

                    version_text = ""
                    try:
                        ffmpeg_path = None
                        # find_ffmpeg() is canonical via deps; honour a
                        # web_api-level patch of find_ffmpeg too (the
                        # convention used by _make_request tests).
                        _module_ffmpeg_fn = globals().get("find_ffmpeg")
                        if (
                            _module_ffmpeg_fn is not None
                            and _module_ffmpeg_fn is not _ORIGINAL_FIND_FFMPEG
                        ):
                            ffmpeg_path = _module_ffmpeg_fn()
                        else:
                            try:
                                ffmpeg_path = deps.find_ffmpeg()
                            except Exception:
                                ffmpeg_path = None
                        if not ffmpeg_path and install_result:
                            ffmpeg_path = install_result
                        if ffmpeg_path:
                            if isinstance(ffmpeg_path, (list, tuple)):
                                cmd = [str(part) for part in ffmpeg_path]
                            else:
                                cmd = [str(ffmpeg_path)]
                            if cmd and cmd[0]:
                                version_result = subprocess.run(
                                    [*cmd, "-version"],
                                    capture_output=True,
                                    text=True,
                                    timeout=10,
                                    **subprocess_no_window(),
                                )
                                for ver_line in _decode_output(
                                    getattr(version_result, "stdout", "")
                                ).splitlines():
                                    cleaned = ver_line.strip()
                                    if cleaned:
                                        version_text = cleaned
                                        break
                    except Exception:
                        version_text = ""
                    message = (
                        f"ffmpeg updated: {version_text}" if version_text else "ffmpeg updated."
                    )
                    self._console_append(message)
                    with self._console_lock:
                        self._console_state["command"] = message
                except Exception as exc:
                    err = str(exc) or "ffmpeg update failed."
                    self._console_append(err)
                    with self._console_lock:
                        self._console_state["error"] = err
                finally:
                    with self._console_lock:
                        self._console_state["running"] = False
                        self._console_state["done"] = True

            threading.Thread(target=worker, daemon=True).start()
            return {"started": True}
        except Exception as exc:
            return {"error": str(exc)}

    # ------------------------------------------------------------------
    # Update check (GitHub Releases)
    # ------------------------------------------------------------------
    def check_updates(self) -> dict:
        checked_at = datetime.now(timezone.utc).isoformat()
        cache = _load_update_cache()
        cached_etag = cache.get("etag") if cache else None
        cached_result = cache.get("result") if cache else None
        headers = {"User-Agent": f"StreamGet/{APP_VERSION}"}
        if cached_etag:
            headers["If-None-Match"] = str(cached_etag)
        req = urllib.request.Request(UPDATE_API, headers=headers)
        etag = None
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                etag = _response_etag(resp)
                raw = resp.read()
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError) and getattr(exc, "code", None) in (304, "304"):
                cached_full = _full_result_from_cached(cached_result)
                if cached_full is not None:
                    result = {
                        **cached_full,
                        "error": None,
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                        "source": "cache",
                    }
                    self._last_update = result
                    return result
            atom_rel = None
            try:
                atom_req = urllib.request.Request(
                    UPDATE_ATOM, headers={"User-Agent": f"StreamGet/{APP_VERSION}"}
                )
                with urllib.request.urlopen(atom_req, timeout=10) as atom_resp:
                    atom_raw = atom_resp.read()
                atom_text = (
                    atom_raw.decode("utf-8", errors="replace")
                    if isinstance(atom_raw, (bytes, bytearray))
                    else str(atom_raw)
                )
                atom_rel = _release_from_atom(atom_text)
            except Exception:
                atom_rel = None
            if atom_rel is not None:
                latest = atom_rel.get("version")
                available = bool(latest) and _compare_versions(APP_VERSION, latest) < 0
                result = {
                    "available": available,
                    "checking": False,
                    "current": APP_VERSION,
                    "latest": latest,
                    "url": atom_rel.get("url") or UPDATE_URL,
                    "notes": atom_rel.get("notes") or "",
                    "assets": atom_rel.get("assets") or [],
                    "error": None,
                    "checked_at": checked_at,
                    "source": "atom",
                }
                _save_update_cache(cached_etag, result)
                self._last_update = result
                return result
            err = _friendly_update_error(exc)
            cached_full = _full_result_from_cached(cached_result)
            if cached_full is not None:
                result = {
                    **cached_full,
                    "error": err,
                    "checked_at": checked_at,
                    "source": "cache",
                }
                self._last_update = result
                return result
            result = {
                "available": False,
                "checking": False,
                "current": APP_VERSION,
                "latest": None,
                "url": UPDATE_URL,
                "notes": "",
                "assets": [],
                "error": err,
                "checked_at": checked_at,
            }
            self._last_update = result
            return result

        rel = _release_from_json(text)
        if rel is None:
            result = {
                "available": False,
                "checking": False,
                "current": APP_VERSION,
                "latest": None,
                "url": UPDATE_URL,
                "notes": "",
                "assets": [],
                "error": None,
                "checked_at": checked_at,
                "source": "api",
            }
            _save_update_cache(etag, result)
            self._last_update = result
            return result

        latest = rel.get("version")
        available = bool(latest) and _compare_versions(APP_VERSION, latest) < 0
        result = {
            "available": available,
            "checking": False,
            "current": APP_VERSION,
            "latest": latest,
            "url": rel.get("url") or UPDATE_URL,
            "notes": rel.get("notes") or "",
            "assets": rel.get("assets") or [],
            "error": None,
            "checked_at": checked_at,
            "source": "api",
        }
        _save_update_cache(etag, result)
        self._last_update = result
        return result

    @staticmethod
    def _update_asset_name(platform: str | None = None) -> str | None:
        return _update_asset_name(platform)

    def download_update(self) -> dict:
        if not hasattr(self, "_update_download") or not hasattr(self, "_update_download_lock"):
            self._update_download = {
                "running": False,
                "percent": None,
                "message": "",
                "done": False,
                "error": None,
                "path": "",
                "restart_required": False,
            }
            self._update_download_lock = threading.Lock()
        with self._update_download_lock:
            if self._update_download.get("running"):
                return {"error": "An update is already downloading."}
        asset = self._update_asset_name()
        if asset is None:
            return {"error": "No update package is available for this platform."}
        with self._update_download_lock:
            if self._update_download.get("running"):
                return {"error": "An update is already downloading."}
            self._update_download = {
                "running": True,
                "percent": 0,
                "message": f"Downloading {asset}…",
                "done": False,
                "error": None,
                "path": "",
                "restart_required": False,
            }
        try:
            threading.Thread(
                target=self._update_download_worker, args=(asset,), daemon=True
            ).start()
        except Exception as exc:
            error_text = str(exc) or "Could not start the update download."
            with self._update_download_lock:
                self._update_download["running"] = False
                self._update_download["done"] = False
                self._update_download["error"] = error_text
                self._update_download["message"] = error_text
            return {"error": error_text}
        return {"started": True}

    def _update_download_worker(self, asset: str) -> None:
        part_path = None
        final_path = None
        try:
            updates_dir = _resolve_app_data_dir() / "updates"
            updates_dir.mkdir(parents=True, exist_ok=True)
            final_path = updates_dir / asset
            part_path = updates_dir / (asset + ".part")
            url = UPDATE_ASSET_BASE + "/" + asset
            req = urllib.request.Request(
                url, headers={"User-Agent": f"StreamGet/{APP_VERSION}"}
            )
            total = 0
            total_len = None
            last_percent = None
            with urllib.request.urlopen(req, timeout=30) as resp:
                headers = getattr(resp, "headers", None)
                length = _header_get(headers, "Content-Length")
                try:
                    total_len = int(length) if length is not None and str(length).strip() != "" else None
                except Exception:
                    total_len = None
                with open(part_path, "wb") as out:
                    while True:
                        try:
                            chunk = resp.read(64 * 1024)
                        except TypeError:
                            chunk = resp.read()
                        if not chunk:
                            break
                        if isinstance(chunk, str):
                            chunk = chunk.encode("utf-8", errors="replace")
                        out.write(chunk)
                        total += len(chunk)
                        if total_len:
                            percent = int(total * 100 / total_len)
                            if percent > 100:
                                percent = 100
                            if percent < 0:
                                percent = 0
                            if percent != last_percent:
                                last_percent = percent
                                with self._update_download_lock:
                                    self._update_download["percent"] = percent
                                    self._update_download["message"] = (
                                        f"Downloading {asset}… {percent}%"
                                    )
                        elif last_percent is None:
                            last_percent = -1
                            with self._update_download_lock:
                                self._update_download["message"] = f"Downloading {asset}…"
            os.replace(part_path, final_path)
            asset_lower = asset.lower()
            expected_magic = None
            if asset_lower.endswith(".exe"):
                expected_magic = b"MZ"
            elif asset_lower.endswith(".deb"):
                expected_magic = b"!<arch>"
            if expected_magic is not None:
                with open(final_path, "rb") as vf:
                    magic = vf.read(8)
                if not magic.startswith(expected_magic):
                    try:
                        final_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    raise ValueError("Downloaded file is not a valid update package.")
            apply_result = None
            if asset_lower.endswith(".exe"):
                apply_result = self._apply_windows_update(final_path)
            elif asset_lower.endswith(".deb"):
                apply_result = self._apply_linux_update(final_path)
            elif sys.platform.startswith("win"):
                apply_result = self._apply_windows_update(final_path)
            elif sys.platform.startswith("linux"):
                apply_result = self._apply_linux_update(final_path)
            else:
                raise RuntimeError("In-app update is not available on this platform.")
            with self._update_download_lock:
                # _apply_linux_update returns the installer exit code and
                # records the error itself on failure; honour that instead
                # of unconditionally marking the update complete.
                apply_failed = (
                    isinstance(apply_result, int)
                    and not isinstance(apply_result, bool)
                    and apply_result != 0
                ) or bool(self._update_download.get("error"))
                if apply_failed:
                    self._update_download["running"] = False
                    self._update_download["done"] = False
                    if asset_lower.endswith(".deb"):
                        self._update_download["restart_required"] = True
                else:
                    current_message = str(self._update_download.get("message") or "")
                    if current_message.startswith("Downloading"):
                        self._update_download["message"] = f"Downloaded to {final_path}"
                    self._update_download["done"] = True
                    self._update_download["running"] = False
                    self._update_download["percent"] = 100
                    self._update_download["error"] = None
                    self._update_download["path"] = str(final_path)
        except Exception as exc:
            try:
                if part_path is not None and part_path.exists():
                    part_path.unlink()
            except Exception:
                pass
            with self._update_download_lock:
                self._update_download["error"] = str(exc) or "Update download failed."
                self._update_download["running"] = False
                self._update_download["done"] = False

    def _apply_windows_update(self, new_exe) -> None:
        new_exe_path = Path(new_exe)
        if not (sys.platform.startswith("win") and getattr(sys, "frozen", False)):
            with self._update_download_lock:
                self._update_download["message"] = (
                    f"Downloaded to {new_exe_path}. "
                    "In-app install needs the packaged Windows build."
                )
                self._update_download["restart_required"] = False
            return
        try:
            installed = _installed_exe()
            target = installed if installed.exists() else Path(sys.executable)
        except Exception:
            target = Path(sys.executable)
        script_path = new_exe_path.parent / "apply_update.ps1"
        try:
            script_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        pid = os.getpid()
        script = "\n".join(
            [
                f"Wait-Process -Id {pid} -ErrorAction SilentlyContinue",
                "$ok = $false",
                "for ($i = 1; $i -le 30; $i++) {",
                "  try {",
                f'    Copy-Item -Force -LiteralPath "{new_exe_path}" -Destination "{target}" -ErrorAction Stop',
                "    $ok = $true",
                "    break",
                "  } catch {",
                "    Start-Sleep -Milliseconds 500",
                "  }",
                "}",
                f'Start-Process -FilePath "{target}"',
                "",
            ]
        )
        script_path.write_text(script, encoding="utf-8")
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
        subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ],
            creationflags=creationflags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Do not auto-close: the updater script waits for this process to
        # exit, copies the new exe, and relaunches. The UI shows a Restart
        # button (restart_required) and restart_app() closes the window.
        with self._update_download_lock:
            self._update_download["message"] = "Update downloaded. Restart to finish."
            self._update_download["restart_required"] = True

    def _apply_linux_update(self, deb_path) -> int | None:
        """Spawn pkexec/apt and wait for it (runs in the worker thread).

        Returns the installer exit code when the installer was spawned and
        finished, or None for the manual/timeout paths. The final state is
        recorded here so the worker does not mark a failed/cancelled
        installer as a successful update; get_state() stays responsive
        because only this worker thread blocks in wait().
        """
        deb_path_obj = Path(deb_path)
        try:
            installed_system = Path("/usr/share/streamget").exists()
        except Exception:
            installed_system = False
        try:
            streamget_cmd = shutil.which("streamget")
        except Exception:
            streamget_cmd = None
        try:
            pkexec = shutil.which("pkexec")
        except Exception:
            pkexec = None
        try:
            apt_get = shutil.which("apt-get")
        except Exception:
            apt_get = None
        if (installed_system or streamget_cmd) and pkexec and apt_get:
            proc = subprocess.Popen(
                [pkexec, apt_get, "install", "-y", str(deb_path_obj)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                returncode = _wait_bounded(proc, timeout=600)
            except subprocess.TimeoutExpired:
                with self._update_download_lock:
                    self._update_download["message"] = (
                        "Installer still running. Restart StreamGet when it finishes."
                    )
                    self._update_download["error"] = None
                    self._update_download["restart_required"] = True
                return None
            if returncode is None:
                returncode = getattr(proc, "returncode", 0)
            try:
                returncode_int = int(returncode)
            except Exception:
                returncode_int = 1
            if returncode_int == 0:
                with self._update_download_lock:
                    self._update_download["message"] = "Updated. Restart StreamGet."
                    self._update_download["error"] = None
                    self._update_download["restart_required"] = True
            else:
                error_text = f"Update cancelled or failed (exit {returncode_int})."
                with self._update_download_lock:
                    self._update_download["message"] = error_text
                    self._update_download["error"] = error_text
                    self._update_download["restart_required"] = True
            return returncode_int
        with self._update_download_lock:
            self._update_download["message"] = (
                f"Downloaded to {deb_path_obj}. Install it with: sudo apt install {deb_path_obj}"
            )
            self._update_download["restart_required"] = True
        return None

    def open_url(self, url: str) -> dict:
        clean = str(url or "").strip()
        allowed_prefix = "https://github.com/Imran-Ali-101/Youtube-video-Downloader"
        if not clean.startswith(allowed_prefix):
            return {"error": "URL not allowed."}
        try:
            webbrowser.open(clean)
        except Exception as exc:
            return {"error": str(exc)}
        return {"ok": True}

    # ------------------------------------------------------------------
    # Install to Windows apps list (Start Menu / Apps & Features)
    # ------------------------------------------------------------------
    def install_info(self) -> dict:
        try:
            installed = _installed_exe().exists()
        except Exception:
            installed = False
        auto = bool(sys.platform.startswith("win") and getattr(sys, "frozen", False))
        can_install = False
        try:
            src = Path(sys.executable).resolve()
            dest = _installed_exe().resolve()
            can_install = bool(
                sys.platform.startswith("win")
                and getattr(sys, "frozen", False)
                and src != dest
                and not _installed_exe().exists()
            )
        except Exception:
            can_install = False
        return {
            "platform": sys.platform,
            "installed": installed,
            "can_install": can_install,
            "auto": auto,
            "location": str(_install_dir()),
            "running_from": sys.executable,
        }

    def restart_app(self) -> dict:
        """Relaunch StreamGet as a detached replacement, then close.

        Windows frozen builds with a downloaded update only close: the
        updater script spawned by _apply_windows_update waits for this
        process to exit, copies the new exe over the installed one, and
        launches it -- spawning another copy here would race that script.
        """
        try:
            is_windows = sys.platform.startswith("win")
            close_only = False
            cmd: list[str] | None = None
            popen_kwargs: dict[str, Any] = {}
            if is_windows:
                popen_kwargs = {
                    "creationflags": getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                }
                if getattr(sys, "frozen", False):
                    restart_required = False
                    download_lock = getattr(self, "_update_download_lock", None)
                    if download_lock is not None:
                        with download_lock:
                            download_state = getattr(self, "_update_download", None) or {}
                            restart_required = bool(download_state.get("restart_required"))
                    else:
                        download_state = getattr(self, "_update_download", None) or {}
                        restart_required = bool(download_state.get("restart_required"))
                    if restart_required:
                        # Updater script relaunches after we exit; just close.
                        close_only = True
                    else:
                        cmd = [sys.executable]
                else:
                    script = Path(__file__).resolve().parent / "downloader.py"
                    cmd = [sys.executable, str(script)] if script.exists() else [sys.executable]
            else:
                popen_kwargs = {"start_new_session": True}
                installed_launcher = False
                if sys.platform.startswith("linux"):
                    try:
                        installed_launcher = bool(
                            Path("/usr/share/streamget").exists()
                            and shutil.which("streamget")
                        )
                    except Exception:
                        installed_launcher = False
                if installed_launcher:
                    cmd = ["streamget"]
                else:
                    script = Path(__file__).resolve().parent / "downloader.py"
                    cmd = [sys.executable, str(script)] if script.exists() else [sys.executable]

            if not close_only:
                try:
                    subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        **popen_kwargs,
                    )
                except Exception as exc:
                    return {"error": str(exc) or "Could not restart StreamGet."}

            window = getattr(self, "_window", None)
            if window is not None:
                try:
                    threading.Timer(0.3, window.destroy).start()
                except Exception:
                    pass
            return {"ok": True}
        except Exception as exc:
            return {"error": str(exc)}

    def close_app(self) -> dict:
        try:
            if self._window:
                threading.Timer(0.3, self._window.destroy).start()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def auto_install_if_needed(self) -> dict:
        """Automatically install/update the Windows frozen build into the apps list.

        Called once at startup (see downloader.launch). No UI button, no relaunch.
        Skips on non-Windows or non-frozen runs. When running the installed copy,
        self-heals missing shortcut/registry. When running a downloaded/newer exe,
        copies it to the installed location (mtime rule: replace if dest missing or
        src mtime > dest mtime + 2s) and rewrites shortcut+registry so the Start
        Menu shortcut always targets the installed exe.
        """
        if not (sys.platform.startswith("win") and getattr(sys, "frozen", False)):
            return {"installed": False, "skipped": True, "reason": "not-win-frozen"}
        try:
            src = Path(sys.executable).resolve()
            dest = _installed_exe()
            dest_resolved = dest.resolve()

            # Running the installed copy: self-heal shortcut/registry if missing.
            if src == dest_resolved:
                lnk = _start_menu_lnk()
                needs_heal = (not lnk.exists()) or _registry_key_missing()
                if needs_heal:
                    _write_start_menu_shortcut(dest)
                    _write_uninstall_registry(dest)
                    self._log("Auto-install: refreshed shortcut/registry (self-heal).")
                    return {"installed": True, "updated": False, "healed": True, "location": str(dest.parent)}
                return {"installed": True, "updated": False, "location": str(dest.parent)}

            # Running a downloaded/newer exe: install/replace when needed.
            if _needs_replace(src, dest):
                _install_copy_and_shortcut(src, dest)
                self._log(f"Auto-install: installed/updated to {dest}")
                return {"installed": True, "updated": True, "location": str(dest.parent)}

            # Dest exists and is not older: still ensure shortcut/registry point at dest.
            lnk = _start_menu_lnk()
            if (not lnk.exists()) or _registry_key_missing():
                _write_start_menu_shortcut(dest)
                _write_uninstall_registry(dest)
                self._log("Auto-install: refreshed shortcut/registry.")
                return {"installed": True, "updated": False, "healed": True, "location": str(dest.parent)}
            return {"installed": True, "updated": False, "location": str(dest.parent)}
        except Exception as exc:
            self._log(f"Auto-install failed: {exc}")
            return {"installed": False, "error": str(exc)}

    def install_to_apps(self) -> dict:
        """Compatibility wrapper (UI no longer calls this).

        Installs/copies the current frozen exe to the apps list location and
        writes shortcut+registry. Does NOT relaunch/close the running app.
        """
        try:
            if not (sys.platform.startswith("win") and getattr(sys, "frozen", False)):
                return {
                    "ok": False,
                    "error": "Installing to the apps list is only available in the Windows build.",
                }
            src = Path(sys.executable).resolve()
            dest = _installed_exe()
            if src == dest.resolve():
                # Self-heal in place.
                _write_start_menu_shortcut(dest)
                _write_uninstall_registry(dest)
                return {"ok": True, "already": True, "installed": True, "location": str(dest.parent)}
            _install_copy_and_shortcut(src, dest)
            return {"ok": True, "installed": True, "location": str(dest.parent)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def uninstall_from_apps(self) -> dict:
        try:
            if not sys.platform.startswith("win"):
                return {"ok": False, "error": "Uninstall is only available on Windows."}
            lnk = _start_menu_lnk()
            try:
                if lnk.exists():
                    lnk.unlink()
            except Exception:
                pass
            try:
                import winreg  # type: ignore

                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _uninstall_reg_key())
                except FileNotFoundError:
                    pass
            except Exception:
                pass

            exe = _installed_exe()
            # Spawn a retrying detached cleanup so the locked running exe can be
            # deleted after this process exits.
            cleanup = (
                'for /l %i in (1,1,30) do ('
                f'del /f /q "{exe}" >nul 2>&1 && rmdir "{exe.parent}" >nul 2>&1 && exit /b '
                '|| ping -n 2 127.0.0.1 >nul)'
            )
            subprocess.Popen(["cmd", "/c", cleanup], **subprocess_no_window())
            return {"ok": True, "removed": True, "cleanup": "scheduled"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
