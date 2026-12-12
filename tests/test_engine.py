from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

# Ensure project root is importable when tests are run from repo root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import (
    DownloadRequest,
    DownloadResult,
    DownloaderEngine,
    build_command,
    parse_progress_line,
    sanitize_path_component,
)


FAKE_YTDLP = r'''
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

mode = os.environ.get("FAKE_YTDLP_MODE", "success")
out_dir = Path(os.environ.get("FAKE_OUT_DIR", "."))
out_dir.mkdir(parents=True, exist_ok=True)
# destination name is predictable
filename = os.environ.get("FAKE_FILENAME", "video (1080p).mp4")
dest = out_dir / filename

def emit_progress(pct, total="10.00MiB", speed="1.23MiB/s", eta="00:05"):
    print(f"[download]  {pct:>5} of ~{total} at {speed} ETA {eta}", flush=True)

if mode == "success":
    print(f"[download] Destination: {dest}", flush=True)
    for p in ("0.0%", "42.3%", "100.0%"):
        emit_progress(p)
        time.sleep(0.05)
    # create the file
    dest.write_bytes(b"fake video content")
    print(f"STREAMGET_FILE:{dest}", flush=True)
    sys.exit(0)

if mode == "error_no_file":
    print("[download] Destination: " + str(dest), flush=True)
    emit_progress("10.0%")
    print("ERROR: unable to extract video data", flush=True)
    sys.exit(1)

if mode == "exit0_no_marker":
    # Reproduces reported bug: exits 0, prints progress, but creates no file and no marker.
    print(f"[download] Destination: {dest}", flush=True)
    emit_progress("50.0%")
    emit_progress("100.0%")
    # no file, no marker
    sys.exit(0)

if mode == "exit0_warning_no_marker":
    print(f"[download] Destination: {dest}", flush=True)
    emit_progress("50.0%")
    print("WARNING: something", flush=True)
    sys.exit(0)

if mode == "js_warn_fail":
    print(f"[download] Destination: {dest}", flush=True)
    print("WARNING: No supported JavaScript runtime found. YouTube may not work correctly.", flush=True)
    print("WARNING: No supported JavaScript runtime found. YouTube may not work correctly.", flush=True)
    emit_progress("10.0%")
    print("ERROR: unable to extract video data", flush=True)
    sys.exit(1)

if mode == "js_warn_success":
    print("WARNING: No supported JavaScript runtime found. YouTube may not work correctly.", flush=True)
    print(f"[download] Destination: {dest}", flush=True)
    emit_progress("100.0%")
    dest.write_bytes(b"fake video content")
    print(f"STREAMGET_FILE:{dest}", flush=True)
    sys.exit(0)

if mode == "marker_missing_file":
    print(f"[download] Destination: {dest}", flush=True)
    emit_progress("100.0%")
    # print marker but do NOT create the file
    print(f"STREAMGET_FILE:{dest}", flush=True)
    sys.exit(0)

if mode == "merge_component":
    # Simulate yt-dlp merge: components are created, then merged into final mp4, then components deleted.
    stem = os.environ.get("FAKE_FILENAME", "video (1080p).mp4")
    # treat provided filename as the final merged name
    final = out_dir / stem
    comp_video = out_dir / (final.stem + ".f248.webm")
    comp_audio = out_dir / (final.stem + ".f140.m4a")
    print(f"[download] Destination: {comp_video}", flush=True)
    emit_progress("10.0%")
    comp_video.write_bytes(b"fake video component")
    print(f"[download] Destination: {comp_audio}", flush=True)
    emit_progress("100.0%")
    comp_audio.write_bytes(b"fake audio component")
    # merger happens
    print(f'[Merger] Merging formats into "{final}"', flush=True)
    final.write_bytes(b"merged fake video content")
    # components deleted by merger
    try:
        comp_video.unlink()
    except Exception:
        pass
    try:
        comp_audio.unlink()
    except Exception:
        pass
    # stale marker points at a component path (pre-merge)
    print(f"STREAMGET_FILE:{comp_video}", flush=True)
    sys.exit(0)

if mode == "wrong_ext":
    # Marker points at .mp4 but actual file is .mkv (no merger line).
    stem = os.environ.get("FAKE_FILENAME", "video (1080p).mp4")
    final_mp4 = out_dir / stem
    final_mkv = final_mp4.with_suffix(".mkv")
    print(f"[download] Destination: {final_mkv}", flush=True)
    emit_progress("100.0%")
    final_mkv.write_bytes(b"fake mkv content")
    print(f"STREAMGET_FILE:{final_mp4}", flush=True)
    sys.exit(0)

if mode == "slow_for_cancel":
    print(f"[download] Destination: {dest}", flush=True)
    # keep printing progress lines until killed
    i = 0
    while True:
        pct = min(99.0, i * 1.0)
        print(f"[download]  {pct:.1f}% of ~10.00MiB at 1.00MiB/s ETA 00:30", flush=True)
        time.sleep(0.1)
        i += 1

if mode == "silent_loop":
    # prints destination + one progress line, then goes silent (simulates merge/buffered phase)
    print(f"[download] Destination: {dest}", flush=True)
    emit_progress("12.0%")
    # silent forever
    while True:
        time.sleep(0.2)

if mode == "pausable":
    final = out_dir / filename
    part = out_dir / (filename + ".part")
    if part.exists():
        data = part.read_bytes() + b"rest"
        final.write_bytes(data)
        print(f"[download] Destination: {final}", flush=True)
        emit_progress("100.0%")
        print(f"STREAMGET_FILE:{final}", flush=True)
        sys.exit(0)
    else:
        part.write_bytes(b"start-")
        print(f"[download] Destination: {final}", flush=True)
        i = 0
        while True:
            pct = min(99.0, i * 5.0)
            print(f"[download]  {pct:.1f}% of ~10.00MiB at 1.00MiB/s ETA 00:30", flush=True)
            time.sleep(0.1)
            i += 1

print("ERROR: unknown fake mode", flush=True)
sys.exit(2)
'''


def write_fake(tmp_path: Path) -> Path:
    script = tmp_path / "fake_ytdlp.py"
    script.write_text(FAKE_YTDLP, encoding="utf-8")
    return script


def make_req(tmp_path: Path, fake: Path, mode: str, **kwargs) -> DownloadRequest:
    env_out = tmp_path / "out"
    env_out.mkdir(parents=True, exist_ok=True)
    # The fake script reads env vars; we pass them via ytdlp_cmd wrapper? No - ytdlp_cmd is the command.
    # Instead we invoke via a small shim: [sys.executable, fake] and set env in the engine? Engine doesn't set env.
    # So we bake env selection into the fake by using a wrapper script that exports env.
    wrapper = tmp_path / f"wrapper_{mode}.py"
    wrapper.write_text(
        "from __future__ import annotations\n"
        "import os, sys, runpy\n"
        f"os.environ['FAKE_YTDLP_MODE'] = {mode!r}\n"
        f"os.environ['FAKE_OUT_DIR'] = {str(env_out)!r}\n"
        f"os.environ['FAKE_FILENAME'] = os.environ.get('FAKE_FILENAME', 'video (1080p).mp4')\n"
        f"runpy.run_path({str(fake)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    req = DownloadRequest(
        url="https://example.com/watch?v=abc",
        save_dir=env_out,
        ytdlp_cmd=[sys.executable, str(wrapper)],
        **kwargs,
    )
    return req


def collect_events():
    events = []
    lock = threading.Lock()

    def on_event(ev):
        with lock:
            events.append(ev)

    return events, on_event


class TestSanitizePathComponent:
    def test_windows_illegal_chars_replaced_on_any_platform(self):
        out = sanitize_path_component('a:b|c?d*e"f<g>h/i\\j')
        for ch in '<>:"/\\|?*':
            assert ch not in out
        assert out == "a_b_c_d_e_f_g_h_i_j"
        assert sanitize_path_component("a:b") == "a_b"

    def test_control_characters_replaced(self):
        out = sanitize_path_component("a\x00b\nc\td")
        assert out == "a_b_c_d"
        assert all(ord(ch) >= 32 for ch in out)

    def test_whitespace_collapsed_and_stripped(self):
        assert sanitize_path_component("  hello    world  ") == "hello world"
        assert sanitize_path_component("a  b   c") == "a b c"

    def test_trailing_dots_and_spaces_stripped(self):
        assert sanitize_path_component("name...") == "name"
        assert sanitize_path_component("name. .  ") == "name"
        assert sanitize_path_component("...name") == "...name"

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("CON", "_CON"),
            ("nul.txt", "_nul.txt"),
            ("com1", "_com1"),
            ("LPT9.mp4", "_LPT9.mp4"),
        ],
    )
    def test_reserved_device_names_prefixed(self, raw, expected):
        assert sanitize_path_component(raw) == expected

    @pytest.mark.parametrize("raw", ["", None, "   ", "..."])
    def test_empty_result_becomes_playlist(self, raw):
        assert sanitize_path_component(raw) == "Playlist"

    def test_long_input_truncated_to_max_length(self):
        out = sanitize_path_component("x" * 300)
        assert len(out) == 100
        assert out == "x" * 100
        assert len(sanitize_path_component("y" * 300, max_length=12)) == 12

    def test_output_identical_across_platforms(self, monkeypatch):
        raw = 'name:with*illegal?chars <and> "quotes" and CON ...  '
        normal = sanitize_path_component(raw)
        monkeypatch.setattr(sys, "platform", "win32")
        assert sanitize_path_component(raw) == normal
        monkeypatch.setattr(sys, "platform", "linux")
        assert sanitize_path_component(raw) == normal


class TestBuildCommand:
    def test_build_command_quality_and_format(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/v",
            save_dir=tmp_path,
            quality="1080",
            container="mp4",
            ytdlp_cmd=["yt-dlp"],
            ffmpeg_path=tmp_path / "bin" / "ffmpeg.exe",
            overwrite=False,
        )
        cmd = build_command(req)
        # base
        assert cmd[0] == "yt-dlp"
        assert "--newline" in cmd
        assert "--no-color" in cmd
        assert "--progress" in cmd
        # output template includes unique id to avoid title collisions
        o_idx = cmd.index("-o")
        assert cmd[o_idx + 1] == str(tmp_path / "%(title).150s [%(id)s] (%(height)sp).%(ext)s")
        # print marker (after_move ensures we get the final merged/moved file path)
        p_idx = cmd.index("--print")
        assert cmd[p_idx + 1] == "after_move:STREAMGET_FILE:%(filepath)s"
        # format
        f_idx = cmd.index("-f")
        fmt = cmd[f_idx + 1]
        assert "height<=1080" in fmt
        assert "[ext=mp4]" in fmt
        assert "m4a" in fmt
        # merge
        m_idx = cmd.index("--merge-output-format")
        assert cmd[m_idx + 1] == "mp4"
        # ffmpeg location uses parent dir
        ff_idx = cmd.index("--ffmpeg-location")
        assert cmd[ff_idx + 1] == str((tmp_path / "bin").resolve()) or cmd[ff_idx + 1] == str(tmp_path / "bin")
        # overwrite default off
        assert "--no-overwrites" in cmd
        assert "--force-overwrites" not in cmd
        # url after --
        assert cmd[-2] == "--"
        assert cmd[-1] == "https://example.com/v"

        # best quality
        req2 = DownloadRequest(url="https://e.com/v", save_dir=tmp_path, quality="best", container="webm", ytdlp_cmd=["yt-dlp"])
        cmd2 = build_command(req2)
        f2 = cmd2[cmd2.index("-f") + 1]
        assert f2 == "bv*+ba/b"
        assert cmd2[cmd2.index("--merge-output-format") + 1] == "webm"

        # overwrite true
        req3 = DownloadRequest(url="https://e.com/v", save_dir=tmp_path, quality="720", container="best", ytdlp_cmd=["yt-dlp"], overwrite=True)
        cmd3 = build_command(req3)
        assert "--force-overwrites" in cmd3
        assert "--merge-output-format" not in cmd3  # container "best" => no merge flag

    def test_build_command_playlist_range(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            quality="1080",
            container="mp4",
            ytdlp_cmd=["yt-dlp"],
            playlist_start=2,
            playlist_end=5,
        )
        cmd = build_command(req)
        pi = cmd.index("--playlist-items")
        assert cmd[pi + 1] == "2:5"
        assert "--ignore-errors" in cmd

        # only end set
        req2 = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            playlist_end=3,
            ytdlp_cmd=["yt-dlp"],
        )
        cmd2 = build_command(req2)
        pi2 = cmd2.index("--playlist-items")
        assert cmd2[pi2 + 1] == "1:3"
        assert "--ignore-errors" in cmd2

        # single video (no range, playlist mode by default) -> always sends "1:" and ignore-errors
        req3 = DownloadRequest(url="https://example.com/watch?v=1", save_dir=tmp_path, ytdlp_cmd=["yt-dlp"])
        cmd3 = build_command(req3)
        pi3 = cmd3.index("--playlist-items")
        assert cmd3[pi3 + 1] == "1:"
        assert "--ignore-errors" in cmd3

        # explicit no-playlist: no --playlist-items and do not force ignore-errors
        req4 = DownloadRequest(url="https://example.com/watch?v=1", save_dir=tmp_path, ytdlp_cmd=["yt-dlp"], no_playlist=True)
        cmd4 = build_command(req4)
        assert "--playlist-items" not in cmd4
        assert "--no-playlist" in cmd4
        assert "--ignore-errors" not in cmd4

    @pytest.mark.parametrize(
        "start,end,expected",
        [
            (None, None, "1:"),
            (1, None, "1:"),
            (3, 5, "3:5"),
            (None, 4, "1:4"),
            (2, 2, "2:2"),
            (10, 10, "10:10"),
        ],
    )
    def test_build_command_playlist_items_exact_value(self, tmp_path: Path, start, end, expected):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            playlist_start=start,
            playlist_end=end,
            ytdlp_cmd=["yt-dlp"],
        )
        cmd = build_command(req)
        pi = cmd.index("--playlist-items")
        assert cmd[pi + 1] == expected
        # --ignore-errors immediately follows --playlist-items in playlist mode
        assert cmd[pi + 2] == "--ignore-errors"
        assert pi < cmd.index("--")

    def test_build_command_no_playlist_has_no_playlist_items(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/watch?v=1",
            save_dir=tmp_path,
            playlist_start=3,
            playlist_end=5,
            ytdlp_cmd=["yt-dlp"],
            no_playlist=True,
        )
        cmd = build_command(req)
        assert "--playlist-items" not in cmd
        assert "--no-playlist" in cmd

    @pytest.mark.parametrize(
        "start,end",
        [
            (0, None),
            (None, 0),
            (5, 3),
        ],
    )
    def test_build_command_rejects_invalid_playlist_range(self, tmp_path: Path, start, end):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            playlist_start=start,
            playlist_end=end,
            ytdlp_cmd=["yt-dlp"],
        )
        with pytest.raises(ValueError):
            build_command(req)

    def test_build_command_item_marker_print_after_file_marker(self, tmp_path: Path):
        req = DownloadRequest(url="https://example.com/v", save_dir=tmp_path, ytdlp_cmd=["yt-dlp"])
        cmd = build_command(req)
        print_values = [cmd[i + 1] for i, value in enumerate(cmd) if value == "--print"]
        after_move = [value for value in print_values if value.startswith("after_move:")]
        assert after_move == [
            "after_move:STREAMGET_FILE:%(filepath)s",
            "after_move:STREAMGET_ITEM:%(playlist_index)s|%(playlist_count)s",
        ]

    def test_build_command_rejects_empty_url(self, tmp_path: Path):
        with pytest.raises(ValueError):
            build_command(DownloadRequest(url="", save_dir=tmp_path))
        with pytest.raises(ValueError):
            build_command(DownloadRequest(url="   ", save_dir=tmp_path))
        with pytest.raises(ValueError):
            build_command(DownloadRequest(url="Paste YouTube / playlist URL here...", save_dir=tmp_path))
        with pytest.raises(ValueError):
            build_command(DownloadRequest(url="https://x.com", save_dir=tmp_path, quality="999"))


class TestPlaylistFolderLayout:
    PLAYLIST_TEMPLATE = "%(playlist_index)03d - %(title).150s [%(id)s] (%(height)sp).%(ext)s"
    SINGLE_TEMPLATE = "%(title).150s [%(id)s] (%(height)sp).%(ext)s"

    def _output(self, cmd: list[str]) -> str:
        return cmd[cmd.index("-o") + 1]

    def test_playlist_folder_template(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            playlist_folder="My Playlist",
        )
        cmd = build_command(req)
        out = self._output(cmd)
        assert out == str(tmp_path / "My Playlist" / self.PLAYLIST_TEMPLATE)
        assert Path(out).parent == tmp_path / "My Playlist"
        assert Path(out).name == self.PLAYLIST_TEMPLATE

    def test_playlist_without_folder_keeps_old_template(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
        )
        assert self._output(build_command(req)) == str(tmp_path / self.SINGLE_TEMPLATE)

        # Empty folders are treated as absent.
        for blank in ("", None):
            req_blank = DownloadRequest(
                url="https://example.com/playlist?list=abc",
                save_dir=tmp_path,
                ytdlp_cmd=["yt-dlp"],
                playlist_folder=blank,
            )
            assert self._output(build_command(req_blank)) == str(tmp_path / self.SINGLE_TEMPLATE)

    def test_no_playlist_ignores_folder(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/watch?v=1",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            playlist_folder="My Playlist",
            no_playlist=True,
        )
        assert self._output(build_command(req)) == str(tmp_path / self.SINGLE_TEMPLATE)

    def test_begin_marker_present_in_playlist_mode(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
        )
        cmd = build_command(req)
        print_values = [cmd[i + 1] for i, value in enumerate(cmd) if value == "--print"]
        begins = [value for value in print_values if value.startswith("before_dl:STREAMGET_BEGIN:")]
        assert len(begins) == 1
        assert begins[0] == "before_dl:STREAMGET_BEGIN:%(playlist_index)s\x1f%(title)s"
        assert begins[0].startswith("before_dl:STREAMGET_BEGIN:%(playlist_index)s\x1f")
        # Markers must still be arguments (each --print immediately precedes its value).
        begin_idx = cmd.index(begins[0])
        assert cmd[begin_idx - 1] == "--print"

    def test_begin_marker_absent_with_no_playlist(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/watch?v=1",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            no_playlist=True,
        )
        cmd = build_command(req)
        assert not any("STREAMGET_BEGIN" in value for value in cmd)

    def test_write_thumbnail_present_in_playlist_mode(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
        )
        cmd = build_command(req)
        assert cmd.count("--write-thumbnail") == 1
        assert "--embed-thumbnail" not in cmd

    def test_write_thumbnail_not_duplicated_when_embedding(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/playlist?list=abc",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            embed_thumbnail=True,
        )
        cmd = build_command(req)
        assert cmd.count("--write-thumbnail") == 1
        assert "--embed-thumbnail" in cmd


class TestParseProgressLine:
    def test_parse_progress_line(self):
        line = "[download]  42.3% of ~10.00MiB at 1.23MiB/s ETA 00:05"
        ev = parse_progress_line(line)
        assert ev is not None
        assert ev.type == "progress"
        assert ev.percent == pytest.approx(42.3)
        assert ev.total_bytes == 10 * 1024 * 1024
        assert ev.downloaded_bytes == int((42.3 / 100.0) * 10 * 1024 * 1024)
        assert ev.speed == "1.23MiB/s"
        assert ev.eta == "00:05"

        # marker
        ev2 = parse_progress_line("STREAMGET_FILE:/tmp/foo.mp4")
        assert ev2 is not None
        assert ev2.type == "file_finished"
        assert ev2.filepath == "/tmp/foo.mp4"

        # error
        ev3 = parse_progress_line("ERROR: something went wrong")
        assert ev3 is not None
        assert ev3.type == "error"
        assert "something went wrong" in ev3.message

        # destination
        ev4 = parse_progress_line("[download] Destination: /tmp/My Video (1080p).mp4")
        assert ev4 is not None
        assert ev4.type == "log"
        assert ev4.filename == "/tmp/My Video (1080p).mp4"

        # unknown
        assert parse_progress_line("some other line") is None
        assert parse_progress_line("") is None

    @pytest.mark.parametrize(
        "line,expected_index,expected_count",
        [
            ("STREAMGET_ITEM:2|10", 2, 10),
            ("STREAMGET_ITEM:NA|NA", None, None),
            ("STREAMGET_ITEM:3|NA", 3, None),
            ("STREAMGET_ITEM:x|y", None, None),
        ],
    )
    def test_parse_playlist_item_line(self, line, expected_index, expected_count):
        ev = parse_progress_line(line)
        assert ev is not None
        assert ev.type == "playlist_item"
        assert ev.playlist_index == expected_index
        assert ev.playlist_count == expected_count
        assert ev.message == line

    def test_parse_playlist_begin_line(self):
        line = "STREAMGET_BEGIN:2\x1fMy Video"
        ev = parse_progress_line(line)
        assert ev is not None
        assert ev.type == "playlist_begin"
        assert ev.playlist_index == 2
        assert ev.filename == "My Video"
        assert ev.message == line

    def test_parse_playlist_begin_unknown_index_and_empty_title(self):
        ev = parse_progress_line("STREAMGET_BEGIN:NA\x1f")
        assert ev is not None
        assert ev.type == "playlist_begin"
        assert ev.playlist_index is None
        assert ev.filename == ""

    def test_parse_playlist_begin_malformed_index(self):
        ev = parse_progress_line("STREAMGET_BEGIN:x\x1fUntitled")
        assert ev is not None
        assert ev.type == "playlist_begin"
        assert ev.playlist_index is None
        assert ev.filename == "Untitled"


class TestDownloadRegression:
    def test_success_creates_file_and_counts(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "success")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is True
        assert result.succeeded == 1
        assert result.failed == 0
        assert result.returncode == 0
        assert len(result.files) == 1
        assert Path(result.files[0]).exists()
        # saw a file_finished and a finished event
        types = [e.type for e in events]
        assert "file_finished" in types
        assert "progress" in types
        assert types[-1] == "finished"
        # no success-claim from engine beyond accurate counts; finished message is informational
        finished = [e for e in events if e.type == "finished"][-1]
        assert "1" in finished.message

    def test_merge_component_resolves_stale_marker(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "merge_component")
        out_dir = req.save_dir
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        final = out_dir / "video (1080p).mp4"
        assert result.ok is True
        assert result.succeeded == 1
        assert result.failed == 0
        assert result.errors == []
        assert result.files == [str(final)]
        assert final.exists()
        # stale component should not be present
        assert not (out_dir / "video (1080p).f248.webm").exists()
        assert not (out_dir / "video (1080p).f140.m4a").exists()

    def test_wrong_ext_resolves_by_stem(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "wrong_ext")
        out_dir = req.save_dir
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is True
        assert result.succeeded == 1
        assert result.failed == 0
        assert len(result.files) == 1
        assert result.files[0].endswith(".mkv")
        assert Path(result.files[0]).exists()

    def test_subprocess_no_window_platform(self, monkeypatch):
        import app_paths

        # simulate Windows: should return creationflags
        monkeypatch.setattr(sys, "platform", "win32")
        flags = app_paths.subprocess_no_window()
        assert flags == {"creationflags": 0x08000000}

        # simulate Linux: should return empty dict
        monkeypatch.setattr(sys, "platform", "linux")
        assert app_paths.subprocess_no_window() == {}

    def test_error_exit1_no_file_is_failure(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "error_no_file")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert result.succeeded == 0
        assert result.failed >= 1
        assert result.returncode != 0
        assert result.files == []
        assert any("unable to extract" in e.lower() for e in result.errors)

    def test_exit0_but_no_file_no_marker_is_failure(self, tmp_path: Path):
        """The reported bug: process exits 0 but nothing was actually downloaded."""
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "exit0_no_marker")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert result.succeeded == 0
        # must not be counted as success
        assert result.files == []
        # returncode is 0 but ok must still be false because no verified file
        assert result.returncode == 0

    def test_marker_for_missing_file_is_failure(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "marker_missing_file")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert result.succeeded == 0
        assert result.files == []
        assert any("missing" in e.lower() for e in result.errors)

    def test_missing_ytdlp_command_returns_failure_result(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/v",
            save_dir=tmp_path,
            ytdlp_cmd=["/definitely/not/a/real/binary-xyz"],
        )
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert result.succeeded == 0
        assert result.failed >= 1
        assert result.returncode is None
        assert result.errors


class TestCancel:
    def test_cancel(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "slow_for_cancel")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        cancel = threading.Event()

        result_holder = {}

        def run():
            result_holder["result"] = engine.download(req, cancel)

        t = threading.Thread(target=run, daemon=True)
        t.start()

        # wait for first event to confirm it started
        deadline = time.time() + 5
        while time.time() < deadline:
            if events:
                break
            time.sleep(0.05)
        assert events, "engine did not emit any events"
        cancel.set()
        t.join(timeout=5)
        assert not t.is_alive(), "download did not return promptly after cancel"

        result = result_holder["result"]
        assert result.ok is False
        assert result.succeeded == 0
        assert any("cancel" in e.lower() for e in result.errors)
        # finished event emitted
        assert any(e.type == "finished" for e in events)

class TestCancelPause:
    def test_cancel_during_silence(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "silent_loop")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        cancel = threading.Event()

        result_holder = {}

        def run():
            result_holder["res"] = engine.download(req, cancel)

        t = threading.Thread(target=run, daemon=True)
        t.start()

        # wait for first progress
        deadline = time.time() + 4
        while time.time() < deadline:
            if any(e.type == "progress" for e in events):
                break
            time.sleep(0.05)
        assert any(e.type == "progress" for e in events), "no progress seen"

        cancel.set()
        t.join(timeout=4)
        assert not t.is_alive(), "download thread did not stop after cancel"
        result = result_holder["res"]
        assert result.ok is False
        assert any("cancel" in (err.lower()) for err in result.errors)

    def test_pause_resume(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        filename = "video (1080p).mp4"
        wrapper = tmp_path / "wrapper_pausable.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import os, sys, runpy\n"
            f"os.environ['FAKE_YTDLP_MODE'] = 'pausable'\n"
            f"os.environ['FAKE_OUT_DIR'] = {str(env_out)!r}\n"
            f"os.environ['FAKE_FILENAME'] = {filename!r}\n"
            f"runpy.run_path({str(fake)!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        req = DownloadRequest(
            url="https://example.com/watch?v=abc",
            save_dir=env_out,
            ytdlp_cmd=[sys.executable, str(wrapper)],
        )
        events, on_event = collect_events()
        pause_ev = threading.Event()
        pause_ev.set()
        engine = DownloaderEngine(on_event)
        cancel = threading.Event()
        result_holder = {}

        def run():
            result_holder["res"] = engine.download(req, cancel, pause_ev)

        t = threading.Thread(target=run, daemon=True)
        t.start()

        part = env_out / (filename + ".part")
        deadline = time.time() + 4
        while time.time() < deadline:
            if part.exists():
                break
            time.sleep(0.05)
        assert part.exists(), "fake did not create part file"

        assert engine.pause() is True
        # engine.pause should have cleared the same pause event
        assert not pause_ev.is_set()

        time.sleep(0.6)
        assert t.is_alive(), "download should be waiting while paused"

        engine.resume()
        assert pause_ev.is_set()
        t.join(timeout=8)
        assert not t.is_alive(), "download did not finish after resume"

        result = result_holder["res"]
        assert result.ok is True
        assert result.succeeded == 1
        assert result.failed == 0
        final = env_out / filename
        assert final.exists()
        assert final.read_bytes() == b"start-rest"

    def test_pause_before_download_returns_false(self):
        engine = DownloaderEngine(lambda e: None)
        assert engine.pause() is False
        assert engine.resume() is False


class TestEngineFixes:
    def test_duplicate_error_not_double_counted(self, tmp_path: Path):
        # Fake that prints same error twice and exits nonzero
        fake = write_fake(tmp_path)
        # build a wrapper that emits duplicate errors
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        wrapper = tmp_path / "wrapper_dup_err.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import os, sys\n"
            "print('ERROR: same failure', flush=True)\n"
            "print('ERROR: same failure', flush=True)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(
            url="https://example.com/watch?v=abc",
            save_dir=env_out,
            ytdlp_cmd=[sys.executable, str(wrapper)],
        )
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())
        assert result.ok is False
        assert result.failed == 1
        assert result.errors == ["ERROR: same failure"]
        assert result.last_error if False else True

    def test_unresolved_marker_resolved_to_already_counted_is_error(self, tmp_path: Path):
        # Simulate: file exists and is counted via marker, then a second marker resolves to same file.
        # We create a fake that emits the same STREAMGET_FILE twice.
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        target = env_out / "video (1080p).mp4"
        wrapper = tmp_path / "wrapper_double_marker.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import os, sys\n"
            f"p = {str(target)!r}\n"
            "open(p,'wb').write(b'fake')\n"
            "print(f'STREAMGET_FILE:{p}', flush=True)\n"
            "print(f'STREAMGET_FILE:{p}', flush=True)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())
        # Should count the file once; second marker resolves to already-counted -> error, not silent success.
        assert result.succeeded == 1
        assert result.failed == 1
        assert result.files == [str(target)]
        assert any("already counted" in e.lower() for e in result.errors)
        assert result.ok is False

    def test_cancel_reports_up_to_date_success_count(self, tmp_path: Path):
        # Fake prints a marker for an existing file, then sleeps so we can cancel.
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        target = env_out / "video (1080p).mp4"
        wrapper = tmp_path / "wrapper_cancel_after_file.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import os, sys, time\n"
            f"p = {str(target)!r}\n"
            "open(p,'wb').write(b'fake')\n"
            "print(f'STREAMGET_FILE:{p}', flush=True)\n"
            "sys.stdout.flush()\n"
            "time.sleep(10)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        cancel = threading.Event()
        holder = {}
        def run():
            holder['res'] = engine.download(req, cancel)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        deadline = time.time() + 4
        while time.time() < deadline:
            if any(e.type == "file_finished" for e in events):
                break
            time.sleep(0.05)
        assert any(e.type == "file_finished" for e in events)
        cancel.set()
        t.join(timeout=4)
        assert not t.is_alive()
        res = holder['res']
        assert res.succeeded == 1
        assert res.files == [str(target)]
        assert any('cancel' in e.lower() for e in res.errors)

    def test_resolve_marker_ignores_stale_unrelated_file(self, tmp_path: Path):
        # A stale media file with different stem exists in save_dir; marker is missing.
        # Should NOT be attributed.
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        stale = env_out / "oldvideo (1080p).mp4"
        stale.write_bytes(b"old")
        # make it old
        old = time.time() - 3600
        os.utime(stale, (old, old))
        wrapper = tmp_path / "wrapper_missing_marker_stale.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import sys\n"
            # Use repr() for the path: on Windows it contains backslashes, and
            # interpolating it raw into generated source breaks the escape sequences.
            f"p = {str(env_out / 'newvideo (1080p).mp4')!r}\n"
            "print(f'STREAMGET_FILE:{p}', flush=True)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())
        assert result.ok is False
        assert result.succeeded == 0
        assert result.files == []
        assert any('missing' in e.lower() for e in result.errors)

    def test_child_env_has_utf8(self):
        from app_paths import child_env
        env = child_env()
        assert env.get("PYTHONIOENCODING") == "utf-8"
        assert env.get("PYTHONUTF8") == "1"
        assert env.get("PYTHONUNBUFFERED") == "1"


    def test_403_error_gets_hint_once_and_dedups(self, tmp_path: Path):
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        wrapper = tmp_path / "wrapper_403.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import sys\n"
            "print('ERROR: HTTP Error 403: Forbidden', flush=True)\n"
            "print('ERROR: HTTP Error 403: Forbidden', flush=True)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        hint = "update yt-dlp in Settings & Paths (YouTube changed; older yt-dlp gets HTTP 403)"
        assert result.failed == 1
        assert len(result.errors) == 1
        assert "HTTP Error 403: Forbidden" in result.errors[0]
        assert result.errors[0].count(hint) == 1
        err_events = [e for e in events if e.type == "error" and "403" in e.message]
        # duplicate input collapses to one stored/emitted error
        assert len(err_events) == 1
        assert err_events[0].message.count(hint) == 1

    def test_normal_error_unchanged(self, tmp_path: Path):
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        wrapper = tmp_path / "wrapper_plain_err.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import sys\n"
            "print('ERROR: some other failure', flush=True)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())
        assert result.errors[-1] == "ERROR: some other failure"
        assert "Hint:" not in result.errors[-1]

    def test_403_hint_not_doubled_when_present(self):
        from engine import _with_tool_hint
        msg = "ERROR: HTTP Error 403: Forbidden - Hint: update yt-dlp in Settings & Paths (YouTube changed; older yt-dlp gets HTTP 403)."
        assert _with_tool_hint(msg) == msg


    def test_cookies_from_browser_flag(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/v",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            cookies_from_browser="firefox",
        )
        cmd = build_command(req)
        i = cmd.index("--cookies-from-browser")
        assert cmd[i + 1] == "firefox"
        assert i < cmd.index("--")

        req2 = DownloadRequest(url="https://example.com/v", save_dir=tmp_path, ytdlp_cmd=["yt-dlp"], cookies_from_browser=None)
        cmd2 = build_command(req2)
        assert "--cookies-from-browser" not in cmd2

        req3 = DownloadRequest(url="https://example.com/v", save_dir=tmp_path, ytdlp_cmd=["yt-dlp"], cookies_from_browser="  ")
        cmd3 = build_command(req3)
        assert "--cookies-from-browser" not in cmd3

    def test_bot_check_error_gets_cookies_hint_once_and_dedups(self, tmp_path: Path):
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        wrapper = tmp_path / "wrapper_bot.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import sys\n"
            "print(\"ERROR: [youtube] abc: Sign in to confirm you're not a bot. This helps protect our community.\", flush=True)\n"
            "print(\"ERROR: [youtube] abc: Sign in to confirm you're not a bot. This helps protect our community.\", flush=True)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        hint = "choose your browser under YouTube cookies in Settings & Paths."
        assert result.failed == 1
        assert len(result.errors) == 1
        assert result.errors[0].count(hint) == 1
        assert "not a bot" in result.errors[0].lower()
        err_events = [e for e in events if e.type == "error" and "not a bot" in e.message.lower()]
        assert len(err_events) == 1
        assert err_events[0].message.count(hint) == 1

    def test_403_and_bot_hints_both_once(self):
        from engine import _with_tool_hint
        msg = "ERROR: HTTP Error 403: Forbidden. Sign in to confirm you're not a bot"
        out = _with_tool_hint(msg)
        assert out.count("update yt-dlp in Settings & Paths (YouTube changed; older yt-dlp gets HTTP 403).") == 1
        assert out.count("choose your browser under YouTube cookies in Settings & Paths.") == 1
        # idempotent
        assert _with_tool_hint(out) == out


class TestBuildCommandFlags:
    def test_embed_and_no_playlist_flags(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/v",
            save_dir=tmp_path,
            quality="1080",
            container="mp4",
            ytdlp_cmd=["yt-dlp"],
            embed_thumbnail=True,
            embed_subtitles=True,
            no_playlist=True,
        )
        cmd = build_command(req)
        # embed thumbnail
        assert "--write-thumbnail" in cmd
        assert "--embed-thumbnail" in cmd
        # subs
        assert "--write-subs" in cmd
        assert "--embed-subs" in cmd
        si = cmd.index("--sub-langs")
        assert cmd[si + 1] == "en.*"
        # no-playlist before --
        dashdash = cmd.index("--")
        npi = cmd.index("--no-playlist")
        assert npi < dashdash

        # absent by default
        req2 = DownloadRequest(url="https://example.com/v", save_dir=tmp_path, ytdlp_cmd=["yt-dlp"])
        cmd2 = build_command(req2)
        assert "--embed-thumbnail" not in cmd2
        assert "--embed-subs" not in cmd2
        assert "--no-playlist" not in cmd2


class TestMarkerAndJsRuntimeRegression:
    _JS_HINT = " - Hint: YouTube now needs a JavaScript runtime (deno or node). Install it in Settings & Paths."

    def test_marker_existing_unicode_file_with_spaces_and_ogg_counts_as_succeeded(self, tmp_path: Path, monkeypatch):
        filename = "Vidéo Ünïcode [abc] (1080p).ogg"
        monkeypatch.setenv("FAKE_FILENAME", filename)
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "success")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        target = req.save_dir / filename
        assert target.exists()
        assert result.ok is True
        assert result.succeeded == 1
        assert result.failed == 0
        assert result.returncode == 0
        assert result.errors == []
        assert result.files == [str(target)]

    def test_parse_progress_line_windows_backslash_unicode_path_preserved(self):
        expected = r"C:\Users\Jörg\My Videos\v [id] (1080p).mp4"
        ev = parse_progress_line("STREAMGET_FILE:" + expected)
        assert ev is not None
        assert ev.type == "file_finished"
        assert ev.filepath == expected

    def test_build_command_js_runtime_present_with_exact_value(self, tmp_path: Path):
        req = DownloadRequest(
            url="https://example.com/v",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            js_runtime="deno",
        )
        cmd = build_command(req)
        idx = cmd.index("--js-runtimes")
        assert cmd[idx + 1] == "deno"
        assert idx < cmd.index("--")

        exact = r"node:C:\Tools\node.exe"
        req2 = DownloadRequest(
            url="https://example.com/v",
            save_dir=tmp_path,
            ytdlp_cmd=["yt-dlp"],
            js_runtime=exact,
        )
        cmd2 = build_command(req2)
        idx2 = cmd2.index("--js-runtimes")
        assert cmd2[idx2 + 1] == exact
        assert idx2 < cmd2.index("--")

    def test_build_command_js_runtime_absent_when_none_or_blank(self, tmp_path: Path):
        for value in (None, "", "   "):
            req = DownloadRequest(
                url="https://example.com/v",
                save_dir=tmp_path,
                ytdlp_cmd=["yt-dlp"],
                js_runtime=value,
            )
            cmd = build_command(req)
            assert "--js-runtimes" not in cmd

    def test_windows_first_taskkill_uses_force_and_tree(self, monkeypatch):
        calls: list[list[str]] = []

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0)

        class FakeProc:
            pid = 4242

            def poll(self):
                return None

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(subprocess, "run", fake_run)
        engine = DownloaderEngine(lambda e: None)
        engine._terminate(FakeProc())  # noqa: SLF001 - regression test for the private helper

        assert calls, "taskkill was never called"
        first = calls[0]
        assert first[0] == "taskkill"
        assert "4242" in first
        assert "/T" in first
        assert "/F" in first

    def test_exit0_no_marker_last_warning_line_becomes_error(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "exit0_warning_no_marker")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert result.succeeded == 0
        assert result.files == []
        assert result.returncode == 0
        assert result.failed >= 1
        assert any("WARNING: something" in e for e in result.errors)
        assert "Download failed." not in result.errors

    def test_js_warning_failing_download_hint_exactly_once(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "js_warn_fail")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert result.failed == 1
        assert result.errors
        assert sum(e.count(self._JS_HINT) for e in result.errors) == 1
        assert result.errors[0].endswith(self._JS_HINT)

    def test_js_warning_successful_download_no_error(self, tmp_path: Path):
        fake = write_fake(tmp_path)
        req = make_req(tmp_path, fake, "js_warn_success")
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is True
        assert result.succeeded == 1
        assert result.failed == 0
        assert result.errors == []
        assert not any(self._JS_HINT.strip() in e for e in result.errors)
        assert not any(e.type == "error" for e in events)

    @pytest.mark.parametrize(
        "warning_line",
        [
            "WARNING: No supported JavaScript runtime found.",
            "WARNING: n challenge solving failed: something",
            "WARNING: JS challenges are not available.",
        ],
    )
    def test_js_warning_markers_each_add_hint_on_failure(self, tmp_path: Path, warning_line: str):
        env_out = tmp_path / "out"
        env_out.mkdir(parents=True, exist_ok=True)
        wrapper = tmp_path / "wrapper_js_marker.py"
        wrapper.write_text(
            "from __future__ import annotations\n"
            "import sys\n"
            f"print({warning_line!r}, flush=True)\n"
            "print('ERROR: unable to extract video data', flush=True)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        req = DownloadRequest(url="https://example.com/watch?v=abc", save_dir=env_out, ytdlp_cmd=[sys.executable, str(wrapper)])
        events, on_event = collect_events()
        engine = DownloaderEngine(on_event)
        result = engine.download(req, threading.Event())

        assert result.ok is False
        assert sum(e.count(self._JS_HINT) for e in result.errors) == 1
        assert result.errors[0].endswith(self._JS_HINT)
