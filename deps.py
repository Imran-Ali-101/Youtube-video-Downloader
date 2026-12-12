from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app_paths import bin_dir, libs_dir, subprocess_no_window

YTDLP_URLS = {
    "Windows": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe",
    # Standalone x86_64 build. Use ytdlp_url() to resolve per-architecture URLs.
    "Linux": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux",
    "Darwin": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp",
}

YTDLP_LINUX_AARCH64_URL = (
    "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux_aarch64"
)

# JavaScript runtimes accepted by yt-dlp's --js-runtimes flag, in preference order.
# deno is yt-dlp's default; node must be enabled explicitly.
JS_RUNTIME_NAMES = ("deno", "node", "bun", "qjs")

DENO_URL_TEMPLATE = "https://github.com/denoland/deno/releases/latest/download/{asset}"


def js_runtime_url(system: str | None = None, machine: str | None = None) -> str | None:
    """Return the download URL for deno on system, architecture-aware."""
    if system is None:
        system = platform.system()
    if system not in ("Windows", "Linux"):
        return None
    if machine is None:
        machine = platform.machine()
    is_arm = (machine or "").lower() in {"aarch64", "arm64"}
    if system == "Windows":
        asset = (
            "deno-aarch64-pc-windows-msvc.zip"
            if is_arm
            else "deno-x86_64-pc-windows-msvc.zip"
        )
    else:
        asset = (
            "deno-aarch64-unknown-linux-gnu.zip"
            if is_arm
            else "deno-x86_64-unknown-linux-gnu.zip"
        )
    return DENO_URL_TEMPLATE.format(asset=asset)


def ytdlp_url(system: str | None = None, machine: str | None = None) -> str | None:
    """Return the download URL for yt-dlp on system, architecture-aware on Linux."""
    if system is None:
        system = platform.system()
    if system == "Linux":
        if machine is None:
            machine = platform.machine()
        if (machine or "").lower() in {"aarch64", "arm64"}:
            return YTDLP_LINUX_AARCH64_URL
        return YTDLP_URLS["Linux"]
    return YTDLP_URLS.get(system)


FFMPEG_LINUX_URL_TEMPLATE = (
    "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-{arch}-static.tar.xz"
)

FFMPEG_URLS = {
    "Windows": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    # Default Linux build (amd64). Use ffmpeg_url() to resolve per-architecture URLs.
    "Linux": FFMPEG_LINUX_URL_TEMPLATE.format(arch="amd64"),
}

# johnvansickle.com static builds: amd64, arm64, armhf.
_FFMPEG_LINUX_ARCHES = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "armv7l": "armhf",
    "armv6l": "armhf",
    "armhf": "armhf",
}


def ffmpeg_linux_arch(machine: str | None = None) -> str:
    """Map a platform.machine() value to a johnvansickle.com build arch."""
    if machine is None:
        machine = platform.machine()
    return _FFMPEG_LINUX_ARCHES.get((machine or "").lower(), "amd64")


def ffmpeg_url(system: str | None = None, machine: str | None = None) -> str | None:
    """Return the download URL for ffmpeg on system, architecture-aware on Linux."""
    if system is None:
        system = platform.system()
    if system == "Linux":
        return FFMPEG_LINUX_URL_TEMPLATE.format(arch=ffmpeg_linux_arch(machine))
    return FFMPEG_URLS.get(system)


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
    webview: DepStatus = field(default_factory=lambda: DepStatus("webview", True, detail=""))
    js_runtime: DepStatus = field(
        default_factory=lambda: DepStatus("js-runtime", False, detail="Not checked")
    )

    @property
    def ready(self) -> bool:
        return (
            self.python.found
            and self.ffmpeg.found
            and self.ytdlp.found
            and self.webview.found
            and self.js_runtime.found
        )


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


def find_js_runtime() -> str | None:
    """Return a yt-dlp --js-runtimes value (name:/abs/path), or None. Never raises."""
    try:
        windows = platform.system() == "Windows"
    except Exception:
        windows = False

    suffixes = ("", ".exe") if windows else ("",)

    try:
        managed_dir: Path | None = bin_dir()
    except Exception:
        managed_dir = None

    for name in JS_RUNTIME_NAMES:
        # 1. Managed bin dir (bundled runtime)
        if managed_dir is not None:
            for suffix in suffixes:
                candidate = managed_dir / f"{name}{suffix}"
                try:
                    if candidate.exists():
                        return f"{name}:{os.path.abspath(str(candidate))}"
                except Exception:
                    pass

        # 2. PATH
        try:
            which = shutil.which(name)
        except Exception:
            which = None
        if which:
            return f"{name}:{os.path.abspath(str(which))}"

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


PROGRESS_STEP = 1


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
                    pct = min(int(received * 100 // total), 100)
                    if pct >= last_logged_pct + PROGRESS_STEP or pct == 100:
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




def webview_available() -> bool:
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    return True


# Legacy manylinux tag aliases mapped to the (major, minor) glibc they require.
_LEGACY_MANYLINUX = {
    "manylinux1": (2, 5),
    "manylinux2010": (2, 12),
    "manylinux2014": (2, 17),
}


def _parse_manylinux(tag: str) -> tuple[int, int, str] | None:
    """Parse a manylinux tag into (glibc_major, glibc_minor, arch), or None."""
    for legacy, (major, minor) in _LEGACY_MANYLINUX.items():
        if tag.startswith(legacy + "_"):
            arch = tag[len(legacy) + 1 :]
            return (major, minor, arch) if arch else None
    if not tag.startswith("manylinux_"):
        return None
    parts = tag[len("manylinux_") :].split("_", 2)
    if len(parts) != 3:
        return None
    try:
        major, minor = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    arch = parts[2]
    if not arch:
        return None
    return major, minor, arch


def _manylinux_arch(machine: str | None = None) -> str:
    """Map a platform.machine() value to a manylinux arch suffix."""
    if machine is None:
        machine = platform.machine()
    return {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "aarch64": "aarch64",
        "arm64": "aarch64",
        "armv7l": "armv7l",
    }.get((machine or "").lower(), "x86_64")


def _host_platform_tag(windows: bool | None = None) -> str:
    """Compute the wheel platform tag for this host."""
    if windows is None:
        windows = sys.platform.startswith("win")
    if windows:
        return "win_amd64"
    return f"manylinux_2_17_{_manylinux_arch()}"


def _select_wheel(filenames: list[str], *, python_tag: str, platform_tag: str) -> str | None:
    """Select best wheel filename for host python/platform.

    Parses wheel tags (last 3 fields: python-abi-platform). Supports dot-compressed
    tags (e.g. cp311.cp312, py2.py3, abi3). Deterministic: highest score wins, first
    wins ties.
    """
    def parse_tags(name: str):
        if not name.endswith(".whl"):
            return None
        base = name[:-4]
        parts = base.split("-")
        # {distribution}-{version}(-{build})?-{py}-{abi}-{plat}.whl
        if len(parts) < 5:
            return None
        pytag, abitag, plat = parts[-3], parts[-2], parts[-1]
        return pytag.split("."), abitag.split("."), plat

    host_manylinux = _parse_manylinux(platform_tag)

    def platform_ok(plat: str) -> bool:
        if plat == "any":
            return True
        if plat == platform_tag:
            return True
        wheel_manylinux = _parse_manylinux(plat)
        if host_manylinux is not None and wheel_manylinux is not None:
            host_major, host_minor, host_arch = host_manylinux
            wheel_major, wheel_minor, wheel_arch = wheel_manylinux
            # Same arch and the wheel requires no newer glibc than the host has.
            if wheel_arch == host_arch and (wheel_major, wheel_minor) <= (host_major, host_minor):
                return True
        return False

    best_name: str | None = None
    best_score: tuple[int, int] | None = None
    for name in filenames:
        parsed = parse_tags(name)
        if not parsed:
            continue
        pytags, abitags, plat = parsed
        if not platform_ok(plat):
            continue
        cp_tag = f"cp{python_tag}"
        if cp_tag in pytags:
            py_specific = 2
        elif "abi3" in abitags or "py3" in pytags:
            # abi3 wheels are compatible with newer CPython; py3/py2.py3 are universal
            py_specific = 1
        else:
            py_specific = 0
        if py_specific <= 0:
            continue
        plat_specific = 2 if plat != "any" else 1
        score = (plat_specific + py_specific, plat_specific, py_specific)
        if best_score is None or score > best_score:
            best_score = score
            best_name = name
    return best_name


def _pypi_wheel_url(package: str, *, python_tag: str, platform_tag: str) -> str:
    """Resolve a downloadable artifact URL for package.

    Prefers a compatible wheel (via _select_wheel). If no compatible wheel exists,
    falls back to a latest-release sdist (.tar.gz/.zip). Raises RuntimeError only
    when neither is available.
    """
    import json
    import urllib.request

    url = f"https://pypi.org/pypi/{package}/json"
    req = urllib.request.Request(url, headers={"User-Agent": "StreamGet/2.1"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))

    files = data.get("urls") or []

    wheel_names: list[str] = []
    wheel_name_to_url: dict[str, str] = {}
    sdist_names: list[str] = []
    sdist_name_to_url: dict[str, str] = {}

    def collect(file_list):
        for f in file_list:
            fn = f.get("filename") or ""
            u = f.get("url") or ""
            if not fn or not u:
                continue
            pt = (f.get("packagetype") or "").lower()
            if fn.endswith(".whl"):
                if fn not in wheel_name_to_url:
                    wheel_names.append(fn)
                    wheel_name_to_url[fn] = u
            elif pt == "sdist" or fn.endswith((".tar.gz", ".zip", ".tgz")):
                if fn not in sdist_name_to_url:
                    sdist_names.append(fn)
                    sdist_name_to_url[fn] = u

    collect(files)

    if not wheel_names or not sdist_names:
        releases = data.get("releases") or {}
        for ver_files in releases.values():
            collect(ver_files)

    chosen = _select_wheel(wheel_names, python_tag=python_tag, platform_tag=platform_tag)
    if chosen and chosen in wheel_name_to_url:
        return wheel_name_to_url[chosen]

    # sdist fallback (prefer tar.gz, then zip, then any)
    for ext_order in (".tar.gz", ".tgz", ".zip"):
        for fn in sdist_names:
            if fn.endswith(ext_order):
                return sdist_name_to_url[fn]
    if sdist_names:
        return sdist_name_to_url[sdist_names[0]]

    raise RuntimeError(
        f"Could not find a compatible wheel or sdist for {package} (python_tag={python_tag}, platform_tag={platform_tag})"
    )


def _extract_wheel(archive: Path, dest: Path) -> None:
    # zipfile only; every member resolved must stay under dest (traversal → skip member);
    # extract as-is into dest (wheel layout: packages + .dist-info at top level)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            name = member.filename
            if not name or name.endswith("/"):
                # create dir safely
                target_dir = (dest / name)
                try:
                    resolved = target_dir.resolve()
                    if not (resolved == dest_resolved or str(resolved).startswith(str(dest_resolved) + os.sep)):
                        continue
                except Exception:
                    continue
                target_dir.mkdir(parents=True, exist_ok=True)
                continue
            target = dest / name
            try:
                resolved = target.resolve()
            except Exception:
                continue
            if not str(resolved).startswith(str(dest_resolved) + os.sep):
                # traversal or absolute escape
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _extract_sdist(archive: Path, dest: Path) -> None:
    """Extract an sdist (.tar.gz/.tgz/.zip) into dest.

    - Strips a single common top-level directory (e.g. proxy_tools-0.1.0/).
    - Traversal-safe (resolved paths must stay under dest).
    - Skips root-level metadata files after stripping: setup.py, setup.cfg,
      pyproject.toml, PKG-INFO, README*, LICENSE*, MANIFEST.in, and *.egg-info dirs.
    """
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()

    def iter_members():
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as zf:
                infos = [m for m in zf.infolist() if m.filename and not m.filename.endswith("/")]
                names = [m.filename for m in infos]
                prefix = _sdist_strip_prefix(names)
                for m in infos:
                    yield m.filename, prefix, lambda mm=m, z=zf: z.open(mm)
            return
        # tar.gz/tgz/tar
        with tarfile.open(archive, "r:*") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            names = [m.name for m in members]
            prefix = _sdist_strip_prefix(names)
            for m in members:
                def opener(mm=m, t=tf):
                    f = t.extractfile(mm)
                    if f is None:
                        raise RuntimeError(f"Could not extract {mm.name}")
                    return f
                yield m.name, prefix, opener

    # We need to compute prefix once; re-open archives to stream.
    # Simpler: read names first.
    names: list[str] = []
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            names = [m.filename for m in zf.infolist() if m.filename and not m.filename.endswith("/")]
    elif tarfile.is_tarfile(archive):
        with tarfile.open(archive, "r:*") as tf:
            names = [m.name for m in tf.getmembers() if m.isfile()]
    else:
        raise RuntimeError(f"Unsupported sdist archive format: {archive.name}")
    prefix = _sdist_strip_prefix(names)

    def should_skip(rel_name: str) -> bool:
        # rel_name uses posix-ish separators
        rel = rel_name.lstrip("/")
        if not rel:
            return True
        parts = rel.split("/")
        base = parts[0]
        # skip top-level egg-info dirs entirely (and their contents)
        if base.endswith(".egg-info"):
            return True
        # only filter metadata at root level (after strip)
        if len(parts) == 1:
            lower = base.lower()
            if base in {"setup.py", "setup.cfg", "pyproject.toml", "PKG-INFO", "MANIFEST.in"}:
                return True
            if lower.startswith("readme") or lower.startswith("license") or lower.startswith("copying"):
                return True
        return False

    def safe_target(rel_name: str) -> Path | None:
        rel = rel_name.lstrip("/")
        if not rel or should_skip(rel):
            return None
        # normalize away .. by resolving
        target = dest / rel
        try:
            resolved = target.resolve()
        except Exception:
            return None
        if not (str(resolved).startswith(str(dest_resolved) + os.sep) or resolved == dest_resolved):
            return None
        # also reject any .. path component explicitly
        if any(part == ".." for part in Path(rel).parts):
            return None
        return target

    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                if not member.filename or member.filename.endswith("/"):
                    continue
                rel = _strip_sdist_prefix(member.filename, prefix)
                target = safe_target(rel)
                if target is None:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        return

    with tarfile.open(archive, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            rel = _strip_sdist_prefix(member.name, prefix)
            target = safe_target(rel)
            if target is None:
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _sdist_strip_prefix(names: list[str]) -> str | None:
    # Common top-level dir (e.g. "proxy_tools-0.1.0/"); strip only if there is
    # exactly one such top-level component and it looks like a dir prefix.
    tops: set[str] = set()
    for n in names:
        if n.startswith("./"):
            n = n[2:]
        if not n or n.startswith("/"):
            continue
        parts = n.split("/")
        # ignore traversal/odd names when deciding prefix; they'll be filtered later
        if any(p in ("..", "") for p in parts):
            continue
        top = parts[0]
        if top:
            tops.add(top)
    if len(tops) == 1:
        top = next(iter(tops))
        # only strip if members actually have a subpath (i.e. dir prefix)
        for raw in names:
            nn = raw[2:] if raw.startswith("./") else raw
            if nn.startswith(top + "/"):
                return top
    return None


def _strip_sdist_prefix(name: str, prefix: str | None) -> str:
    n = name[2:] if name.startswith("./") else name
    if prefix and (n == prefix or n.startswith(prefix + "/")):
        n = n[len(prefix) + 1 :]
    return n


def _import_webview():
    """Import and return the webview module (kept separate so tests can mock it)."""
    import webview  # noqa: F401

    return webview


def install_webview_stack(on_progress: ProgressCb | None = None, cancel: Callable[[], bool] | None = None) -> Path:
    # Packages: always pywebview + bottle + proxy_tools + typing_extensions.
    # On Windows also pythonnet + clr_loader + cffi + pycparser (WebView2/.NET backend).
    # Linux/macOS GTK/Qt/objc backends are system-provided (not pip-installed here).
    python_tag = f"{sys.version_info.major}{sys.version_info.minor}"
    platform_tag = _host_platform_tag()
    packages: list[tuple[str, str, str]] = [
        ("pywebview", python_tag, platform_tag),
        ("bottle", python_tag, platform_tag),
        ("proxy_tools", python_tag, platform_tag),
        ("typing_extensions", python_tag, platform_tag),
    ]
    if sys.platform.startswith("win"):
        packages += [
            ("pythonnet", python_tag, "win_amd64"),
            ("clr_loader", python_tag, "win_amd64"),
            ("cffi", python_tag, "win_amd64"),
            ("pycparser", python_tag, "win_amd64"),
        ]

    dest_dir = libs_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)

    total = len(packages)
    pending_markers: list[Path] = []
    for i, (package, py_tag, plat_tag) in enumerate(packages, start=1):
        marker = dest_dir / f".installed-{package}"
        if marker.exists():
            if on_progress:
                on_progress(None, f"Skipping {package} (already installed)")
            continue
        if on_progress:
            on_progress(None, f"Resolving {package} ({i}/{total})...")
        artifact_url = _pypi_wheel_url(package, python_tag=py_tag, platform_tag=plat_tag)
        artifact_name = os.path.basename(artifact_url.split("?")[0])
        artifact_path = dest_dir / artifact_name
        tmp_path = Path(str(artifact_path) + ".part")
        if on_progress:
            on_progress(None, f"Downloading {package}...")
        _download(artifact_url, tmp_path, on_progress, cancel)
        os.replace(tmp_path, artifact_path)
        if on_progress:
            on_progress(None, f"Extracting {package}...")
        lower = artifact_name.lower()
        if lower.endswith(".whl") or lower.endswith(".zip"):
            _extract_wheel(artifact_path, dest_dir)
        elif lower.endswith(".tar.gz") or lower.endswith(".tgz") or tarfile.is_tarfile(artifact_path):
            _extract_sdist(artifact_path, dest_dir)
        else:
            # best-effort: try wheel/zip then tar
            try:
                _extract_wheel(artifact_path, dest_dir)
            except Exception:
                _extract_sdist(artifact_path, dest_dir)
        try:
            artifact_path.unlink(missing_ok=True)
        except Exception:
            pass
        # Defer marker writes until after `import webview` succeeds, so a failed
        # verification never makes a later retry skip the downloads.
        pending_markers.append(marker)

    # verify
    libs = str(dest_dir)
    if libs not in sys.path:
        sys.path.insert(0, libs)
    try:
        import importlib
        importlib.invalidate_caches()
    except Exception:
        pass
    try:
        _import_webview()
    except Exception as e:
        raise RuntimeError(f"pywebview installed but could not be imported: {e}") from e

    for marker in pending_markers:
        try:
            marker.write_text("ok\n", encoding="utf-8")
        except Exception:
            pass

    if on_progress:
        on_progress(100, "WebView stack installed.")
    return dest_dir


def install_webview2_runtime(on_progress: ProgressCb | None = None, cancel: Callable[[], bool] | None = None) -> None:
    # Windows only else RuntimeError("WebView2 runtime is only needed on Windows")
    if not sys.platform.startswith("win"):
        raise RuntimeError("WebView2 runtime is only needed on Windows")
    exe = bin_dir() / "MicrosoftEdgeWebView2RuntimeInstaller.exe"
    tmp = Path(str(exe) + ".part")
    url = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
    if on_progress:
        on_progress(None, "Downloading WebView2 runtime...")
    _download(url, tmp, on_progress, cancel)
    os.replace(tmp, exe)
    if on_progress:
        on_progress(None, "Installing WebView2 runtime...")
    result = subprocess.run([str(exe), "/silent", "/install"], capture_output=True, text=True, timeout=600, **subprocess_no_window())
    if result.returncode != 0:
        raise RuntimeError(f"WebView2 runtime installer failed with exit code {result.returncode}")
    if on_progress:
        on_progress(100, "WebView2 runtime installed.")


def check_webview2() -> bool | None:
    # None if platform != win32.
    if not sys.platform.startswith("win"):
        return None
    # check directories
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates = [
        Path(pf86) / "Microsoft" / "EdgeWebView" / "Application",
        Path(pf) / "Microsoft" / "EdgeWebView" / "Application",
        # Per-user installs land under %LOCALAPPDATA%.
        Path(local) / "Microsoft" / "EdgeWebView" / "Application",
    ]
    for base in candidates:
        try:
            if base.exists():
                for child in base.iterdir():
                    if child.is_dir() and (child / "msedgewebview2.exe").exists():
                        return True
                    # also look for EmbeddedBrowserWebView.dll as specified
                    if child.is_dir() and (child / "EmbeddedBrowserWebView.dll").exists():
                        return True
        except Exception:
            pass
    # registry (machine-wide and per-user)
    try:
        import winreg  # type: ignore
        client_key = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        checks = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_CURRENT_USER, client_key),
        ]
        for root, key_path in checks:
            try:
                with winreg.OpenKey(root, key_path) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    if pv:
                        return True
            except Exception:
                continue
    except Exception:
        pass
    return False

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
        ffmpeg_found = ffmpeg_path is not None and ffmpeg_version is not None
        if ffmpeg_path and ffmpeg_version is None:
            ffmpeg_detail = f"{ffmpeg_path} exists but could not be run"
        elif ffmpeg_path:
            ffmpeg_detail = str(ffmpeg_path)
        else:
            ffmpeg_detail = "Not found"
        ffmpeg_status = DepStatus(
            name="ffmpeg",
            found=ffmpeg_found,
            detail=ffmpeg_detail,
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
        ytdlp_found = ytdlp_cmd is not None and ytdlp_version is not None
        ytdlp_path = str(ytdlp_cmd[0]) if ytdlp_cmd else None
        if ytdlp_cmd and ytdlp_version is None:
            ytdlp_detail = f"{ytdlp_path} exists but could not be run"
        elif ytdlp_cmd:
            ytdlp_detail = ytdlp_path or "Found"
        else:
            ytdlp_detail = "Not found"
        ytdlp_status = DepStatus(
            name="yt-dlp",
            found=ytdlp_found,
            detail=ytdlp_detail,
            path=ytdlp_path,
            version=ytdlp_version,
        )
    except Exception as exc:
        ytdlp_status = DepStatus(name="yt-dlp", found=False, detail=str(exc))

    # JavaScript runtime (deno/node/bun/qjs)
    try:
        js_value = find_js_runtime()
        js_path: str | None = None
        js_version: str | None = None
        if js_value:
            # Split on the first ":" only, so Windows paths keep their drive letter.
            _js_name, _sep, js_path = js_value.partition(":")
            if not js_path:
                js_path = None
            else:
                js_version = _run_version([js_path, "--version"], timeout=5)
        js_found = js_value is not None and js_version is not None
        js_detail = js_path if js_path else "Not found"
        js_status = DepStatus("js-runtime", js_found, js_detail, js_path, js_version)
    except Exception as exc:
        js_status = DepStatus(name="js-runtime", found=False, detail=str(exc))

    # webview
    try:
        webview_found = webview_available()
        webview_version = None
        webview_detail = "Not found"
        if webview_found:
            try:
                import importlib.metadata as _im
                webview_version = _im.version("pywebview")
            except Exception:
                webview_version = None
            webview_detail = "installed (managed)" if (libs_dir() / "webview").exists() else (webview_version or "installed")
        else:
            # maybe libs exist but not on path yet; treat as not-found in this probe
            if (libs_dir() / "webview").exists():
                webview_found = False
                webview_detail = "present in libs (not loaded)"
        webview_status = DepStatus(
            name="webview",
            found=webview_found,
            detail=webview_detail,
            path=str(libs_dir()) if libs_dir().exists() else None,
            version=webview_version,
        )
    except Exception as exc:
        webview_status = DepStatus(name="webview", found=False, detail=str(exc))

    return DependencyReport(
        python=python_status,
        tkinter=tkinter_status,
        ffmpeg=ffmpeg_status,
        ytdlp=ytdlp_status,
        webview=webview_status,
        js_runtime=js_status,
    )


def install_ytdlp(
    on_progress: ProgressCb | None = None,
    cancel: Callable[[], bool] | None = None,
) -> Path:
    """Download and install yt-dlp into the managed bin directory."""
    system = platform.system()
    url = ytdlp_url(system)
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
    url = ffmpeg_url(system)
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


def install_js_runtime(
    on_progress: ProgressCb | None = None,
    cancel: Callable[[], bool] | None = None,
) -> Path:
    """Download and install deno into the managed bin directory."""
    system = platform.system()
    bindir = bin_dir()
    target = bindir / ("deno.exe" if system == "Windows" else "deno")

    if target.exists() and _run_version([str(target), "--version"]) is not None:
        return target

    url = js_runtime_url()
    if not url:
        raise RuntimeError(
            "Unsupported platform. Please install a JavaScript runtime (deno or node) manually and put it on PATH."
        )

    archive_name = os.path.basename(url.split("?")[0]) or "deno.zip"
    archive_path = bindir / archive_name
    tmp_archive = Path(str(archive_path) + ".part")

    try:
        if on_progress:
            on_progress(None, "Downloading JavaScript runtime (deno)...")
        _download(url, tmp_archive, on_progress, cancel)
        os.replace(tmp_archive, archive_path)

        if on_progress:
            on_progress(None, "Extracting deno...")
        # Extract only the deno executable, traversal-safe: members are
        # matched by basename and only ever written to target under bindir.
        dest_resolved = bindir.resolve()
        with zipfile.ZipFile(archive_path) as zf:
            for member in zf.namelist():
                if member.endswith("/"):
                    continue
                basename = os.path.basename(member)
                if basename not in {"deno", "deno.exe"}:
                    continue
                safe_target = bindir / basename
                try:
                    if not safe_target.resolve().is_relative_to(dest_resolved):
                        continue
                except Exception:
                    if safe_target.parent.resolve() != dest_resolved:
                        continue
                with zf.open(member) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)

        if system != "Windows" and target.exists():
            try:
                target.chmod(0o755)
            except Exception:
                pass
    finally:
        # Clean up archive (and any leftover partial download).
        try:
            archive_path.unlink(missing_ok=True)
        except Exception:
            pass
        try:
            tmp_archive.unlink(missing_ok=True)
        except Exception:
            pass

    if _run_version([str(target), "--version"]) is None:
        try:
            target.unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError("Deno installation verification failed.")

    if on_progress:
        on_progress(100, "JavaScript runtime installed.")

    return target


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
