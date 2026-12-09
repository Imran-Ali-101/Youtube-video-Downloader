from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app_paths import bin_dir, subprocess_no_window

YTDLP_URLS = {
    "Windows": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe",
    "Linux": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp",
    "Darwin": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp",
}

FFMPEG_URLS = {
    "Windows": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "Linux": "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
}

ProgressCb = Callable[[int | None, str], None]


@dataclass
class DepStatus:
    name: str
    found: bool
    detail: str = ""
    path: str | None = None
    version: str | None = None


@dataclass
class DependencyReport:
    python: DepStatus
    tkinter: DepStatus
    ffmpeg: DepStatus
    ytdlp: DepStatus

    @property
    def ready(self) -> bool:
        return self.ffmpeg.found and self.ytdlp.found and self.python.found and self.tkinter.found


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def find_ffmpeg() -> Path | None:
    """Locate ffmpeg in the managed bin dir, then PATH, then frozen bundle."""
    system = platform.system()
    exe = "ffmpeg.exe" if system == "Windows" else "ffmpeg"

    # 1. Managed bin dir
    managed = bin_dir() / exe
    if managed.exists():
        return managed

    # 2. PATH
    which = shutil.which(exe)
    if which:
        return Path(which)

    # 3. Frozen bundle
    if is_frozen():
        try:
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                bundle = Path(meipass) / exe
                if bundle.exists():
                    return bundle
        except Exception:
            pass

    return None


def ytdlp_command() -> list[str] | None:
    """Return a command list to run yt-dlp, or None if not found."""
    system = platform.system()
    exe = "yt-dlp.exe" if system == "Windows" else "yt-dlp"

    # 1. Managed bin dir
    managed = bin_dir() / exe
    if managed.exists():
        return [str(managed)]

    # 2. PATH
    which = shutil.which(exe)
    if which:
        return [which]

    # 3. Python module (only when not frozen)
    if not is_frozen() and importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]

    return None


def _run_version(cmd: list[str], timeout: float = 5.0) -> str | None:
    """Run a command and return the first line of stdout, or None on failure."""
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            **subprocess_no_window(),
        )
        if result.returncode == 0:
            output = (result.stdout or "").strip()
            if output:
                return output.splitlines()[0]
            return ""
    except Exception:
        pass
    return None


def _download(
    url: str,
    dest_tmp: Path,
    on_progress: ProgressCb | None = None,
    cancel: Callable[[], bool] | None = None,
) -> None:
    """Download url to dest_tmp using urllib, with progress and cancel support."""
    import urllib.request

    headers = {"User-Agent": "StreamGet/2.1"}
    req = urllib.request.Request(url, headers=headers)

    with urllib.request.urlopen(req, timeout=30) as response:
        content_length = response.headers.get("Content-Length")
        total = int(content_length) if content_length else None

        if on_progress:
            on_progress(None, f"Starting download: {url}")

        chunk_size = 256 * 1024  # 256 KiB
        received = 0
        last_logged_pct = -10

        with open(dest_tmp, "wb") as f:
            while True:
                if cancel and cancel():
                    # close file handle before unlink on Windows-safe path
                    f.close()
                    try:
                        dest_tmp.unlink(missing_ok=True)
                    except Exception:
                        pass
                    raise RuntimeError("Download cancelled.")
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                f.write(chunk)
                received += len(chunk)

                if on_progress and total and total > 0:
                    pct = min(int(received / total * 100), 100)
                    if pct >= last_logged_pct + 10 or pct == 100:
                        last_logged_pct = pct
                        on_progress(pct, f"Downloading... {pct}%")

        if on_progress:
            mb = received / (1024 * 1024)
            on_progress(100, f"Download complete: {mb:.1f} MB")


def _extract_binaries(archive_path: Path, dest_dir: Path) -> None:
    """Extract ffmpeg/ffprobe binaries from a zip or tar.xz archive into dest_dir.

    Only basenames {ffmpeg, ffmpeg.exe, ffprobe, ffprobe.exe} are written,
    and only directly into dest_dir (traversal-safe).
    """
    allowed = {"ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe"}
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    def _safe_target(name: str) -> Path | None:
        basename = os.path.basename(name)
        if basename not in allowed:
            return None
        target = (dest_dir / basename)
        try:
            if not target.resolve().is_relative_to(dest_resolved):
                return None
        except Exception:
            # Fallback for older path semantics; ensure it's directly under dest_dir
            if target.parent.resolve() != dest_resolved:
                return None
        return target

    if zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path) as zf:
            for member in zf.namelist():
                # skip directory entries
                if member.endswith("/"):
                    continue
                target = _safe_target(member)
                if target is None:
                    continue
                with zf.open(member) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
    elif tarfile.is_tarfile(archive_path):
        with tarfile.open(archive_path) as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                target = _safe_target(member.name)
                if target is None:
                    continue
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
    else:
        raise RuntimeError(f"Unsupported archive format: {archive_path.name}")

    # Set executable bit on POSIX
    if platform.system() != "Windows":
        for name in allowed:
            bin_file = dest_dir / name
            if bin_file.exists():
                try:
                    bin_file.chmod(0o755)
                except Exception:
                    pass


def check_dependencies() -> DependencyReport:
    """Check availability of python, tkinter, ffmpeg, yt-dlp. Never raises."""
    try:
        system = platform.system()
        exe_py = "python.exe" if system == "Windows" else "python3"
        python_path = shutil.which(exe_py) or shutil.which("python") or sys.executable

        python_version = sys.version.splitlines()[0]
        python_detail = python_version
        if is_frozen():
            python_detail += " (embedded)"
        python_status = DepStatus(
            name="python",
            found=True,
            detail=python_detail,
            path=str(python_path) if python_path else None,
            version=platform.python_version(),
        )
    except Exception as exc:
        python_status = DepStatus(name="python", found=True, detail=str(exc))

    # Tkinter
    try:
        import tkinter  # type: ignore

        tkinter_found = True
        tkinter_version = str(getattr(tkinter, "TkVersion", ""))
        tkinter_detail = tkinter_version
    except Exception as exc:
        tkinter_found = False
        tkinter_version = None
        tkinter_detail = str(exc)

    tkinter_status = DepStatus(
        name="tkinter",
        found=tkinter_found,
        detail=tkinter_detail,
        version=tkinter_version,
    )

    # FFmpeg
    try:
        ffmpeg_path = find_ffmpeg()
        ffmpeg_version: str | None = None
        if ffmpeg_path:
            ffmpeg_version = _run_version([str(ffmpeg_path), "-version"], timeout=5)
        ffmpeg_status = DepStatus(
            name="ffmpeg",
            found=ffmpeg_path is not None,
            detail=str(ffmpeg_path) if ffmpeg_path else "Not found",
            path=str(ffmpeg_path) if ffmpeg_path else None,
            version=ffmpeg_version,
        )
    except Exception as exc:
        ffmpeg_status = DepStatus(name="ffmpeg", found=False, detail=str(exc))

    # yt-dlp
    try:
        ytdlp_cmd = ytdlp_command()
        ytdlp_version: str | None = None
        if ytdlp_cmd:
            ytdlp_version = _run_version(ytdlp_cmd + ["--version"], timeout=5)
        ytdlp_status = DepStatus(
            name="yt-dlp",
            found=ytdlp_cmd is not None,
            detail=str(ytdlp_cmd[0]) if ytdlp_cmd else "Not found",
            path=str(ytdlp_cmd[0]) if ytdlp_cmd else None,
            version=ytdlp_version,
        )
    except Exception as exc:
        ytdlp_status = DepStatus(name="yt-dlp", found=False, detail=str(exc))

    return DependencyReport(
        python=python_status,
        tkinter=tkinter_status,
        ffmpeg=ffmpeg_status,
        ytdlp=ytdlp_status,
    )


def install_ytdlp(
    on_progress: ProgressCb | None = None,
    cancel: Callable[[], bool] | None = None,
) -> Path:
    """Download and install yt-dlp into the managed bin directory."""
    system = platform.system()
    url = YTDLP_URLS.get(system)
    if not url:
        raise RuntimeError(
            "Unsupported platform. Please download yt-dlp manually and place it in the StreamGet bin directory."
        )

    bindir = bin_dir()
    exe = "yt-dlp.exe" if system == "Windows" else "yt-dlp"
    target = bindir / exe
    tmp = target.with_suffix(target.suffix + ".part") if target.suffix else Path(str(target) + ".part")

    if on_progress:
        on_progress(None, "Downloading yt-dlp...")

    _download(url, tmp, on_progress, cancel)

    os.replace(tmp, target)

    # Set executable on POSIX
    if system != "Windows":
        try:
            target.chmod(0o755)
        except Exception:
            pass

    # Verify installation
    verify_cmd = [str(target), "--version"]
    version_output = _run_version(verify_cmd, timeout=10)
    if not version_output:
        # Clean up bad binary
        try:
            target.unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError("yt-dlp installation verification failed.")

    if on_progress:
        on_progress(100, "yt-dlp installed successfully.")

    return target


def install_ffmpeg(
    on_progress: ProgressCb | None = None,
    cancel: Callable[[], bool] | None = None,
) -> Path:
    """Download and install ffmpeg into the managed bin directory."""
    system = platform.system()
    url = FFMPEG_URLS.get(system)
    if not url:
        raise RuntimeError(
            "Unsupported platform. Please install ffmpeg manually and restart StreamGet."
        )

    bindir = bin_dir()
    archive_name = "ffmpeg_archive"
    if system == "Windows":
        archive_name += ".zip"
    else:
        archive_name += ".tar.xz"

    archive_path = bindir / archive_name
    tmp_archive = Path(str(archive_path) + ".part")

    if on_progress:
        on_progress(None, "Downloading ffmpeg...")

    try:
        _download(url, tmp_archive, on_progress, cancel)
        os.replace(tmp_archive, archive_path)

        if on_progress:
            on_progress(None, "Extracting ffmpeg binaries...")

        _extract_binaries(archive_path, bindir)
    finally:
        # Clean up archive
        try:
            archive_path.unlink(missing_ok=True)
        except Exception:
            pass
        try:
            tmp_archive.unlink(missing_ok=True)
        except Exception:
            pass

    # Verify installation
    ffmpeg_exe = bindir / ("ffmpeg.exe" if system == "Windows" else "ffmpeg")
    verify_cmd = [str(ffmpeg_exe), "-version"]
    version_output = _run_version(verify_cmd, timeout=10)
    if not version_output:
        raise RuntimeError("ffmpeg installation verification failed.")

    if on_progress:
        on_progress(100, "ffmpeg installed successfully.")

    return ffmpeg_exe


def install_missing(
    report: DependencyReport,
    on_progress: ProgressCb | None = None,
    cancel: Callable[[], bool] | None = None,
) -> None:
    """Install any missing dependencies (yt-dlp first, then ffmpeg)."""
    if not report.ytdlp.found:
        if on_progress:
            on_progress(None, "Installing yt-dlp...")
        install_ytdlp(on_progress, cancel)

    if not report.ffmpeg.found:
        if on_progress:
            on_progress(None, "Installing ffmpeg...")
        install_ffmpeg(on_progress, cancel)

    if on_progress:
        on_progress(100, "All dependencies installed.")
