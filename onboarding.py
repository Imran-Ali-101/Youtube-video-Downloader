"""First-run onboarding view for StreamGet v2.1.

The view checks for Python, Tkinter, yt-dlp, and ffmpeg in a background
thread, can download the portable tools into the user folder, and then
hands control back to the entry point. Worker threads only talk to the UI
through a queue; all Tk calls happen on the UI thread.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable

import deps
from app_paths import update_config
from theme import (
    FONT_BODY,
    FONT_BODY_BOLD,
    FONT_HEADING,
    FONT_MONO,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    FONT_TITLE,
    Theme,
    card,
    danger_button,
    primary_button,
    secondary_button,
)

_SUBTITLE = (
    "StreamGet downloads videos and playlists. It needs two free tools, "
    "yt-dlp and ffmpeg. If they are missing, StreamGet can download them "
    "for you now — about 60 MB, stored in your own user folder. "
    "No administrator rights are needed."
)

_ROW_FIELDS = (
    ("python", "Python"),
    ("tkinter", "Tkinter"),
    ("ytdlp", "yt-dlp"),
    ("ffmpeg", "ffmpeg"),
)

_LOG_MAX_LINES = 600


def _version_missing(status) -> bool:
    version = getattr(status, "version", None)
    if version is None:
        return True
    return str(version).strip() == ""


def _dep_needs_install(status) -> bool:
    if status is None:
        return True
    return (not getattr(status, "found", False)) or _version_missing(status)


def _report_ready(report) -> bool:
    if report is None:
        return False
    ready = getattr(report, "ready", None)
    if ready is not None:
        return bool(ready)
    return all(
        bool(getattr(getattr(report, field, None), "found", False))
        for field, _label in _ROW_FIELDS
    )


def _shorten_detail(text: str, limit: int = 64) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


class OnboardingView(tk.Frame):
    """Check required tools, optionally install them, then continue."""

    def __init__(
        self,
        master,
        *,
        theme: Theme,
        config: dict,
        on_finish: Callable[[], None],
        on_toggle_theme: Callable[[], None],
        embedded: bool = False,
    ) -> None:
        super().__init__(master, bg=theme.bg)
        try:
            self.configure(takefocus=True)
        except Exception:
            pass

        self.theme = theme
        self.config = dict(config) if isinstance(config, dict) else {}
        self.on_finish = on_finish
        self.on_toggle_theme = on_toggle_theme
        self.embedded = bool(embedded)
        self.theme_button = None
        self._theme_button = None

        self._queue: queue.Queue = queue.Queue()
        self._poll_job: str | None = None
        self._destroyed = False

        self._report = None
        self._checking = False
        self._installing = False
        self._install_failed = False
        self._try_again = False
        self._installed_ok = False
        self._suppress_ready_log_once = False

        self.cancel_event = threading.Event()
        self._cancel_event = self.cancel_event

        self._rows: dict[str, tuple[tk.Label, tk.Label, tk.Label]] = {}
        self.rows = self._rows
        self._progress_indeterminate = False
        self._cancel_visible = False
        self._continue_anyway_visible = False

        self.bind("<Destroy>", self._on_destroy)
        self.bind("<Return>", self._on_return)
        self.bind("<Map>", self._on_map)

        self._build_ui()
        self._append_log("Checking your system…")
        self._poll_job = self.after(50, self._poll_queue)
        self._start_check()
        try:
            self.focus_set()
        except Exception:
            pass

    @property
    def installing(self) -> bool:
        return bool(self._installing)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        theme = self.theme

        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        # Header row: wordmark on the left, theme toggle on the right.
        # Skipped when embedded (the sidebar/main window provides both).
        if not self.embedded:
            header = tk.Frame(self, bg=theme.bg)
            header.grid(row=0, column=0, sticky="ew", padx=24, pady=(14, 8))
            header.columnconfigure(0, weight=1)
            tk.Label(
                header,
                text="StreamGet",
                font=FONT_HEADING,
                bg=theme.bg,
                fg=theme.text,
                anchor="w",
            ).grid(row=0, column=0, sticky="w")
            theme_label = "Light mode" if theme.name == "dark" else "Dark mode"
            self.theme_button = secondary_button(header, theme_label, self.on_toggle_theme, theme)
            self._theme_button = self.theme_button
            self.theme_button.grid(row=0, column=1, sticky="e")

        # Title block.
        title_block = tk.Frame(self, bg=theme.bg)
        title_block.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 4))
        tk.Label(
            title_block,
            text="Welcome to StreamGet",
            font=FONT_TITLE,
            bg=theme.bg,
            fg=theme.text,
            anchor="w",
            justify="left",
        ).pack(anchor="w", fill=tk.X)
        self._subtitle_label = tk.Label(
            title_block,
            text=_SUBTITLE,
            font=FONT_BODY,
            bg=theme.bg,
            fg=theme.text_dim,
            anchor="w",
            justify="left",
            wraplength=620,
        )
        self.subtitle_label = self._subtitle_label
        self._subtitle_label.pack(anchor="w", fill=tk.X, pady=(6, 0))
        self._subtitle_label.bind(
            "<Configure>",
            lambda event: self._fit_wraplength(self._subtitle_label, event),
        )

        # Tool checklist card.
        checklist = card(self, theme, padx=16, pady=12)
        checklist.grid(row=2, column=0, sticky="ew", padx=24, pady=(10, 10))
        checklist.columnconfigure(0, weight=1)
        tk.Label(
            checklist,
            text="Required tools",
            font=FONT_HEADING,
            bg=theme.surface,
            fg=theme.text,
            anchor="w",
            justify="left",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self._build_rows(checklist)

        # Log card.
        log_card = card(self, theme, padx=14, pady=12)
        log_card.grid(row=3, column=0, sticky="nsew", padx=24, pady=(0, 10))
        log_card.columnconfigure(0, weight=1)
        log_card.rowconfigure(1, weight=1)
        tk.Label(
            log_card,
            text="Log",
            font=FONT_HEADING,
            bg=theme.surface,
            fg=theme.text,
            anchor="w",
            justify="left",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.log_text = tk.Text(
            log_card,
            font=FONT_MONO,
            bg=theme.surface_alt,
            fg=theme.text,
            insertbackground=theme.accent,
            selectbackground=theme.accent,
            selectforeground=theme.on_accent,
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="word",
            padx=8,
            pady=6,
            height=5,
            state="disabled",
        )
        self._log_text = self.log_text
        self.log_text.grid(row=1, column=0, sticky="nsew")
        log_scrollbar = ttk.Scrollbar(log_card, orient="vertical", command=self.log_text.yview)
        log_scrollbar.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scrollbar.set)

        # Progress bar (accent trough colours come from the theme).
        self.progress_bar = ttk.Progressbar(
            self,
            orient="horizontal",
            mode="determinate",
            maximum=100,
            value=0,
            style="Horizontal.TProgressbar",
        )
        self._progress_bar = self.progress_bar
        self.progress_bar.grid(row=4, column=0, sticky="ew", padx=24, pady=(0, 10))

        # Buttons row. Leaving a weighted spacer column keeps Continue on
        # the right while Cancel and Continue anyway come and go.
        buttons = tk.Frame(self, bg=theme.bg)
        buttons.grid(row=5, column=0, sticky="ew", padx=24, pady=(0, 6))
        buttons.columnconfigure(3, weight=1)

        self.download_button = primary_button(
            buttons, "Download missing tools", self._start_install, theme
        )
        self._download_button = self.download_button
        self.download_button.grid(row=0, column=0, sticky="w")

        self.check_button = secondary_button(buttons, "Check again", self._start_check, theme)
        self._check_button = self.check_button
        self.check_button.grid(row=0, column=1, sticky="w", padx=(10, 0))

        self.cancel_button = danger_button(buttons, "Cancel", self._cancel_install, theme)
        self._cancel_button = self.cancel_button

        self.continue_anyway_button = ttk.Button(
            buttons,
            text="Continue anyway",
            command=self._continue_anyway,
            style="Ghost.TButton",
        )
        self._continue_anyway_button = self.continue_anyway_button
        # Embedded (sidebar content column is narrower): give Continue anyway
        # its own row so the primary row fits without clipping Continue.
        if self.embedded:
            self._anyway_grid = {"row": 1, "column": 0, "sticky": "w", "pady": (8, 0)}
        else:
            self._anyway_grid = {"row": 0, "column": 4, "sticky": "e", "padx": (0, 10)}

        self.continue_button = primary_button(buttons, "Continue", self._do_continue, theme)
        self._continue_button = self.continue_button
        self.continue_button.grid(row=0, column=5, sticky="e")

        # Status line under the buttons.
        self.status_label = tk.Label(
            self,
            text="Checking your system…",
            font=FONT_SMALL,
            bg=theme.bg,
            fg=theme.text_dim,
            anchor="w",
            justify="left",
            wraplength=620,
        )
        self._status_label = self.status_label
        self.status_label.grid(row=6, column=0, sticky="ew", padx=24, pady=(0, 14))
        self._status_label.bind(
            "<Configure>",
            lambda event: self._fit_wraplength(self._status_label, event),
        )

    def _build_rows(self, parent: tk.Frame) -> None:
        theme = self.theme
        for index, (key, label) in enumerate(_ROW_FIELDS):
            row = tk.Frame(parent, bg=theme.surface)
            row.grid(row=index + 1, column=0, sticky="ew", pady=3)
            row.columnconfigure(1, weight=1)

            name_label = tk.Label(
                row,
                text=label,
                font=FONT_BODY_BOLD,
                bg=theme.surface,
                fg=theme.text,
                anchor="w",
                width=10,
            )
            name_label.grid(row=0, column=0, sticky="w")

            detail_label = tk.Label(
                row,
                text="Checking…",
                font=FONT_SMALL,
                bg=theme.surface,
                fg=theme.text_dim,
                anchor="w",
                justify="left",
            )
            detail_label.grid(row=0, column=1, sticky="ew", padx=(8, 12))
            if self.embedded:
                detail_label.bind(
                    "<Configure>",
                    lambda event, lbl=detail_label: self._fit_wraplength(lbl, event),
                )

            pill_label = tk.Label(
                row,
                text="Checking…",
                font=FONT_SMALL_BOLD,
                bg=theme.surface_alt,
                fg=theme.text_dim,
                anchor="center",
                width=11 if self.embedded else 14,
                padx=8,
                pady=3,
            )
            pill_label.grid(row=0, column=2, sticky="e")

            self._rows[key] = (name_label, detail_label, pill_label)

    # ------------------------------------------------------------------
    # Small UI helpers (UI thread only)
    # ------------------------------------------------------------------
    def _is_alive(self) -> bool:
        if self._destroyed:
            return False
        try:
            return bool(self.winfo_exists())
        except Exception:
            return False

    def _fit_wraplength(self, label, event) -> None:
        try:
            new_wraplength = max(240, event.width)
        except Exception:
            return
        try:
            current_wraplength = int(label.cget("wraplength"))
        except Exception:
            current_wraplength = 0
        if abs(new_wraplength - current_wraplength) < 2:
            return
        try:
            label.configure(wraplength=new_wraplength)
        except Exception:
            pass

    def _set_status(self, text: str, colour: str | None = None) -> None:
        if not self._is_alive():
            return
        try:
            self.status_label.configure(
                text=text,
                fg=colour if colour is not None else self.theme.text_dim,
            )
        except Exception:
            pass

    def _append_log(self, message: str) -> None:
        if not self._is_alive():
            return
        text = (message or "").rstrip("\n")
        try:
            self.log_text.configure(state="normal")
            try:
                self.log_text.insert(tk.END, text + "\n")
                try:
                    line_count = int(self.log_text.index("end-1c").split(".")[0])
                except Exception:
                    line_count = 0
                excess = line_count - _LOG_MAX_LINES
                if excess > 0:
                    self.log_text.delete("1.0", f"{excess + 1}.0")
                self.log_text.see(tk.END)
            finally:
                if self._is_alive():
                    try:
                        self.log_text.configure(state="disabled")
                    except Exception:
                        pass
        except Exception:
            pass

    def _reset_rows_checking(self) -> None:
        for _name, detail_label, pill_label in self._rows.values():
            try:
                detail_label.configure(text="Checking…")
                pill_label.configure(text="Checking…", fg=self.theme.text_dim)
            except Exception:
                pass

    def _update_rows(self, report) -> None:
        theme = self.theme
        for key, _label in _ROW_FIELDS:
            widgets = self._rows.get(key)
            if widgets is None:
                continue
            _name_label, detail_label, pill_label = widgets
            status = getattr(report, key, None)
            try:
                if status is None or not getattr(status, "found", False):
                    detail_label.configure(text="Not found")
                    pill_label.configure(text="Missing", fg=theme.danger)
                elif _version_missing(status):
                    detail_label.configure(text="Found but could not verify")
                    pill_label.configure(text="Unverified", fg=theme.warning)
                else:
                    version = str(getattr(status, "version", "")).strip().splitlines()[0]
                    detail_label.configure(
                        text=_shorten_detail(version, limit=34 if self.embedded else 64)
                    )
                    pill_label.configure(text="Ready", fg=theme.success)
            except Exception:
                pass

    def _needs_install(self) -> bool:
        if self._report is None:
            return False
        return _dep_needs_install(getattr(self._report, "ytdlp", None)) or _dep_needs_install(
            getattr(self._report, "ffmpeg", None)
        )

    def _can_continue(self) -> bool:
        if self._installing:
            return False
        return self._installed_ok or _report_ready(self._report)

    def _download_available(self) -> bool:
        return (
            not self._checking
            and not self._installing
            and self._report is not None
            and self._needs_install()
        )

    def _refresh_buttons(self) -> None:
        if self._destroyed:
            return
        try:
            if self.theme_button is not None:
                self.theme_button.configure(state="disabled" if self._installing else "normal")

            self.download_button.configure(
                text="Try again" if self._try_again else "Download missing tools",
                state="normal" if self._download_available() else "disabled",
            )
            self.check_button.configure(
                state="disabled" if (self._checking or self._installing) else "normal"
            )
            if self._installing:
                self.cancel_button.configure(state="normal")
            else:
                self.cancel_button.configure(state="disabled")
            self.continue_button.configure(
                state="normal" if self._can_continue() else "disabled"
            )

            if self._installing and not self._cancel_visible:
                self.cancel_button.grid(row=0, column=2, sticky="w", padx=(10, 0))
                self._cancel_visible = True
            elif not self._installing and self._cancel_visible:
                self.cancel_button.grid_forget()
                self._cancel_visible = False

            continue_anyway_visible = (
                not self._installing
                and not self._checking
                and (
                    self._install_failed
                    or (self._report is not None and not _report_ready(self._report))
                )
            )
            if continue_anyway_visible and not self._continue_anyway_visible:
                self.continue_anyway_button.grid(**self._anyway_grid)
                self._continue_anyway_visible = True
            elif not continue_anyway_visible and self._continue_anyway_visible:
                self.continue_anyway_button.grid_forget()
                self._continue_anyway_visible = False
        except Exception:
            # Widgets may already be gone while the view is being swapped.
            pass

    def _stop_progress(self, value: float = 0) -> None:
        try:
            if self._progress_indeterminate:
                self.progress_bar.stop()
                self._progress_indeterminate = False
            self.progress_bar.configure(mode="determinate", maximum=100, value=value)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Dependency checking (background thread, queue back to the UI)
    # ------------------------------------------------------------------
    def _start_check(self) -> None:
        if not self._is_alive() or self._checking or self._installing:
            return
        self._checking = True
        self._install_failed = False
        self._try_again = False
        self._reset_rows_checking()
        self._set_status("Checking your system…")
        self._refresh_buttons()

        def worker() -> None:
            try:
                report = deps.check_dependencies()
            except Exception as exc:
                self._queue.put(("check_error", str(exc) or "Could not check tools."))
            else:
                self._queue.put(("check_done", report))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_check_done(self, report) -> None:
        self._checking = False
        self._report = report
        ready = _report_ready(report)
        self._update_rows(report)
        self._stop_progress(100 if ready else 0)

        if ready:
            self._installed_ok = True
            self._install_failed = False
            self._try_again = False
            if self._suppress_ready_log_once:
                self._suppress_ready_log_once = False
            else:
                self._append_log("All tools ready.")
            self._set_status("All tools ready.", self.theme.success)
        else:
            self._installed_ok = False
            self._suppress_ready_log_once = False
            if not self._install_failed:
                self._set_status("Download the missing tools or continue anyway.")
        self._refresh_buttons()

    def _handle_check_error(self, message: str) -> None:
        self._checking = False
        self._install_failed = True
        self._installed_ok = False
        self._suppress_ready_log_once = False
        self._stop_progress(0)
        for _name, detail_label, pill_label in self._rows.values():
            try:
                detail_label.configure(text="Found but could not verify")
                pill_label.configure(text="Unverified", fg=self.theme.warning)
            except Exception:
                pass
        self._append_log(message)
        self._set_status(message, self.theme.danger)
        self._refresh_buttons()

    # ------------------------------------------------------------------
    # Installing missing tools (background thread, queue back to the UI)
    # ------------------------------------------------------------------
    def _start_install(self) -> None:
        if (
            not self._is_alive()
            or self._checking
            or self._installing
            or self._report is None
        ):
            return

        jobs: list[tuple[str, object]] = []
        for field, name in (("ytdlp", "yt-dlp"), ("ffmpeg", "ffmpeg")):
            status = getattr(self._report, field, None)
            if _dep_needs_install(status):
                jobs.append((name, status))
        if not jobs:
            return

        self._installing = True
        self._install_failed = False
        self._try_again = False
        self._installed_ok = False
        self.cancel_event.clear()
        cancel_event = self.cancel_event

        self._stop_progress(0)
        self._set_status("Downloading missing tools…")
        self._append_log("Downloading missing tools…")
        self._refresh_buttons()

        def worker() -> None:
            def cb(percent, msg) -> None:
                self._queue.put(("progress", percent, msg))

            try:
                for name, _status in jobs:
                    if cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
                    if name == "yt-dlp":
                        deps.install_ytdlp(cb, cancel_event.is_set)
                    elif name == "ffmpeg":
                        deps.install_ffmpeg(cb, cancel_event.is_set)
                    if cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
            except Exception as exc:
                message = str(exc) or "Install failed."
                if cancel_event.is_set():
                    self._queue.put(("install_cancelled", message))
                else:
                    self._queue.put(("install_error", message))
            else:
                self._queue.put(("install_done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _cancel_install(self) -> None:
        if not self._installing:
            return
        try:
            self.cancel_event.set()
        except Exception:
            pass
        self._set_status("Cancelling download…")
        self._append_log("Cancelling download…")
        self._refresh_buttons()

    def _handle_progress(self, percent, message: str) -> None:
        if message:
            self._append_log(message)
            self._set_status(message)
        if not self._installing:
            return
        try:
            if percent is None:
                if not self._progress_indeterminate:
                    self.progress_bar.configure(mode="indeterminate", maximum=100)
                    self.progress_bar.start(12)
                    self._progress_indeterminate = True
            else:
                value = max(0, min(100, float(percent)))
                if self._progress_indeterminate:
                    self.progress_bar.stop()
                    self._progress_indeterminate = False
                self.progress_bar.configure(mode="determinate", maximum=100, value=value)
        except Exception:
            pass

    def _handle_install_done(self) -> None:
        self._installing = False
        self._install_failed = False
        self._installed_ok = True
        self._suppress_ready_log_once = True
        self._stop_progress(100)
        self._append_log("All tools ready.")
        self._set_status("All tools ready.", self.theme.success)
        self._refresh_buttons()
        self._start_check()
        # _start_check switches the status back to checking; keep the
        # success message visible while that re-check runs. Continue stays
        # enabled through _installed_ok in _refresh_buttons.
        if self._is_alive():
            self._set_status("All tools ready.", self.theme.success)
            self._refresh_buttons()

    def _handle_install_error(self, message: str, cancelled: bool = False) -> None:
        self._installing = False
        self._install_failed = True
        self._try_again = True
        self._installed_ok = False
        self._stop_progress(0)
        self._append_log(message)
        self._set_status(message, self.theme.danger)
        self._refresh_buttons()
        # ``cancelled`` is kept so queue handling can say why the install
        # stopped; the message already carries the user-facing wording.

    # ------------------------------------------------------------------
    # Queue polling (UI thread only)
    # ------------------------------------------------------------------
    def _poll_queue(self) -> None:
        self._poll_job = None
        if not self._is_alive():
            return
        try:
            while self._is_alive():
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                kind = item[0]
                if kind == "check_done":
                    self._handle_check_done(item[1])
                elif kind == "check_error":
                    self._handle_check_error(str(item[1]))
                elif kind == "progress":
                    self._handle_progress(item[1], str(item[2]) if len(item) > 2 else "")
                elif kind == "install_done":
                    self._handle_install_done()
                elif kind == "install_cancelled":
                    self._handle_install_error(str(item[1]), cancelled=True)
                elif kind == "install_error":
                    self._handle_install_error(str(item[1]))
        except tk.TclError:
            return
        if self._is_alive():
            try:
                self._poll_job = self.after(50, self._poll_queue)
            except Exception:
                self._poll_job = None

    # ------------------------------------------------------------------
    # Continuing, keyboard, and teardown
    # ------------------------------------------------------------------
    def _do_continue(self) -> None:
        if self._destroyed or self._installing:
            return
        update_config(onboarded=True)
        self.on_finish()

    def _continue_anyway(self) -> None:
        if self._installing or self._checking:
            return
        self._do_continue()

    def _on_map(self, event=None) -> None:
        # The caller packs this view after construction, so take keyboard
        # focus when the frame first becomes visible.
        if event is not None:
            try:
                if event.widget is not self:
                    return
            except Exception:
                return
        try:
            self.focus_set()
        except Exception:
            pass

    def _on_return(self, _event=None) -> None:
        if not self._is_alive() or self._installing:
            return
        if self._can_continue():
            self._do_continue()
        elif self._download_available():
            self._start_install()
        elif self._continue_anyway_visible and not self._checking:
            self._do_continue()

    def _on_destroy(self, event=None) -> None:
        if event is not None:
            try:
                if event.widget is not self:
                    return
            except Exception:
                return
        self._destroyed = True
        try:
            self.cancel_event.set()
        except Exception:
            pass
        job = self._poll_job
        self._poll_job = None
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
