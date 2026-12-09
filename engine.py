from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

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
_FILE_MARKER = "STREAMGET_FILE:"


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
    pause_supported: bool = os.name == "posix"

    def __init__(self, on_event: Callable[[Event], None]):
        self._on_event = on_event
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def _emit(self, event: Event) -> None:
        self._on_event(event)

    def pause(self) -> bool:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return False
        if os.name == "posix":
            try:
                os.kill(proc.pid, signal.SIGSTOP)
                return True
            except Exception:
                return False
        return False

    def resume(self) -> bool:
        with self._lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return False
        if os.name == "posix":
            try:
                os.kill(proc.pid, signal.SIGCONT)
                return True
            except Exception:
                return False
        return False

    def download(self, req: DownloadRequest, cancel_event: threading.Event) -> DownloadResult:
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

        if cancel_event.is_set():
            add_error("Cancelled")
            res = DownloadResult(succeeded=succeeded, failed=failed, files=files, errors=errors, returncode=None)
            self._emit(Event(type="finished", message="Cancelled"))
            return res

        try:
            cmd = build_command(req)
        except Exception as e:
            msg = str(e)
            add_error(msg)
            res = DownloadResult(succeeded=succeeded, failed=failed, files=files, errors=errors, returncode=None)
            self._emit(Event(type="error", message=msg))
            self._emit(Event(type="finished", message=msg))
            return res

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except Exception as e:
            msg = f"Failed to start downloader: {e}"
            add_error(msg)
            res = DownloadResult(succeeded=succeeded, failed=failed, files=files, errors=errors, returncode=None)
            self._emit(Event(type="error", message=msg))
            self._emit(Event(type="finished", message=msg))
            return res

        with self._lock:
            self._proc = proc

        cancelled = False
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                clean = _strip_ansi(line).rstrip("\n").rstrip("\r")
                if clean.strip():
                    last_nonempty = clean

                if cancel_event.is_set():
                    cancelled = True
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
                    break

                parsed = parse_progress_line(clean)
                if parsed is None:
                    if clean:
                        self._emit(Event(type="log", message=clean))
                    continue

                if parsed.type == "log":
                    if parsed.filename:
                        current_filename = parsed.filename
                    self._emit(parsed)
                    continue

                if parsed.type == "progress":
                    if not parsed.filename and current_filename:
                        parsed.filename = current_filename
                    self._emit(parsed)
                    continue

                if parsed.type == "file_finished":
                    path_str = parsed.filepath
                    p = Path(path_str)
                    if path_str and p.exists() and p.is_file():
                        succeeded += 1
                        files.append(str(p))
                        self._emit(Event(type="file_finished", filepath=str(p), filename=p.name, message=clean))
                    else:
                        # marker path does not exist -> do NOT count; append error
                        add_error(f"Reported file missing: {path_str}")
                        self._emit(Event(type="error", message=f"Reported file missing: {path_str}"))
                    continue

                if parsed.type == "error":
                    add_error(parsed.message)
                    self._emit(parsed)
                    continue

                # fallback (should not happen)
                self._emit(parsed)

            # Drain remaining output after cancel/loop end to avoid zombies? proc already handled on cancel.
            if cancelled:
                # ensure process is reaped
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
                add_error("Cancelled")
                returncode = proc.poll()
                res = DownloadResult(
                    succeeded=succeeded,
                    failed=failed,
                    files=files,
                    errors=errors,
                    returncode=returncode,
                )
                self._emit(Event(type="finished", message="Cancelled"))
                return res

            try:
                returncode = proc.wait(timeout=30)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                returncode = proc.wait()
        finally:
            with self._lock:
                self._proc = None

        if returncode != 0 and not errors:
            tail = last_nonempty[-500:] if last_nonempty else f"yt-dlp exited with code {returncode}"
            add_error(tail)

        res = DownloadResult(
            succeeded=succeeded,
            failed=failed,
            files=files,
            errors=errors,
            returncode=returncode,
        )

        # Emit final finished event; UI decides success from DownloadResult.ok.
        if res.ok:
            msg = f"Finished: {succeeded} file(s) downloaded"
        else:
            msg = f"Finished with errors: {succeeded} succeeded, {failed} failed"
        self._emit(Event(type="finished", message=msg))
        return res
