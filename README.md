# StreamGet

StreamGet is a small desktop app for downloading videos and playlists from YouTube and other supported sites.

## Features

- Download queue with thumbnails, per-item progress, and cancel
- Sidebar pages for the Downloading List, Completed Downloads, Playlist Downloads, Download History, and Settings & Paths, with light and dark themes
- Quality choices up to 8K, with MP4 or WebM format
- Playlist ranges (start and end item)
- History with thumbnails and open-file/open-folder actions
- Pause and resume, Pause All and Cancel All for the active download
- First-run setup that installs yt-dlp, ffmpeg, and the pywebview interface libraries (yt-dlp/ffmpeg about 60 MB, no administrator rights needed)
- From the Updates panel the app can download and install the new release; the Windows portable build replaces itself and restarts, the Linux build installs the .deb through the system package manager

The release packages are thin: they do not bundle yt-dlp, ffmpeg, or the pywebview libraries. First launch installs portable copies into your user folder, or StreamGet uses tools already on your PATH.

## Downloads

Get the latest build from [GitHub Releases](https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/latest):

- **Windows:** `StreamGet.exe` is a direct portable executable. Double-click it to run — there is no installer. On first launch it creates a StreamGet shortcut on the Desktop (which can be deleted; no administrator rights are needed). The file is unsigned, so Windows SmartScreen may show a warning on first launch.
- **Linux:** `StreamGet_Linux.deb`. Install it with:

  ```sh
  sudo apt install ./StreamGet_Linux.deb
  ```

  StreamGet then appears in your app menu, and the `.deb` also creates a Desktop shortcut for the installing user.
If GitHub rate-limits the release check, the app falls back to the releases feed.

## First run

On first launch, StreamGet checks for the pieces it needs:

- The pywebview interface libraries for the HTML UI, installed into StreamGet's `libs` folder in your app-data folder if missing. On Windows it also checks for the Microsoft Edge WebView2 runtime (preinstalled on most Windows 10/11 systems, installed only if missing). On Linux the `.deb` depends on the system WebKitGTK/PyGObject libraries instead.
- yt-dlp and ffmpeg, found in StreamGet's managed bin folder or on your PATH

If yt-dlp or ffmpeg is missing, download them from the **Settings & Paths** page — with progress and a live log, about 60 MB in total, no administrator rights needed — into:

- Windows: `%LOCALAPPDATA%\StreamGet\bin`
- Linux: `~/.local/share/StreamGet/bin`

You can re-run the checks and downloads at any time on the **Settings & Paths** page. Queue and history rows show a thumbnail when one is available; thumbnails for new downloads are fetched when an item is added to the queue.

To uninstall, delete `StreamGet.exe` on Windows, or run `sudo apt remove streamget` on Linux. You can also delete the StreamGet app-data folder (`%LOCALAPPDATA%\StreamGet` on Windows, `~/.local/share/StreamGet` on Linux) to remove its settings, history, and downloaded tools.

## Run from source

Linux/macOS:

```sh
python3 downloader.py
```

Windows:

```sh
py downloader.py
```

(or `python downloader.py`)

The download engine is standard-library only; the HTML interface needs pywebview. On first run a small bootstrap window installs the pywebview libraries into your user folder (internet needed), or install them yourself with `pip install pywebview`. Two optional fallbacks when running from source:

- `pip install yt-dlp` lets StreamGet use yt-dlp as a Python module (`python -m yt_dlp`)
- Put ffmpeg on your PATH, or let the setup wizard download it on first run

## Run tests

```sh
python -m pip install pytest
python -m pytest tests -q
```

## Build

Windows (portable EXE, PyInstaller only — yt-dlp and ffmpeg are intentionally not installed or bundled):

```sh
pyinstaller --onefile --windowed --name StreamGet --icon logo.ico --add-data "logo.ico;." --add-data "logo.png;." --add-data "webui;." --exclude-module yt_dlp downloader.py
```

Linux (`.deb`): the package ships `downloader.py`, `web_api.py`, `app_paths.py`, `deps.py`, `engine.py`, and `runtime_imports.py` plus the `webui/` HTML/CSS/JS files, a launcher script, a desktop entry, an icon, and the `DEBIAN/control`, `postinst`, and `postrm` maintainer scripts (depending on `python3`, `python3-gi`, and a WebKitGTK variant), assembled and built with `dpkg-deb --build`. See `.github/workflows/build.yml` for the exact steps. Releases are built by GitHub Actions on every push to `main`.

## Troubleshooting

- **Nothing was downloaded?** Open **Settings & Paths** and read the install log, or open **View logs**. StreamGet only reports success when a downloaded file verifies on disk, so a missing or broken tool shows up there instead of looking like a successful download.
- **Tool downloads fail:** check your network connection, proxy settings, and firewall. First-run setup needs outbound HTTPS access to fetch yt-dlp, ffmpeg, and the pywebview libraries.
- **Pause does nothing:** check the log for a pause error; pause uses the engine's terminate-and-resume support.
- **A history entry's file is missing:** the file was probably moved or deleted after downloading. Check its original folder, or download it again.

---

Developed by Md. Imran Ali · [GitHub](https://github.com/Imran-Ali-101/) · [LinkedIn](https://www.linkedin.com/in/imran-ali101/) · [Email](mailto:imran.28279@gmail.com)
