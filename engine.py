from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app_paths import subprocess_no_window

ALLOWED_QUALITIES = {"best", "4320", "2160", "1440", "1080", "720", "480", "360"}
PLACEHOLDER_URL = "Paste YouTube / playlist URL here..."

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_PROGRESS_RE = re.compile(
    r"^\[download\]\s+"
    r"(?P<percent>\d+(?:\.\d+)?)%\s+"
    r"of\s+~?\s*(?P<total>\d+(?:\.\d+)?)(?P<unit>KiB|MiB|GiB|TiB|B)\s+"
    r"(?:at\s+(?P<speed>\S+)\s+)?"
    r"(?:ETA\s+(?P<eta>\S+))?"
)
_DEST_RE = re.compile(r"^\[download\]\s+Destination:\s+(?P<name>.+)$")
_MERGER_RE = re.compile(r'^\[Merger\]\s+Merging formats into\s+"(?P<path>.+)"\s*$')
_FILE_MARKER = "STREAMGET_FILE:"
_ITEM_MARKER = "STREAMGET_ITEM:"
_BEGIN_MARKER = "STREAMGET_BEGIN:"
_ILLEGAL_NAME_CHARS = '<>:"/\\|?*'
_RESERVED_DEVICE_NAMES = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".flac", ".opus", ".avi", ".wmv", ".ts"}
_COMPONENT_RE = re.compile(r"\.f\d{3,4}\.")
_YTDLP_403_HINT = " - Hint: update yt-dlp in Settings & Paths (YouTube changed; older yt-dlp gets HTTP 403)."
_YTDLP_403_MARKERS = ("http error 403", "forbidden", "unable to download video data")
_YTDLP_BOT_HINT = " - Hint: choose your browser under YouTube cookies in Settings & Paths."
_YTDLP_BOT_MARKERS = ("sign in to confirm", "not a bot", "confirm you're not a bot")
_JS_RUNTIME_HINT = " - Hint: YouTube now needs a JavaScript runtime (deno or node). Install it in Settings & Paths."
_JS_RUNTIME_MARKERS = ("no supported javascript runtime", "n challenge solving failed", "js challenges")


def _with_tool_hint(msg: str) -> str:
    text = (msg or "").strip()
    if not text:
        return text
    lower = text.lower()
    if "update yt-dlp" not in lower and any(marker in lower for marker in _YTDLP_403_MARKERS):
        text = text + _YTDLP_403_HINT
        lower = text.lower()
    if "youtube cookies" not in lower and any(marker in lower for marker in _YTDLP_BOT_MARKERS):
        text = text + _YTDLP_BOT_HINT
    return text


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _to_bytes(size: float, unit: str) -> int:
    multipliers = {
        "B": 1,
        "KiB": 1024,
        "MiB": 1024 ** 2,
        "GiB": 1024 ** 3,
        "TiB": 1024 ** 4,
    }
    return int(size * multipliers.get(unit, 1))


def sanitize_path_component(name: str, max_length: int = 100) -> str:
    """Turn a value into a safe single file or folder name.

    The result is identical on every platform: characters Windows rejects and
    control characters are always replaced, even when running on Linux/macOS.
    """
    text = str(name or "")

    chars: list[str] = []
    for ch in text:
        if ch in _ILLEGAL_NAME_CHARS or ord(ch) < 32:
            chars.append("_")
        else:
            chars.append(ch)
    text = "".join(chars)

    # Collapse whitespace runs, then strip surrounding spaces and trailing dots.
    text = re.sub(r"\s+", " ", text)
    text = text.strip().rstrip(" .")

    # Windows device names are reserved even with an extension (e.g. "nul.txt").
    head = text.split(".", 1)[0].strip().upper()
    if head in _RESERVED_DEVICE_NAMES:
        text = "_" + text

    if max_length > 0:
        text = text[:max_length]
    else:
        text = ""
    text = text.strip().rstrip(" .")

    return text or "Playlist"


def _is_tempish(path: Path) -> bool:
    name = path.name
    return name.endswith(".part") or name.endswith(".ytdl") or ".part-" in name or ".temp" in name


def _is_component(path: Path) -> bool:
    return bool(_COMPONENT_RE.search(path.name))


def _stat_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except Exception:
        return float("-inf")


def _safe_max(paths: list[Path]) -> Path | None:
    if not paths:
        return None
    try:
        return max(paths, key=_stat_mtime)
    except Exception:
        # A file may disappear between selection and stat; fall back to a safe scan.
        best: Path | None = None
        best_mtime = float("-inf")
        for p in paths:
            try:
                mt = p.stat().st_mtime
            except Exception:
                continue
            if best is None or mt > best_mtime:
                best = p
                best_mtime = mt
        return best


def _is_countable_media(path: Path, *, start_time: float | None = None) -> bool:
    if not path.exists() or not path.is_file():
        return False
    if _is_tempish(path) or _is_component(path):
        return False
    if path.suffix.lower() not in MEDIA_EXTS:
        return False
    try:
        st = path.stat()
    except Exception:
        return False
    if st.st_size <= 0:
        return False
    if start_time is not None and st.st_mtime < (start_time - 2):
        return False
    return True


def _resolve_marker(
    marker: str,
    save_dir: Path,
    merger_candidates: list[str],
    counted: set[str],
    start_time: float,
) -> str | None:
    marker_path = Path(marker)
    marker_stem = marker_path.stem

    # 1. marker itself exists+is_file (and looks like a real media output)
    if _is_countable_media(marker_path):
        return str(marker_path)

    # 2. merger candidates: prefer same-stem as marker, else if exactly one candidate.
    #    Apply the same media/temp/component/mtime filters as the fallback scan.
    valid_candidates: list[Path] = []
    for cand in merger_candidates:
        p = Path(cand)
        if _is_countable_media(p, start_time=start_time):
            valid_candidates.append(p)
    same_stem = [p for p in valid_candidates if p.stem == marker_stem]
    pick = _safe_max(same_stem)
    if pick is not None:
        return str(pick)
    if len(valid_candidates) == 1:
        return str(valid_candidates[0])

    # 3. glob save_dir / f"{marker_stem}.*" excluding .part/.ytdl/.temp and components.
    #    Apply the same media/mtime filters as step 4 to avoid stale/sidecar files.
    globbed: list[Path] = []
    if marker_stem:
        for p in save_dir.glob(f"{marker_stem}.*"):
            if _is_countable_media(p, start_time=start_time):
                globbed.append(p)
    pick = _safe_max(globbed)
    if pick is not None:
        return str(pick)

    # 4. scan save_dir iterdir: media ext, size>0, recent, not component, not counted
    recents: list[Path] = []
    try:
        entries = list(save_dir.iterdir())
    except Exception:
        entries = []
    for p in entries:
        if not _is_countable_media(p, start_time=start_time):
            continue
        sp = str(p)
        if sp in counted:
            continue
        recents.append(p)
    same_stem_recent = [p for p in recents if p.stem == marker_stem]
    pick = _safe_max(same_stem_recent)
    if pick is not None:
        return str(pick)
    if len(recents) == 1:
        return str(recents[0])
    return None


@dataclass
class DownloadRequest:
    url: str
    save_dir: Path
    quality: str = "1080"  # "best" or "4320"/"2160"/"1440"/"1080"/"720"/"480"/"360"
    container: str = "mp4"  # "mp4" | "webm" | "best"
    playlist_start: int | None = None
    playlist_end: int | None = None
    ytdlp_cmd: list[str] = field(default_factory=lambda: ["yt-dlp"])
    ffmpeg_path: Path | None = None
    overwrite: bool = False
    embed_thumbnail: bool = False
    embed_subtitles: bool = False
    no_playlist: bool = False
    playlist_folder: str | None = None
    cookies_from_browser: str | None = None
    js_runtime: str | None = None


@dataclass
class Event:
    type: str  # "log" | "progress" | "file_finished" | "finished" | "error" | "playlist_item" | "playlist_begin"
    message: str = ""
    percent: float | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed: str = ""
    eta: str = ""
    filename: str = ""
    filepath: str = ""
    playlist_index: int | None = None
    playlist_count: int | None = None


@dataclass
class DownloadResult:
    succeeded: int
    failed: int
    files: list[str]
    errors: list[str]
    returncode: int | None

    @property
    def ok(self) -> bool:
        # True ONLY if succeeded>=1 and failed==0 and returncode==0
        return self.succeeded >= 1 and self.failed == 0 and self.returncode == 0


def _format_for(req: DownloadRequest) -> str:
    q = req.quality
    container = req.container
    if q == "best":
        return "bv*+ba/b"
    # height cap
    if container == "mp4":
        return (
            f"bv*[height<={q}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={q}]+ba/"
            f"b[height<={q}][ext=mp4]/"
            f"b[height<={q}]/b"
        )
    if container == "webm":
        return (
            f"bv*[height<={q}][ext=webm]+ba[ext=webm]/"
            f"bv*[height<={q}]+ba/b"
        )
    # container "best" (or any other non-mp4/webm merge target)
    return f"bv*[height<={q}]+ba/b[height<={q}]/b"


def build_command(req: DownloadRequest) -> list[str]:
    url = (req.url or "").strip()
    if not url or url == PLACEHOLDER_URL:
        raise ValueError("A valid URL is required")
    if req.quality not in ALLOWED_QUALITIES:
        raise ValueError(f"Unsupported quality: {req.quality!r}")
    if req.playlist_start is not None and req.playlist_start < 1:
        raise ValueError("Playlist start must be 1 or higher")
    if req.playlist_end is not None and req.playlist_end < 1:
        raise ValueError("Playlist stop must be greater than or equal to start")
    if req.playlist_end is not None and req.playlist_start and req.playlist_end < req.playlist_start:
        raise ValueError("Playlist stop must be greater than or equal to start")

    playlist_folder = req.playlist_folder or ""
    if not req.no_playlist and playlist_folder:
        # Playlist items keep their position in the name and live in a per-playlist folder.
        output_template = (
            req.save_dir
            / playlist_folder
            / "%(playlist_index)03d - %(title).150s [%(id)s] (%(height)sp).%(ext)s"
        )
    else:
        output_template = req.save_dir / "%(title).150s [%(id)s] (%(height)sp).%(ext)s"

    cmd = list(req.ytdlp_cmd) + [
        "--newline",
        "--no-color",
        "--progress",
        "-o",
        str(output_template),
        "--print",
        f"after_move:{_FILE_MARKER}%(filepath)s",
        "--print",
        f"after_move:{_ITEM_MARKER}%(playlist_index)s|%(playlist_count)s",
    ]

    cmd += ["-f", _format_for(req)]

    if req.container in ("mp4", "webm"):
        cmd += ["--merge-output-format", req.container]

    if req.ffmpeg_path is not None:
        cmd += ["--ffmpeg-location", str(req.ffmpeg_path.parent)]

    cookies_from_browser = (req.cookies_from_browser or "").strip()
    if cookies_from_browser:
        cmd += ["--cookies-from-browser", cookies_from_browser]

    js_runtime = (req.js_runtime or "").strip()
    if js_runtime:
        cmd += ["--js-runtimes", js_runtime]

    if req.embed_thumbnail:
        cmd += ["--write-thumbnail", "--embed-thumbnail"]
    if req.embed_subtitles:
        cmd += ["--write-subs", "--embed-subs", "--sub-langs", "en.*"]
    if req.no_playlist:
        cmd += ["--no-playlist"]
    else:
        start = req.playlist_start if req.playlist_start is not None else 1
        stop = req.playlist_end if req.playlist_end is not None else ""
        cmd += ["--playlist-items", f"{start}:{stop}"]
        # Full/partial playlist downloads should not abort on one unavailable entry.
        # Partial failures are still surfaced via per-item errors/return code accounting.
        cmd += ["--ignore-errors"]
        # Bracket each item so the UI can show its position and title before the
        # download starts (before_dl events run ahead of the actual transfer).
        cmd += ["--print", f"before_dl:{_BEGIN_MARKER}%(playlist_index)s\x1f%(title)s"]
        # Thumbnails side-by-side keep per-video previews available for the UI.
        if not req.embed_thumbnail:
            cmd += ["--write-thumbnail"]

    if req.overwrite:
        cmd += ["--force-overwrites"]
    else:
        cmd += ["--no-overwrites"]

    cmd += ["--", url]
    return cmd


def parse_progress_line(line: str) -> Event | None:
    """Parse a single yt-dlp output line into an Event.

    Returns:
        Event for progress, file marker, ERROR, or Destination lines; None otherwise.
    Destination lines are returned as Event("log", message=..., filename=<name>) so
    callers can still see them in logs while the engine tracks the current filename.
    """
    raw = _strip_ansi(line).rstrip("\n").rstrip("\r")
    if not raw:
        return None

    # Per-item begin marker emitted by --print "before_dl:STREAMGET_BEGIN:<index>\x1f<title>"
    if raw.startswith(_BEGIN_MARKER):
        payload = raw[len(_BEGIN_MARKER):]
        index_part, sep, title_part = payload.partition("\x1f")
        try:
            playlist_index = int(index_part.strip())
        except ValueError:
            playlist_index = None
        return Event(
            type="playlist_begin",
            playlist_index=playlist_index,
            filename=title_part if sep else "",
            message=raw,
        )

    # File marker emitted by --print "STREAMGET_FILE:%(filepath)s"
    if raw.startswith(_FILE_MARKER):
        path = raw[len(_FILE_MARKER):].strip()
        return Event(type="file_finished", filepath=path, message=raw)

    # Playlist item marker emitted by --print "STREAMGET_ITEM:<index>|<count>"
    # %(playlist_index)s/%(playlist_count)s print "NA" for a single video or
    # when the count is unknown, so non-numeric parts become None.
    if raw.startswith(_ITEM_MARKER):
        payload = raw[len(_ITEM_MARKER):].strip()
        index_part, sep, count_part = payload.partition("|")
        try:
            playlist_index = int(index_part.strip())
        except ValueError:
            playlist_index = None
        try:
            playlist_count = int(count_part.strip()) if sep else None
        except ValueError:
            playlist_count = None
        return Event(
            type="playlist_item",
            playlist_index=playlist_index,
            playlist_count=playlist_count,
            message=raw,
        )

    # Error lines
    if raw.startswith("ERROR:"):
        return Event(type="error", message=raw)

    # Merger line (capture final merged path)
    merger = _MERGER_RE.match(raw)
    if merger:
        path = merger.group("path").strip()
        return Event(type="log", message=raw, filepath=path)

    # Destination (remembered by engine for progress filename context)
    dest = _DEST_RE.match(raw)
    if dest:
        name = dest.group("name").strip()
        return Event(type="log", message=raw, filename=name)

    # Progress
    m = _PROGRESS_RE.match(raw)
    if m:
        percent = float(m.group("percent"))
        total = float(m.group("total"))
        unit = m.group("unit")
        total_bytes = _to_bytes(total, unit)
        downloaded_bytes = int(total_bytes * (percent / 100.0))
        speed = (m.group("speed") or "").strip()
        eta = (m.group("eta") or "").strip()
        return Event(
            type="progress",
            message=raw,
            percent=percent,
            downloaded_bytes=downloaded_bytes,
            total_bytes=total_bytes,
            speed=speed,
            eta=eta,
        )

    return None


class DownloaderEngine:
    pause_supported: bool = True

    def __init__(self, on_event: Callable[[Event], None]):
        self._on_event = on_event
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._active_pause_event: threading.Event | None = None
        self._active_cancel_event: threading.Event | None = None

    def _emit(self, event: Event) -> None:
        self._on_event(event)

    def pause(self) -> bool:
        with self._lock:
            ev = self._active_pause_event
            active = ev is not None
        if not active or ev is None:
            return False
        ev.clear()
        return True

    def resume(self) -> bool:
        with self._lock:
            ev = self._active_pause_event
            active = ev is not None
        if not active or ev is None:
            return False
        ev.set()
        return True

    def _popen_kwargs(self) -> dict:
        kwargs = dict(subprocess_no_window())
        if sys.platform.startswith("win"):
            # Combine our no-window flag with process-group creation so we can
            # target the whole tree (yt-dlp + ffmpeg children) on cancel/pause.
            create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0x08000000
            new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) or 0x00000200
            existing = int(kwargs.get("creationflags", 0) or 0)
            kwargs["creationflags"] = existing | create_no_window | new_group
        else:
            # New session/process group on POSIX so grandchildren don't survive.
            kwargs["start_new_session"] = True
        return kwargs

    def _terminate(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is not None:
            return

        # On Windows use /F /T directly: taskkill /T without /F is ignored for
        # hidden-console (CREATE_NO_WINDOW) processes, so a graceful step would
        # only waste time. The escalation block below remains as a safety net.
        # On POSIX, try graceful termination of the whole process group first.
        try:
            if sys.platform.startswith("win"):
                pid = str(proc.pid)
                subprocess.run(
                    ["taskkill", "/PID", pid, "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    **subprocess_no_window(),
                )
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except Exception:
                    # Fall back to direct terminate if group signaling fails.
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass

        try:
            proc.wait(timeout=3)
            return
        except Exception:
            pass

        # Escalate to hard kill.
        try:
            if sys.platform.startswith("win"):
                pid = str(proc.pid)
                subprocess.run(
                    ["taskkill", "/PID", pid, "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    **subprocess_no_window(),
                )
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

        # Do not silently continue while the process may still be alive.
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception as e:
                self._emit(Event(type="log", message=f"Warning: downloader process did not exit cleanly: {e}"))

    def download(self, req: DownloadRequest, cancel_event: threading.Event, pause_event: threading.Event | None = None) -> DownloadResult:
        """Run a download. Blocking; call from a worker thread.

        Never raises for download failures; returns a DownloadResult describing outcome.
        Never claims success beyond accurate counts.
        """
        succeeded = 0
        failed = 0
        files: list[str] = []
        errors: list[str] = []
        last_error: str | None = None
        last_nonempty: str | None = None
        saw_js_warning = False
        current_filename = ""
        returncode: int | None = None
        final_returncode: int | None = None
        merger_candidates: list[str] = []
        unresolved_markers: list[str] = []
        counted: set[str] = set()
        start_time = time.time()

        pause_ev = pause_event if pause_event is not None else self._pause_event
        with self._lock:
            self._active_pause_event = pause_ev
            self._active_cancel_event = cancel_event

        def add_error(msg: str) -> bool:
            nonlocal failed, last_error
            msg = _with_tool_hint((msg or "").strip())
            if not msg:
                return False
            # dedup consecutive identical errors
            is_new = not errors or errors[-1] != msg
            if is_new:
                errors.append(msg)
                failed += 1
            last_error = msg
            return is_new

        def sync_succeeded() -> None:
            nonlocal succeeded
            succeeded = len(files)

        def make_result(rc: int | None) -> DownloadResult:
            sync_succeeded()
            return DownloadResult(succeeded=succeeded, failed=failed, files=files, errors=errors, returncode=rc)

        if cancel_event.is_set():
            add_error("Cancelled")
            res = make_result(None)
            self._emit(Event(type="finished", message="Cancelled"))
            with self._lock:
                self._active_pause_event = None
                self._active_cancel_event = None
                self._proc = None
            return res

        try:
            cmd = build_command(req)
        except Exception as e:
            msg = str(e)
            add_error(msg)
            emsg = errors[-1] if errors else msg
            res = make_result(None)
            self._emit(Event(type="error", message=emsg))
            self._emit(Event(type="finished", message=emsg))
            with self._lock:
                self._active_pause_event = None
                self._active_cancel_event = None
            return res

        try:
            from queue import Empty, Queue
            from app_paths import child_env

            cancelled = False
            final_returncode = None

            def handle_line(clean: str) -> None:
                nonlocal last_nonempty, current_filename, saw_js_warning
                if clean.strip():
                    last_nonempty = clean
                # Track JS runtime warnings so a hint can be added on failure.
                if not saw_js_warning and clean:
                    lower = clean.lower()
                    if any(marker in lower for marker in _JS_RUNTIME_MARKERS):
                        saw_js_warning = True

                parsed = parse_progress_line(clean)
                if parsed is None:
                    if clean:
                        self._emit(Event(type="log", message=clean))
                    return

                if parsed.type == "log":
                    if parsed.filename:
                        current_filename = parsed.filename
                    if parsed.filepath and clean.startswith("[Merger]"):
                        merger_candidates.append(parsed.filepath)
                    self._emit(parsed)
                    return

                if parsed.type == "progress":
                    if not parsed.filename and current_filename:
                        parsed.filename = current_filename
                    self._emit(parsed)
                    return

                if parsed.type == "file_finished":
                    path_str = parsed.filepath
                    # Each item gets its own marker; don't let a previous item's
                    # merger candidate be attributed to this one.
                    merger_candidates.clear()
                    p = Path(path_str)
                    if path_str and p.exists() and p.is_file():
                        resolved = str(p)
                        if resolved not in counted:
                            counted.add(resolved)
                            files.append(resolved)
                            sync_succeeded()
                            self._emit(Event(type="file_finished", filepath=resolved, filename=p.name, message=clean))
                        else:
                            # Same file reported again (duplicate marker). Don't double-count,
                            # but surface it so callers don't silently miss an item.
                            msg = f"Reported file could not be uniquely attributed (already counted): {path_str}"
                            if add_error(msg):
                                self._emit(Event(type="error", message=errors[-1]))
                    else:
                        unresolved_markers.append(path_str)
                    return

                if parsed.type == "error":
                    if add_error(parsed.message):
                        # emit the hint-enriched message so UI/logs match stored errors
                        self._emit(Event(type="error", message=errors[-1]))
                    return

                self._emit(parsed)

            def cleanup_active() -> None:
                with self._lock:
                    self._active_pause_event = None
                    self._active_cancel_event = None
                    self._proc = None

            def wait_paused_or_cancelled() -> str:
                # returns 'cancelled' or 'resumed'
                while True:
                    if cancel_event.is_set():
                        return "cancelled"
                    if pause_ev.is_set():
                        return "resumed"
                    time.sleep(0.05)

            # initial pause gate
            if not pause_ev.is_set():
                self._emit(Event(type="log", message="Paused. The download will resume when you press Resume."))
                state = wait_paused_or_cancelled()
                if state == "cancelled":
                    add_error("Cancelled")
                    res = make_result(None)
                    self._emit(Event(type="finished", message="Cancelled"))
                    cleanup_active()
                    return res
                self._emit(Event(type="log", message="Resuming download…"))

            while True:
                if cancel_event.is_set():
                    cancelled = True
                    add_error("Cancelled")
                    res = make_result(None)
                    self._emit(Event(type="finished", message="Cancelled"))
                    cleanup_active()
                    return res

                if not pause_ev.is_set():
                    self._emit(Event(type="log", message="Paused. The download will resume when you press Resume."))
                    state = wait_paused_or_cancelled()
                    if state == "cancelled":
                        cancelled = True
                        add_error("Cancelled")
                        res = make_result(None)
                        self._emit(Event(type="finished", message="Cancelled"))
                        cleanup_active()
                        return res
                    self._emit(Event(type="log", message="Resuming download…"))
                    continue

                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        env=child_env(),
                        **self._popen_kwargs(),
                    )
                except Exception as e:
                    msg = f"Failed to start downloader: {e}"
                    add_error(msg)
                    emsg = errors[-1] if errors else msg
                    res = make_result(None)
                    self._emit(Event(type="error", message=emsg))
                    self._emit(Event(type="finished", message=emsg))
                    cleanup_active()
                    return res

                with self._lock:
                    self._proc = proc

                line_queue: Queue[str | None] = Queue()

                def reader() -> None:
                    try:
                        assert proc.stdout is not None
                        for line in proc.stdout:
                            line_queue.put(line)
                    except Exception:
                        pass
                    finally:
                        line_queue.put(None)

                t = threading.Thread(target=reader, daemon=True)
                t.start()

                intentional_pause = False
                natural_end = False
                while True:
                    try:
                        line = line_queue.get(timeout=0.1)
                    except Empty:
                        if cancel_event.is_set():
                            cancelled = True
                            self._terminate(proc)
                            break
                        if not pause_ev.is_set():
                            intentional_pause = True
                            self._terminate(proc)
                            break
                        continue

                    if line is None:
                        natural_end = True
                        break

                    # check flags before processing a line
                    if cancel_event.is_set():
                        cancelled = True
                        self._terminate(proc)
                        break
                    if not pause_ev.is_set():
                        intentional_pause = True
                        self._terminate(proc)
                        break

                    clean = _strip_ansi(line).rstrip("\n").rstrip("\r")
                    handle_line(clean)

                # wait for reader to finish
                try:
                    t.join(timeout=2)
                except Exception:
                    pass

                if cancelled:
                    # Ensure the whole process tree is dead before returning so no
                    # orphaned ffmpeg/yt-dlp continues writing the same output.
                    self._terminate(proc)
                    rc = proc.poll()
                    add_error("Cancelled")
                    res = make_result(rc)
                    self._emit(Event(type="finished", message="Cancelled"))
                    cleanup_active()
                    return res

                if intentional_pause:
                    # Stop the current process tree before starting a new one on resume.
                    self._terminate(proc)
                    if proc.poll() is None:
                        add_error("Failed to pause cleanly: downloader process is still running")
                        res = make_result(proc.poll())
                        self._emit(Event(type="error", message=errors[-1] if errors else "Failed to pause cleanly: downloader process is still running"))
                        self._emit(Event(type="finished", message="Failed to pause cleanly: downloader process is still running"))
                        cleanup_active()
                        return res
                    self._emit(Event(type="log", message="Paused. The download will resume when you press Resume."))
                    state = wait_paused_or_cancelled()
                    if state == "cancelled":
                        add_error("Cancelled")
                        res = make_result(proc.poll())
                        self._emit(Event(type="finished", message="Cancelled"))
                        cleanup_active()
                        return res
                    self._emit(Event(type="log", message="Resuming download…"))
                    # relaunch: continue outer loop
                    continue

                # natural end
                try:
                    final_returncode = proc.wait(timeout=30)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    final_returncode = proc.wait()
                break

        finally:
            with self._lock:
                self._proc = None
                self._active_pause_event = None
                self._active_cancel_event = None

        # Resolve markers that pointed at pre-merge component files (or were missing for other reasons).
        # merger_candidates were cleared per item; only the last item's candidates remain, which is
        # appropriate because only the last unresolved marker can belong to it. Earlier unresolved
        # markers fall back to the filtered save_dir scan.
        for marker in unresolved_markers:
            resolved = _resolve_marker(marker, req.save_dir, merger_candidates, counted, start_time)
            if resolved and resolved not in counted:
                counted.add(resolved)
                files.append(resolved)
                sync_succeeded()
                p = Path(resolved)
                self._emit(Event(type="file_finished", filepath=resolved, filename=p.name, message=f"Resolved: {marker} -> {resolved}"))
            elif resolved and resolved in counted:
                # A marker resolved to a file we already attributed to another item.
                # Do not count it twice, but do not silently claim success either.
                msg = f"Reported file could not be uniquely attributed (already counted): {marker}"
                add_error(msg)
                self._emit(Event(type="error", message=msg))
            else:
                add_error(f"Reported file missing: {marker}")
                self._emit(Event(type="error", message=errors[-1] if errors else f"Reported file missing: {marker}"))

        sync_succeeded()

        returncode = final_returncode
        # Final accounting: a non-zero exit, or exit 0 with no verified file,
        # is a failure. If nothing recorded an error yet, surface the last
        # output line instead of leaving only a generic failure message.
        if not (succeeded >= 1 and failed == 0 and returncode == 0) and not errors:
            if last_nonempty:
                tail = last_nonempty
            elif returncode not in (0, None):
                tail = f"yt-dlp exited with code {returncode}"
            else:
                tail = "yt-dlp finished without producing a file"
            add_error(tail)
            self._emit(Event(type="error", message=errors[-1] if errors else tail))

        # If JS runtime warnings were seen and the download failed, append
        # the hint exactly once to the first stored error. A successful
        # download must not gain an error because of a warning.
        if saw_js_warning and errors and not (succeeded >= 1 and failed == 0 and returncode == 0):
            if _JS_RUNTIME_HINT not in errors[0]:
                first_error = errors[0]
                errors[0] = first_error + _JS_RUNTIME_HINT
                if last_error == first_error:
                    last_error = errors[0]

        result = DownloadResult(
            succeeded=succeeded,
            failed=failed,
            files=files,
            errors=errors,
            returncode=returncode,
        )

        if result.ok:
            msg = f"Download finished. {succeeded} file(s) saved."
        elif cancelled:
            msg = "Cancelled"
        elif succeeded > 0 and failed > 0:
            msg = f"Finished with errors. {succeeded} succeeded, {failed} failed."
        else:
            msg = errors[-1] if errors else "Download failed."
        self._emit(Event(type="finished", message=msg))
        return result
