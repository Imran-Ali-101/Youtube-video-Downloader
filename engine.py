from __future__ import annotations

import os
import re
import signal
import subprocess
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
MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".flac", ".opus", ".avi", ".wmv", ".ts"}
_COMPONENT_RE = re.compile(r"\.f\d{3,4}\.")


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


def _is_tempish(path: Path) -> bool:
    name = path.name
    return name.endswith(".part") or name.endswith(".ytdl") or ".part-" in name or ".temp" in name


def _is_component(path: Path) -> bool:
    return bool(_COMPONENT_RE.search(path.name))


def _resolve_marker(
    marker: str,
    save_dir: Path,
    merger_candidates: list[str],
    counted: set[str],
    start_time: float,
) -> str | None:
    marker_path = Path(marker)
    marker_stem = marker_path.stem

    # 1. marker itself exists+is_file
    if marker_path.exists() and marker_path.is_file():
        return str(marker_path)

    # 2. merger candidates: prefer same-stem as marker, else if exactly one candidate
    valid_candidates: list[Path] = []
    for cand in merger_candidates:
        p = Path(cand)
        if p.exists() and p.is_file() and not _is_tempish(p) and not _is_component(p):
            valid_candidates.append(p)
    same_stem = [p for p in valid_candidates if p.stem == marker_stem]
    if same_stem:
        # pick newest among same-stem
        pick = max(same_stem, key=lambda p: p.stat().st_mtime)
        return str(pick)
    if len(valid_candidates) == 1:
        return str(valid_candidates[0])

    # 3. glob save_dir / f"{marker_stem}.*" excluding .part/.ytdl/.temp and components
    globbed: list[Path] = []
    if marker_stem:
        for p in save_dir.glob(f"{marker_stem}.*"):
            if not p.is_file() or _is_tempish(p) or _is_component(p):
                continue
            try:
                if p.stat().st_size <= 0:
                    continue
            except Exception:
                continue
            globbed.append(p)
    if globbed:
        pick = max(globbed, key=lambda p: p.stat().st_mtime)
        return str(pick)

    # 4. scan save_dir iterdir: media ext, size>0, recent, not component, not counted
    recents: list[Path] = []
    try:
        entries = list(save_dir.iterdir())
    except Exception:
        entries = []
    for p in entries:
        if not p.is_file():
            continue
        if p.suffix.lower() not in MEDIA_EXTS:
            continue
        if _is_tempish(p) or _is_component(p):
            continue
        try:
            st = p.stat()
        except Exception:
            continue
        if st.st_size <= 0:
            continue
        if st.st_mtime < (start_time - 2):
            continue
        sp = str(p)
        if sp in counted:
            continue
        recents.append(p)
    same_stem_recent = [p for p in recents if p.stem == marker_stem]
    if same_stem_recent:
        pick = max(same_stem_recent, key=lambda p: p.stat().st_mtime)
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


@dataclass
class Event:
    type: str  # "log" | "progress" | "file_finished" | "finished" | "error"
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

    cmd = list(req.ytdlp_cmd) + [
        "--newline",
        "--no-color",
        "--progress",
        "-o",
        str(req.save_dir / "%(title).150s (%(height)sp).%(ext)s"),
        "--print",
        f"after_move:{_FILE_MARKER}%(filepath)s",
    ]

    cmd += ["-f", _format_for(req)]

    if req.container in ("mp4", "webm"):
        cmd += ["--merge-output-format", req.container]

    if req.ffmpeg_path is not None:
        cmd += ["--ffmpeg-location", str(req.ffmpeg_path.parent)]

    has_playlist_range = (
        (req.playlist_start is not None and req.playlist_start > 1)
        or (req.playlist_end is not None)
    )
    if has_playlist_range:
        start = req.playlist_start if req.playlist_start is not None else 1
        end = req.playlist_end if req.playlist_end is not None else ""
        cmd += ["--playlist-items", f"{start}-{end}", "--ignore-errors"]

    if req.embed_thumbnail:
        cmd += ["--write-thumbnail", "--embed-thumbnail"]
    if req.embed_subtitles:
        cmd += ["--write-subs", "--embed-subs", "--sub-langs", "en.*,.*"]
    if req.no_playlist:
        cmd += ["--no-playlist"]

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

    # File marker emitted by --print "STREAMGET_FILE:%(filepath)s"
    if raw.startswith(_FILE_MARKER):
        path = raw[len(_FILE_MARKER):].strip()
        return Event(type="file_finished", filepath=path, message=raw)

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

    def _terminate(self, proc: subprocess.Popen[str]) -> None:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass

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

        def add_error(msg: str) -> None:
            nonlocal failed, last_error
            msg = (msg or "").strip()
            if not msg:
                return
            # dedup consecutive identical errors
            if not errors or errors[-1] != msg:
                errors.append(msg)
            last_error = msg
            failed += 1

        def make_result(rc: int | None) -> DownloadResult:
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
            res = make_result(None)
            self._emit(Event(type="error", message=msg))
            self._emit(Event(type="finished", message=msg))
            with self._lock:
                self._active_pause_event = None
                self._active_cancel_event = None
            return res

        try:
            from queue import Empty, Queue
            from app_paths import child_env

            nonlocal_succeeded = [succeeded]
            cancelled = False
            final_returncode = None

            def handle_line(clean: str) -> None:
                nonlocal last_nonempty, current_filename
                if clean.strip():
                    last_nonempty = clean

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
                    p = Path(path_str)
                    if path_str and p.exists() and p.is_file():
                        resolved = str(p)
                        if resolved not in counted:
                            counted.add(resolved)
                            nonlocal_succeeded[0] += 1
                            files.append(resolved)
                            self._emit(Event(type="file_finished", filepath=resolved, filename=p.name, message=clean))
                    else:
                        unresolved_markers.append(path_str)
                    return

                if parsed.type == "error":
                    add_error(parsed.message)
                    self._emit(parsed)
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
                        **subprocess_no_window(),
                    )
                except Exception as e:
                    msg = f"Failed to start downloader: {e}"
                    add_error(msg)
                    res = make_result(None)
                    self._emit(Event(type="error", message=msg))
                    self._emit(Event(type="finished", message=msg))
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
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                    add_error("Cancelled")
                    res = make_result(proc.poll())
                    self._emit(Event(type="finished", message="Cancelled"))
                    cleanup_active()
                    return res

                if intentional_pause:
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        pass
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

        # sync back succeeded counter
        succeeded = nonlocal_succeeded[0]

        # Resolve markers that pointed at pre-merge component files (or were missing for other reasons).
        for marker in unresolved_markers:
            resolved = _resolve_marker(marker, req.save_dir, merger_candidates, counted, start_time)
            if resolved and resolved not in counted:
                counted.add(resolved)
                succeeded += 1
                files.append(resolved)
                p = Path(resolved)
                self._emit(Event(type="file_finished", filepath=resolved, filename=p.name, message=f"Resolved: {marker} -> {resolved}"))
            elif resolved and resolved in counted:
                # duplicate of an already-counted file; ignore
                pass
            else:
                add_error(f"Reported file missing: {marker}")
                self._emit(Event(type="error", message=f"Reported file missing: {marker}"))

        returncode = final_returncode
        # Final accounting by return code (only if we didn't already fail it)
        if returncode != 0:
            if last_error:
                # last_error already counted via add_error
                pass
            else:
                tail = last_nonempty or f"yt-dlp exited with code {returncode}"
                add_error(tail)
                self._emit(Event(type="error", message=tail))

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
