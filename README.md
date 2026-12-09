# StreamGet

StreamGet is a small desktop app for downloading videos and playlists from YouTube and other supported sites.

## Features

- Download queue with thumbnails, per-item progress, and cancel
- Sidebar navigation between the Download, History, and Setup pages, with light and dark themes
- Quality choices up to 8K, with MP4 or WebM format
- Playlist ranges (start and end item)
- History with thumbnails and open-file/open-folder actions
- Pause and resume on Linux and macOS*
- First-run setup wizard that downloads yt-dlp and ffmpeg (about 60 MB, no administrator rights needed)

\* Pause relies on POSIX signals, so it is unavailable on Windows.

The release packages are thin: they do not bundle yt-dlp or ffmpeg. The setup wizard downloads portable copies into your user folder on first run, or StreamGet uses copies already on your PATH.

## Downloads

Get the latest build from [GitHub Releases](https://github.com/Imran-Ali-101/Youtube-video-Downloader/releases/tag/latest):

- **Windows:** `StreamGet.exe` is a direct portable executable. Double-click it to run — there is no installer and no shortcut is created. The file is unsigned, so Windows SmartScreen may show a warning on first launch.
- **Linux:** `StreamGet_Linux.deb`. Install it with:

  ```sh
  sudo apt install ./StreamGet_Linux.deb
  ```

  StreamGet then appears in your app menu.

## First run

On first launch, a setup wizard checks for the tools StreamGet needs:

- Python and Tkinter (embedded in the `.exe`; on Linux, system `python3` and `python3-tk`, which the `.deb` depends on)
- yt-dlp and ffmpeg, found in StreamGet's managed bin folder or on your PATH

If yt-dlp or ffmpeg is missing, the wizard downloads it with progress and a live log — about 60 MB in total, no administrator rights needed — into:

- Windows: `%LOCALAPPDATA%\StreamGet\bin`
- Linux: `~/.local/share/StreamGet/bin`

You can re-run the checks and downloads at any time from the **Setup** page in the sidebar. Queue and history rows show a thumbnail when one is available; thumbnails for new downloads are fetched when an item is added to the queue.

To uninstall, delete `StreamGet.exe` on Windows, or run `sudo apt remove streamget` on Linux. You can also delete the StreamGet app-data folder (`%LOCALAPPDATA%\StreamGet` on Windows, `~/.local/share/StreamGet` on Linux) to remove its settings, history, and downloaded tools.

## Run from source

```sh
python3 downloader.py
```

StreamGet v2.2 needs no pip packages at runtime (standard library only). Two optional fallbacks when running from source:

- `pip install yt-dlp` lets StreamGet use yt-dlp as a Python module (`python -m yt_dlp`)
- Put ffmpeg on your PATH, or let the setup wizard download it on first run

## Build

Windows (portable EXE, PyInstaller only — yt-dlp and ffmpeg are intentionally not installed or bundled):

```sh
pyinstaller --onefile --windowed --name StreamGet --icon logo.ico --add-data "logo.ico;." --add-data "logo.png;." --exclude-module yt_dlp downloader.py
```

Linux (`.deb`): the package ships the seven `.py` files plus a launcher script, a desktop entry, an icon, and a `DEBIAN/control` file, assembled and built with `dpkg-deb --build`. See `.github/workflows/build.yml` for the exact steps. Releases are built by GitHub Actions on every push to `main`.

## Troubleshooting

- **Nothing was downloaded?** Open **Setup tools** and read the log. StreamGet only reports success when a downloaded file verifies on disk, so a missing or broken tool shows up there instead of looking like a successful download.
- **Tool downloads fail:** check your network connection, proxy settings, and firewall. The setup wizard needs outbound HTTPS access to fetch yt-dlp and ffmpeg.
- **Pause does nothing on Windows:** pause is unavailable on Windows (see the note under Features).
- **A history entry's file is missing:** the file was probably moved or deleted after downloading. Check its original folder, or download it again.

---

Developed by Md. Imran Ali · [GitHub](https://github.com/Imran-Ali-101/) · [LinkedIn](https://www.linkedin.com/in/imran-ali101/) · [Email](mailto:imran.28279@gmail.com)
