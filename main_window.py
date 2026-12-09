"""Main application view for StreamGet v2.2.

Sidebar layout: Download / History / Setup pages in a content column, with
the log viewer as a popup. This module defines MainView, the primary
download UI. It is import-safe and performs no Tk work at import time.
"""

from __future__ import annotations

import hashlib
import os
import queue
import subprocess
import threading
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import tkinter as tk
from tkinter import filedialog, ttk

from app_paths import (
    APP_VERSION,
    add_history,
    app_data_dir,
    clear_history,
    load_history,
    open_path,
    update_config,
)

try:
    from app_paths import subprocess_no_window, thumbs_dir
except ImportError:  # backend contract; harmless fallback until it lands

    def subprocess_no_window() -> dict[str, Any]:
        return {}

    def thumbs_dir() -> Path:
        result = app_data_dir() / "thumbs"
        result.mkdir(parents=True, exist_ok=True)
        return result


from deps import check_dependencies, find_ffmpeg, ytdlp_command
from engine import DownloadRequest, DownloaderEngine, Event
from onboarding import OnboardingView
from theme import (
    FONT_BODY,
    FONT_BODY_BOLD,
    FONT_FAMILY,
    FONT_HEADING,
    FONT_MONO,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    danger_button,
    primary_button,
    secondary_button,
    section_title,
    styled_dropdown,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _shorten(text: str, limit: int = 72) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _safe_int(value: str) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except Exception:
        return None


def _format_size(num_bytes: Any) -> str:
    try:
        n = int(num_bytes)
    except Exception:
        return ""
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


@dataclass
class QueueItem:
    item_id: int
    url: str
    quality: str
    container: str
    save_dir: Path
    playlist_start: int | None
    playlist_end: int | None
    status: str = "queued"  # queued|downloading|paused|done|completed_with_errors|failed|cancelled
    status_text: str = "Queued"
    files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    result: Any = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    widgets: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    thumb_path: str | None = None
    added_at: datetime = field(default_factory=lambda: datetime.now())
    percent: float | None = None
    speed: str = ""
    eta: str = ""


class MainView(tk.Frame):
    def __init__(self, master, *, theme, config: dict, on_toggle_theme, initial_page: str = "download", on_page_change=None) -> None:
        super().__init__(master, bg=theme.bg)
        self.theme = theme
        self.config = dict(config)
        self.on_toggle_theme = on_toggle_theme
        self.on_page_change = on_page_change
        self._current_page = (
            initial_page if initial_page in {"download", "history", "setup"} else "download"
        )

        self.ui_queue: queue.Queue[Any] = queue.Queue()
        self._poll_job: str | None = None
        self._dep_job_started = False

        self._items: list[QueueItem] = []
        self._item_by_id: dict[int, QueueItem] = {}
        self._next_item_id = 1
        self._active_item_id: int | None = None
        self._active_engine: DownloaderEngine | None = None
        self._stop_all = False
        self._paused = False

        self._log_lines: list[str] = []
        self._log_line_count = 0
        self._log_max_lines = 800
        self._logs_popup: tk.Toplevel | None = None
        self._logs_text: tk.Text | None = None
        self._destroyed = False
        self._clear_history_armed = False
        self._clear_history_arm_job: str | None = None

        self._pages: dict[str, tk.Frame] = {}
        self._nav_buttons: dict[str, tk.Button] = {}
        self._setup_view: OnboardingView | None = None

        self._build_ui()
        self._refresh_history_tree()
        self._start_dep_check()
        self._poll_ui_queue()
        self.bind("<Destroy>", self._on_destroy)

    # ------------------------------------------------------------------
    # UI construction: sidebar + pages
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        t = self.theme

        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        self._build_sidebar()

        content = tk.Frame(self, bg=t.bg)
        content.grid(row=0, column=1, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)

        self._page_download = tk.Frame(content, bg=t.bg)
        self._page_history = tk.Frame(content, bg=t.bg)
        self._page_setup = tk.Frame(content, bg=t.bg)
        for page in (self._page_download, self._page_history, self._page_setup):
            page.grid(row=0, column=0, sticky="nsew")
        self._pages = {
            "download": self._page_download,
            "history": self._page_history,
            "setup": self._page_setup,
        }

        self._build_download_page(self._page_download)
        self._build_history_page(self._page_history)
        self._build_setup_page(self._page_setup)

        # Single wheel dispatch: scroll whichever scrollable page is showing.
        try:
            self.canvas.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
            self.canvas.bind_all("<Button-4>", self._on_mousewheel_linux, add="+")
            self.canvas.bind_all("<Button-5>", self._on_mousewheel_linux, add="+")
        except Exception:
            pass

        # Initial page, without notifying on_page_change (nothing changed yet).
        try:
            self._pages[self._current_page].tkraise()
        except Exception:
            pass
        self._restyle_nav_buttons()
        self._sync_sidebar_guards()

    def _build_sidebar(self) -> None:
        t = self.theme

        # Outer frame is the 1px right border; inner frame is the sidebar.
        outer = tk.Frame(self, bg=t.border, width=201)
        outer.grid(row=0, column=0, sticky="nsew")
        outer.grid_propagate(False)
        sidebar = tk.Frame(outer, bg=t.surface)
        sidebar.pack(fill=tk.BOTH, expand=True, padx=(0, 1))
        self.sidebar = sidebar

        logo_row = tk.Frame(sidebar, bg=t.surface)
        logo_row.pack(fill=tk.X, padx=14, pady=(16, 14))
        logo_font = (FONT_FAMILY, 16, "bold")
        tk.Label(logo_row, text="Stream", font=logo_font, bg=t.surface, fg=t.text).pack(side=tk.LEFT)
        tk.Label(logo_row, text="Get", font=logo_font, bg=t.surface, fg=t.accent).pack(side=tk.LEFT)
        tk.Label(
            logo_row,
            text=f" v{APP_VERSION} ",
            font=FONT_SMALL_BOLD,
            bg=t.surface_alt,
            fg=t.accent,
            padx=4,
            pady=1,
        ).pack(side=tk.LEFT, padx=(8, 0))

        for name, label in (("download", "Download"), ("history", "History"), ("setup", "Setup")):
            btn = tk.Button(
                sidebar,
                text=label,
                font=FONT_BODY_BOLD,
                bg=t.surface,
                fg=t.text_dim,
                activebackground=t.surface_alt,
                activeforeground=t.text,
                relief="flat",
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                anchor="w",
                padx=14,
                pady=8,
                command=lambda n=name: self._show_page(n),
            )
            btn.pack(fill=tk.X, padx=8, pady=(0, 4))
            self._nav_buttons[name] = btn
        self._download_nav_button = self._nav_buttons.get("download")
        self._history_nav_button = self._nav_buttons.get("history")
        self._setup_nav_button = self._nav_buttons.get("setup")

        tk.Frame(sidebar, bg=t.surface).pack(fill=tk.BOTH, expand=True)

        self._logs_button = secondary_button(sidebar, "Logs", self._open_logs, t)
        self._logs_button.pack(fill=tk.X, padx=8, pady=(0, 8))

        theme_label = "Light mode" if t.name == "dark" else "Dark mode"
        self._theme_toggle_button = secondary_button(sidebar, theme_label, self.on_toggle_theme, t)
        self._theme_toggle_button.pack(fill=tk.X, padx=8, pady=(0, 12))

        tk.Label(
            sidebar,
            text="Md. Imran Ali",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
        ).pack(fill=tk.X, padx=14)
        links = tk.Frame(sidebar, bg=t.surface)
        links.pack(fill=tk.X, padx=14, pady=(2, 6))
        self._link_button(links, "GitHub", "https://github.com/Imran-Ali-101/").pack(side=tk.LEFT, padx=(0, 10))
        self._link_button(links, "LinkedIn", "https://www.linkedin.com/in/imran-ali101/").pack(side=tk.LEFT, padx=(0, 10))
        self._link_button(links, "Email", "mailto:imran.28279@gmail.com").pack(side=tk.LEFT)

        tk.Label(
            sidebar,
            text=f"StreamGet v{APP_VERSION}",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
        ).pack(fill=tk.X, padx=14, pady=(0, 14))

    def _restyle_nav_buttons(self) -> None:
        t = self.theme
        for name, btn in self._nav_buttons.items():
            try:
                if name == self._current_page:
                    btn.configure(
                        bg=t.accent,
                        fg=t.on_accent,
                        activebackground=t.accent_hover,
                        activeforeground=t.on_accent,
                    )
                else:
                    btn.configure(
                        bg=t.surface,
                        fg=t.text_dim,
                        activebackground=t.surface_alt,
                        activeforeground=t.text,
                    )
            except Exception:
                pass

    def _show_page(self, name: str) -> None:
        if name not in self._pages:
            name = "download"
        self._current_page = name
        try:
            self._pages[name].tkraise()
        except Exception:
            pass
        self._restyle_nav_buttons()
        if self.on_page_change is not None:
            try:
                self.on_page_change(name)
            except Exception:
                pass
        if name == "history":
            self._refresh_history_tree()
        self._sync_sidebar_guards()

    def _setup_installing(self) -> bool:
        try:
            return bool(getattr(self._setup_view, "installing", False))
        except Exception:
            return False

    def _sync_sidebar_guards(self) -> None:
        """Sync sidebar disabled states: nav/theme off while a download runs
        (a view rebuild would cancel it); theme also off while onboarding
        installs tools. Logs stays enabled. Cheap; called every poll tick."""
        if self._destroyed:
            return
        try:
            active = self._active_item_id is not None
        except Exception:
            active = False
        for btn in getattr(self, "_nav_buttons", {}).values():
            self._set_button_enabled(btn, not active)
        theme_btn = getattr(self, "_theme_toggle_button", None)
        if theme_btn is not None:
            self._set_button_enabled(theme_btn, (not active) and (not self._setup_installing()))

    def _set_view_switch_actions_enabled(self, enabled: bool) -> None:
        """Enable/disable actions that rebuild the view (would cancel active download)."""
        if not enabled:
            for btn in getattr(self, "_nav_buttons", {}).values():
                self._set_button_enabled(btn, False)
            theme_btn = getattr(self, "_theme_toggle_button", None)
            if theme_btn is not None:
                self._set_button_enabled(theme_btn, False)
        else:
            self._sync_sidebar_guards()

    def _build_setup_page(self, parent: tk.Misc) -> None:
        self._setup_view = OnboardingView(
            parent,
            theme=self.theme,
            config=self.config,
            on_finish=lambda: self._show_page("download"),
            on_toggle_theme=self.on_toggle_theme,
            embedded=True,
        )
        self._setup_view.pack(fill=tk.BOTH, expand=True)

    # ------------------------------------------------------------------
    # Scrollable pages (mouse wheel + canvas configure)
    # ------------------------------------------------------------------
    def _active_scroll_canvas(self):
        if self._current_page == "history":
            return getattr(self, "_history_canvas", None)
        if self._current_page == "download":
            return getattr(self, "canvas", None)
        return None

    def _on_page_configure(self, _event: tk.Event | None = None) -> None:
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except Exception:
            pass

    def _on_canvas_configure(self, event: tk.Event) -> None:
        try:
            self.canvas.itemconfigure(self._page_window, width=event.width)
        except Exception:
            pass

    def _on_history_page_configure(self, _event: tk.Event | None = None) -> None:
        try:
            self._history_canvas.configure(scrollregion=self._history_canvas.bbox("all"))
        except Exception:
            pass

    def _on_history_canvas_configure(self, event: tk.Event) -> None:
        try:
            self._history_canvas.itemconfigure(self._history_page_window, width=event.width)
        except Exception:
            pass

    def _on_mousewheel(self, event: tk.Event) -> None:
        if self._destroyed:
            return
        canvas = self._active_scroll_canvas()
        if canvas is None:
            return
        try:
            delta = event.delta
            if delta == 0:
                return
            step = -1 if delta > 0 else 1
            if abs(delta) >= 120:
                step = int(-delta / 120)
            canvas.yview_scroll(step, "units")
        except Exception:
            pass

    def _on_mousewheel_linux(self, event: tk.Event) -> None:
        if self._destroyed:
            return
        canvas = self._active_scroll_canvas()
        if canvas is None:
            return
        try:
            if event.num == 4:
                canvas.yview_scroll(-1, "units")
            elif event.num == 5:
                canvas.yview_scroll(1, "units")
        except Exception:
            pass

    def _link_button(self, parent: tk.Misc, text: str, url: str) -> tk.Label:
        t = self.theme
        lbl = tk.Label(
            parent,
            text=text,
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.accent,
            cursor="hand2",
        )
        lbl.bind("<Button-1>", lambda _e, u=url: self._open_url(u))
        lbl.bind("<Enter>", lambda _e, w=lbl: w.configure(fg=t.accent_hover))
        lbl.bind("<Leave>", lambda _e, w=lbl: w.configure(fg=t.accent))
        return lbl

    def _open_url(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as exc:
            self._log(f"Could not open link: {exc}")

    # ------------------------------------------------------------------
    # Download page
    # ------------------------------------------------------------------
    def _build_download_page(self, parent: tk.Misc) -> None:
        t = self.theme

        self.canvas = tk.Canvas(parent, bg=t.bg, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(parent, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._download_inner = tk.Frame(self.canvas, bg=t.bg)
        self.page = self._download_inner
        self._page_window = self.canvas.create_window((0, 0), window=self._download_inner, anchor="nw")
        self._download_inner.bind("<Configure>", self._on_page_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        content = tk.Frame(self._download_inner, bg=t.bg, padx=20, pady=16)
        content.pack(fill=tk.BOTH, expand=True)
        self._download_content = content

        self._build_dep_banner(content)
        self._build_url_section(content)
        self._build_controls_section(content)
        self._build_action_row(content)
        self._build_status_line(content)
        self._build_queue_section(content)

    def _build_dep_banner(self, parent: tk.Misc) -> None:
        t = self.theme
        self.dep_banner = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=12, pady=10)
        # hidden by default until dep check reports missing
        tk.Label(
            self.dep_banner,
            text="yt-dlp or ffmpeg was not found, so downloads will not work.",
            font=FONT_BODY,
            bg=t.surface,
            fg=t.warning,
            justify="left",
        ).pack(side=tk.LEFT, anchor="w")
        self._banner_setup_button = secondary_button(
            self.dep_banner, "Open setup", lambda: self._show_page("setup"), t
        )
        self._banner_setup_button.pack(side=tk.RIGHT)
        self._deps_ready = None

    def _show_dep_banner(self, show: bool) -> None:
        try:
            if show:
                if not self.dep_banner.winfo_ismapped():
                    anchor = getattr(self, "_url_section_title", None)
                    if anchor is not None:
                        self.dep_banner.pack(fill=tk.X, pady=(0, 12), before=anchor)
                    else:
                        self.dep_banner.pack(fill=tk.X, pady=(0, 12))
            else:
                if self.dep_banner.winfo_ismapped():
                    self.dep_banner.pack_forget()
        except Exception:
            try:
                if show:
                    self.dep_banner.pack(fill=tk.X, pady=(0, 12))
                else:
                    self.dep_banner.pack_forget()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # URL section
    # ------------------------------------------------------------------
    def _build_url_section(self, parent: tk.Misc) -> None:
        t = self.theme
        self._url_section_title = section_title(parent, "Video link", t)
        self._url_section_title.pack(anchor="w", pady=(0, 8))
        card = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=12, pady=12)
        card.pack(fill=tk.X, pady=(0, 14))

        row = tk.Frame(card, bg=t.surface)
        row.pack(fill=tk.X)
        self.url_var = tk.StringVar()
        self.url_entry = tk.Entry(
            row,
            textvariable=self.url_var,
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text_dim,
            insertbackground=t.text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=t.border,
            highlightcolor=t.accent,
        )
        self.url_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=8, padx=(0, 8))
        self._url_placeholder = "Paste a video or playlist link…"
        self._url_has_placeholder = True
        self._set_url_placeholder()

        secondary_button(row, "Paste", self._paste_url, t).pack(side=tk.LEFT, padx=(0, 8))
        secondary_button(row, "Clear", self._clear_url, t).pack(side=tk.LEFT)

        self.url_error_var = tk.StringVar(value="")
        self.url_error_label = tk.Label(
            card,
            textvariable=self.url_error_var,
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.danger,
            anchor="w",
            justify="left",
        )
        self.url_error_label.pack(fill=tk.X, pady=(8, 0))

    def _set_url_placeholder(self) -> None:
        try:
            self.url_entry.delete(0, tk.END)
            self.url_entry.insert(0, self._url_placeholder)
            self.url_entry.configure(fg=self.theme.text_dim)
            self._url_has_placeholder = True
        except Exception:
            pass

    def _clear_url_placeholder(self, _event: tk.Event | None = None) -> None:
        if self._url_has_placeholder:
            try:
                self.url_entry.delete(0, tk.END)
                self.url_entry.configure(fg=self.theme.text)
                self._url_has_placeholder = False
            except Exception:
                pass

    def _restore_url_placeholder(self, _event: tk.Event | None = None) -> None:
        try:
            if not self.url_entry.get().strip():
                self._set_url_placeholder()
        except Exception:
            pass

    def _bind_url_placeholder(self) -> None:
        self.url_entry.bind("<FocusIn>", self._clear_url_placeholder, add="+")
        self.url_entry.bind("<FocusOut>", self._restore_url_placeholder, add="+")

    def _get_url(self) -> str:
        if self._url_has_placeholder:
            return ""
        return (self.url_var.get() or "").strip()

    def _paste_url(self) -> None:
        try:
            text = self.clipboard_get()
        except Exception:
            text = ""
        text = (text or "").strip()
        if not text:
            self._set_url_error("Clipboard does not contain text to paste.")
            return
        self._clear_url_placeholder()
        self.url_entry.delete(0, tk.END)
        self.url_entry.insert(0, text)
        self.url_entry.configure(fg=self.theme.text)
        self._url_has_placeholder = False
        self._set_url_error("")

    def _clear_url(self) -> None:
        self._set_url_placeholder()
        self._set_url_error("")

    def _set_url_error(self, message: str) -> None:
        self.url_error_var.set(message or "")

    # ------------------------------------------------------------------
    # Controls: download settings grid
    # ------------------------------------------------------------------
    def _build_controls_section(self, parent: tk.Misc) -> None:
        t = self.theme
        section_title(parent, "Download settings", t).pack(anchor="w", pady=(0, 8))
        card = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=12, pady=12)
        card.pack(fill=tk.X, pady=(0, 14))
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=1)

        # Row 0: Quality (col 0) | Format (col 1)
        q_wrap = tk.Frame(card, bg=t.surface)
        q_wrap.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        tk.Label(q_wrap, text="Quality", font=FONT_SMALL_BOLD, bg=t.surface, fg=t.text).pack(anchor="w")
        self.quality_var = tk.StringVar(value=self._config_quality_label())
        self.quality_dropdown = styled_dropdown(
            q_wrap,
            t,
            ["Best", "2160", "1440", "1080", "720", "480", "360"],
            self.quality_var,
            width=10,
            on_select=self._on_quality_changed,
        )
        self.quality_dropdown.pack(anchor="w", pady=(4, 0))

        f_wrap = tk.Frame(card, bg=t.surface)
        f_wrap.grid(row=0, column=1, sticky="ew")
        tk.Label(f_wrap, text="Format", font=FONT_SMALL_BOLD, bg=t.surface, fg=t.text).pack(anchor="w")
        self.format_var = tk.StringVar(value=self._config_format_label())
        self.format_dropdown = styled_dropdown(
            f_wrap,
            t,
            ["MP4", "WebM", "Best"],
            self.format_var,
            width=10,
            on_select=self._on_format_changed,
        )
        self.format_dropdown.pack(anchor="w", pady=(4, 0))

        # Row 1: Save location label spanning both columns
        tk.Label(card, text="Save location", font=FONT_SMALL_BOLD, bg=t.surface, fg=t.text, anchor="w").grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(10, 4)
        )

        # Row 2: folder entry (col 0, expands) | Browse… + Open folder (col 1)
        self.folder_var = tk.StringVar(value=str(self.config.get("last_folder", str(Path.home() / "Videos"))))
        self.folder_entry = tk.Entry(
            card,
            textvariable=self.folder_var,
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text,
            insertbackground=t.text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=t.border,
            highlightcolor=t.accent,
            state="readonly",
            readonlybackground=t.bg,
        )
        self.folder_entry.grid(row=2, column=0, sticky="ew", padx=(0, 8), ipady=7)

        folder_btns = tk.Frame(card, bg=t.surface)
        folder_btns.grid(row=2, column=1, sticky="w")
        secondary_button(folder_btns, "Browse…", self._browse_folder, t).pack(side=tk.LEFT, padx=(0, 8))
        secondary_button(folder_btns, "Open folder", self._open_save_folder, t).pack(side=tk.LEFT)

        # Row 3: playlist range (col 0) | Open file when finished (col 1)
        range_wrap = tk.Frame(card, bg=t.surface)
        range_wrap.grid(row=3, column=0, sticky="w", pady=(10, 0))
        tk.Label(range_wrap, text="Playlist range", font=FONT_SMALL_BOLD, bg=t.surface, fg=t.text).pack(anchor="w")
        range_row = tk.Frame(range_wrap, bg=t.surface)
        range_row.pack(anchor="w", pady=(4, 0))
        tk.Label(range_row, text="From", font=FONT_SMALL, bg=t.surface, fg=t.text_dim).pack(side=tk.LEFT)
        self.range_start_var = tk.StringVar()
        self.range_start_entry = tk.Entry(
            range_row,
            textvariable=self.range_start_var,
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text,
            insertbackground=t.text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=t.border,
            highlightcolor=t.accent,
            width=6,
        )
        self.range_start_entry.pack(side=tk.LEFT, padx=(6, 14), ipady=5)
        tk.Label(range_row, text="To", font=FONT_SMALL, bg=t.surface, fg=t.text_dim).pack(side=tk.LEFT)
        self.range_end_var = tk.StringVar()
        self.range_end_entry = tk.Entry(
            range_row,
            textvariable=self.range_end_var,
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text,
            insertbackground=t.text,
            relief="flat",
            highlightthickness=1,
            highlightbackground=t.border,
            highlightcolor=t.accent,
            width=6,
        )
        self.range_end_entry.pack(side=tk.LEFT, padx=(6, 12), ipady=5)
        tk.Label(
            range_row,
            text="(blank = all)",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
        ).pack(side=tk.LEFT)

        self.open_after_var = tk.BooleanVar(value=bool(self.config.get("open_after", False)))
        self.open_after_cb = tk.Checkbutton(
            card,
            text="Open file when finished",
            variable=self.open_after_var,
            command=self._on_open_after_changed,
            bg=t.surface,
            fg=t.text,
            activebackground=t.surface,
            activeforeground=t.text,
            selectcolor=t.bg,
            font=FONT_BODY,
            anchor="w",
            highlightthickness=0,
            bd=0,
            padx=4,
        )
        self.open_after_cb.grid(row=3, column=1, sticky="ws", padx=(10, 0), pady=(10, 0))

        # Bind after widgets exist.
        self._bind_url_placeholder()

    def _config_quality_label(self) -> str:
        q = str(self.config.get("quality", "1080")).lower()
        if q == "best":
            return "Best"
        if q in {"4320", "2160", "1440", "1080", "720", "480", "360"}:
            return q
        return "1080"

    def _config_format_label(self) -> str:
        c = str(self.config.get("container", "mp4")).lower()
        if c == "webm":
            return "WebM"
        if c == "best":
            return "Best"
        return "MP4"

    def _on_quality_changed(self, _event: tk.Event | None = None) -> None:
        label = self.quality_var.get()
        quality = "best" if label == "Best" else str(label)
        self.config = update_config(quality=quality)

    def _on_format_changed(self, _event: tk.Event | None = None) -> None:
        label = self.format_var.get().lower()
        container = "best" if label == "best" else label
        if container not in {"mp4", "webm", "best"}:
            container = "mp4"
        self.config = update_config(container=container)

    def _on_open_after_changed(self) -> None:
        self.config = update_config(open_after=bool(self.open_after_var.get()))

    def _browse_folder(self) -> None:
        initial = self.folder_var.get() or str(Path.home())
        try:
            selected = filedialog.askdirectory(initialdir=initial, title="Choose save folder")
        except Exception:
            selected = ""
        if not selected:
            return
        try:
            Path(selected).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.folder_var.set(selected)
        self.config = update_config(last_folder=selected)
        self._log(f"Save folder set to: {selected}")

    def _open_save_folder(self) -> None:
        path = self.folder_var.get().strip()
        if not path:
            return
        try:
            open_path(path)
        except Exception as exc:
            self._log(f"Could not open folder: {exc}")
            self._set_status("Could not open folder", str(exc), error=True)

    # ------------------------------------------------------------------
    # Action row / status
    # ------------------------------------------------------------------
    def _build_action_row(self, parent: tk.Misc) -> None:
        t = self.theme
        row = tk.Frame(parent, bg=t.bg)
        row.pack(fill=tk.X, pady=(0, 10))

        self.add_button = primary_button(row, "Add to queue", self._on_add_to_queue, t)
        self.add_button.pack(side=tk.LEFT, padx=(0, 8))

        self.download_all_button = primary_button(row, "Download all", self._on_download_all, t)
        self.download_all_button.pack(side=tk.LEFT, padx=(0, 8))

        self.stop_button = danger_button(row, "Stop", self._on_stop, t)
        self.stop_button.pack(side=tk.LEFT)
        self._set_button_enabled(self.stop_button, False)

    def _build_status_line(self, parent: tk.Misc) -> None:
        t = self.theme
        row = tk.Frame(parent, bg=t.bg)
        row.pack(fill=tk.X, pady=(0, 12))
        self.status_main_var = tk.StringVar(value="Ready")
        self.status_detail_var = tk.StringVar(value="Add a link to begin.")
        self.status_main_label = tk.Label(
            row,
            textvariable=self.status_main_var,
            font=FONT_BODY_BOLD,
            bg=t.bg,
            fg=t.text,
            anchor="w",
        )
        self.status_main_label.pack(side=tk.LEFT)
        tk.Label(row, text="  ·  ", font=FONT_BODY, bg=t.bg, fg=t.text_dim).pack(side=tk.LEFT)
        self.status_detail_label = tk.Label(
            row,
            textvariable=self.status_detail_var,
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text_dim,
            anchor="w",
        )
        self.status_detail_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _set_status(self, main: str, detail: str = "", *, error: bool = False, success: bool = False, warn: bool = False) -> None:
        t = self.theme
        self.status_main_var.set(main)
        self.status_detail_var.set(detail)
        if error:
            self.status_main_label.configure(fg=t.danger)
        elif success:
            self.status_main_label.configure(fg=t.success)
        elif warn:
            self.status_main_label.configure(fg=t.warning)
        else:
            self.status_main_label.configure(fg=t.text)

    def _set_button_enabled(self, button, enabled: bool) -> None:
        try:
            button.configure(state=tk.NORMAL if enabled else tk.DISABLED)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Queue section (rows directly in the page, no card-in-card)
    # ------------------------------------------------------------------
    def _build_queue_section(self, parent: tk.Misc) -> None:
        t = self.theme
        header = tk.Frame(parent, bg=t.bg)
        header.pack(fill=tk.X, pady=(0, 8))
        section_title(header, "Download queue", t).pack(side=tk.LEFT)
        self.queue_count_var = tk.StringVar(value="0 items")
        tk.Label(
            header,
            textvariable=self.queue_count_var,
            font=FONT_SMALL,
            bg=t.bg,
            fg=t.text_dim,
        ).pack(side=tk.LEFT, padx=(10, 0))

        self.queue_items_frame = tk.Frame(parent, bg=t.bg)
        self.queue_items_frame.pack(fill=tk.X, pady=(0, 14))

        self.queue_empty_label = tk.Label(
            self.queue_items_frame,
            text="No downloads queued yet.",
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text_dim,
            anchor="w",
            justify="left",
        )
        self.queue_empty_label.pack(fill=tk.X, anchor="w")

    def _refresh_queue_count(self) -> None:
        n = len(self._items)
        self.queue_count_var.set(f"{n} item" if n == 1 else f"{n} items")
        try:
            if n == 0:
                if not self.queue_empty_label.winfo_ismapped():
                    self.queue_empty_label.pack(fill=tk.X, anchor="w")
            else:
                if self.queue_empty_label.winfo_ismapped():
                    self.queue_empty_label.pack_forget()
        except Exception:
            pass

    def _parse_playlist_range(self) -> tuple[int | None, int | None] | None:
        start_raw = (self.range_start_var.get() or "").strip()
        end_raw = (self.range_end_var.get() or "").strip()
        if not start_raw and not end_raw:
            return (None, None)
        start = _safe_int(start_raw) if start_raw else None
        end = _safe_int(end_raw) if end_raw else None
        if start_raw and (start is None or start < 1):
            self._set_url_error("Playlist start must be a whole number (1 or higher).")
            return None
        if end_raw and (end is None or end < 1):
            self._set_url_error("Playlist end must be a whole number (1 or higher).")
            return None
        if start is not None and end is not None and end < start:
            self._set_url_error("Playlist end must be greater than or equal to start.")
            return None
        return (start, end)

    def _current_settings_snapshot(self) -> dict[str, Any]:
        quality_label = self.quality_var.get()
        quality = "best" if quality_label == "Best" else str(quality_label)
        fmt = self.format_var.get().lower()
        container = "best" if fmt == "best" else fmt
        if container not in {"mp4", "webm", "best"}:
            container = "mp4"
        save_dir = Path(self.folder_var.get().strip() or str(Path.home() / "Videos"))
        return {
            "quality": quality,
            "container": container,
            "save_dir": save_dir,
        }

    def _on_add_to_queue(self) -> None:
        url = self._get_url()
        if not url:
            self._set_url_error("Enter a video or playlist link first.")
            return
        pr = self._parse_playlist_range()
        if pr is None:
            return
        start, end = pr
        settings = self._current_settings_snapshot()
        item = QueueItem(
            item_id=self._next_item_id,
            url=url,
            quality=settings["quality"],
            container=settings["container"],
            save_dir=settings["save_dir"],
            playlist_start=start,
            playlist_end=end,
            status="queued",
            status_text="Queued",
            added_at=datetime.now(),
        )
        self._next_item_id += 1
        self._items.append(item)
        self._item_by_id[item.item_id] = item
        self._build_queue_row(item)
        self._refresh_queue_count()
        self._start_meta_fetch(item)
        self._set_url_error("")
        self._set_url_placeholder()
        self._log(f"Queued: {url}")
        self._set_status("Ready", f"{len(self._items)} item(s) in queue.")

    def _on_download_all(self) -> None:
        if not self._items:
            url = self._get_url()
            if url:
                self._on_add_to_queue()
        if not self._items:
            self._set_url_error("Add a link to the queue first.")
            return
        self._stop_all = False
        if self._active_item_id is None:
            self._start_next_queued()
        else:
            self._set_status("Downloading…", "Already downloading. New items will run after the current one.")

    def _on_stop(self) -> None:
        self._stop_all = True
        if self._active_item_id is None:
            self._set_status("Stopped", "No active download.")
            return
        item = self._item_by_id.get(self._active_item_id)
        if item is None:
            return
        item.cancel_event.set()
        if self._paused and self._active_engine is not None:
            try:
                self._active_engine.resume()
            except Exception:
                pass
            self._paused = False
        self._log("Stop requested for the current download.")
        self._set_status("Stopping…", "Cancelling the current download.")
        self._set_button_enabled(self.stop_button, False)

    # ------------------------------------------------------------------
    # Queue rows
    # ------------------------------------------------------------------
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

    def _bind_wraplength(self, label) -> None:
        try:
            label.bind("<Configure>", lambda e, lbl=label: self._fit_wraplength(lbl, e))
        except Exception:
            pass

    def _progress_text(self, item: QueueItem, paused: bool | None = None) -> str:
        if paused is None:
            paused = item.status == "paused"
        parts: list[str] = []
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

    def _make_thumb_widgets(self, parent) -> tuple[tk.Frame, tk.Label]:
        t = self.theme
        frame = tk.Frame(parent, bg=t.surface_alt, width=132, height=74)
        frame.grid_propagate(False)
        label = tk.Label(
            frame,
            text="No preview",
            font=FONT_SMALL,
            bg=t.surface_alt,
            fg=t.text_dim,
            anchor="center",
        )
        label.place(relx=0.5, rely=0.5, anchor="center")
        return frame, label

    def _load_thumb_into_label(self, path_str: str, label) -> bool:
        try:
            img = tk.PhotoImage(file=str(path_str))
            factor = max(1, (img.width() + 131) // 132)
            if factor > 1:
                img = img.subsample(factor, factor)
            label.configure(image=img, text="")
            try:
                label.image = img
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _small_row_button(self, parent, text: str, command) -> tk.Button:
        t = self.theme
        return tk.Button(
            parent,
            text=text,
            font=FONT_SMALL,
            bg=t.surface_alt,
            fg=t.text,
            activebackground=t.border,
            activeforeground=t.text,
            relief="flat",
            bd=0,
            padx=8,
            pady=4,
            cursor="hand2",
            command=command,
        )

    def _build_queue_row(self, item: QueueItem) -> None:
        t = self.theme
        row = tk.Frame(self.queue_items_frame, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=10, pady=8)
        row.pack(fill=tk.X, pady=(0, 8))
        row.columnconfigure(1, weight=1)
        row.columnconfigure(2, minsize=96)

        thumb_frame, thumb_label = self._make_thumb_widgets(row)
        thumb_frame.grid(row=0, column=0, sticky="nw")

        middle = tk.Frame(row, bg=t.surface)
        middle.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        title = tk.Label(
            middle,
            text=_shorten(item.url, 72),
            font=FONT_BODY_BOLD,
            bg=t.surface,
            fg=t.text,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        title.pack(fill=tk.X, anchor="w")
        self._bind_wraplength(title)
        meta = tk.Label(
            middle,
            text="",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        meta.pack(fill=tk.X, pady=(2, 2))
        self._bind_wraplength(meta)
        status = tk.Label(
            middle,
            text=item.status_text,
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        status.pack(fill=tk.X)
        self._bind_wraplength(status)

        right = tk.Frame(row, bg=t.surface, width=96)
        right.grid(row=0, column=2, sticky="new")
        pause_btn = self._small_row_button(right, "Pause", lambda i=item.item_id: self._toggle_pause(i))
        pause_btn.pack(fill=tk.X, pady=(0, 6))
        cancel_btn = self._small_row_button(right, "Cancel", lambda i=item.item_id: self._cancel_item(i))
        cancel_btn.pack(fill=tk.X, pady=(0, 6))
        open_file_btn = self._small_row_button(right, "Open file", lambda i=item.item_id: self._open_item_file(i))
        open_file_btn.pack(fill=tk.X, pady=(0, 6))
        open_folder_btn = self._small_row_button(right, "Open folder", lambda i=item.item_id: self._open_item_folder(i))
        open_folder_btn.pack(fill=tk.X, pady=(0, 6))
        remove_btn = self._small_row_button(right, "Remove", lambda i=item.item_id: self._remove_item(i))
        remove_btn.pack(fill=tk.X)

        pbar = ttk.Progressbar(
            row,
            orient="horizontal",
            mode="determinate",
            maximum=100,
            style="Horizontal.TProgressbar",
        )
        pbar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        pbar["value"] = 0

        item.widgets = {
            "row": row,
            "title": title,
            "meta": meta,
            "status": status,
            "pbar": pbar,
            "pause_btn": pause_btn,
            "cancel_btn": cancel_btn,
            "remove_btn": remove_btn,
            "open_file_btn": open_file_btn,
            "open_folder_btn": open_folder_btn,
            "thumb_frame": thumb_frame,
            "thumb_label": thumb_label,
        }
        self._refresh_queue_row_state(item)

    def _refresh_queue_row_state(self, item: QueueItem) -> None:
        w = item.widgets
        if not w:
            return
        is_active = self._active_item_id == item.item_id and item.status in {"downloading", "paused"}
        is_queued = item.status == "queued"
        self._set_button_enabled(w["pause_btn"], is_active)
        try:
            w["pause_btn"].configure(text="Resume" if (is_active and self._paused) else "Pause")
        except Exception:
            pass
        self._set_button_enabled(w["cancel_btn"], is_active)
        self._set_button_enabled(w["remove_btn"], not is_active)
        has_file = bool(item.files)
        self._set_button_enabled(w["open_file_btn"], has_file)
        self._set_button_enabled(w["open_folder_btn"], True)

        t = self.theme
        color = t.text_dim
        if item.status == "downloading" or item.status == "paused":
            color = t.accent
        elif item.status == "done":
            color = t.success
        elif item.status == "completed_with_errors":
            color = t.warning
        elif item.status in {"failed", "cancelled"}:
            color = t.danger

        display_text = item.status_text
        if item.status in {"downloading", "paused"} and (
            item.percent is not None or item.speed or item.eta
        ):
            display_text = self._progress_text(item)
        elif item.status == "done" and item.files:
            display_text = Path(item.files[0]).name

        try:
            w["status"].configure(text=display_text, fg=color)
        except Exception:
            pass
        try:
            w["title"].configure(text=_shorten(item.title or item.url, 90))
        except Exception:
            pass
        try:
            meta_text = f"{item.added_at:%d %b %Y %H:%M} · {item.quality} · {item.container.upper()}"
            if item.files:
                first = Path(item.files[0])
                if first.exists():
                    size_text = _format_size(first.stat().st_size)
                    if size_text:
                        meta_text = f"{meta_text} · {size_text}"
            w["meta"].configure(text=meta_text)
        except Exception:
            pass
        try:
            if is_queued:
                w["pbar"]["value"] = 0
            elif item.percent is not None and item.status in {"downloading", "paused"}:
                w["pbar"]["value"] = max(0.0, min(100.0, float(item.percent)))
        except Exception:
            pass

    def _refresh_all_queue_rows(self) -> None:
        for item in self._items:
            self._refresh_queue_row_state(item)

    # ------------------------------------------------------------------
    # Meta fetch (title + thumbnail) on enqueue, worker thread
    # ------------------------------------------------------------------
    def _start_meta_fetch(self, item: QueueItem) -> None:
        url = item.url
        item_id = item.item_id

        def worker() -> None:
            title: str | None = None
            png_path: str | None = None
            try:
                cmd = ytdlp_command()
                if cmd:
                    key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
                    tdir = thumbs_dir()
                    outtmpl = str(tdir / f"{key}.%(ext)s")
                    args = [
                        *cmd,
                        "--skip-download",
                        "--no-playlist",
                        "--write-thumbnail",
                        "--no-progress",
                        "-o",
                        outtmpl,
                        "--print",
                        "%(title)s",
                        "--",
                        url,
                    ]
                    result = subprocess.run(
                        args,
                        capture_output=True,
                        text=True,
                        timeout=90,
                        **subprocess_no_window(),
                    )
                    for line in (result.stdout or "").splitlines():
                        cleaned = line.strip()
                        if cleaned and not cleaned.startswith("[") and "ERROR" not in cleaned:
                            title = cleaned
                            break
                    candidates = [p for p in tdir.glob(key + ".*") if p.is_file()]
                    src = None
                    pngs = [p for p in candidates if p.suffix.lower() == ".png"]
                    if pngs:
                        src = sorted(pngs)[0]
                    elif candidates:
                        src = sorted(candidates)[0]
                    if src is not None:
                        if src.suffix.lower() == ".png":
                            png_path = str(src)
                        else:
                            ff = find_ffmpeg()
                            if ff:
                                dst = tdir / (key + ".png")
                                subprocess.run(
                                    [str(ff), "-y", "-i", str(src), "-vf", "scale=240:-1", str(dst)],
                                    capture_output=True,
                                    text=True,
                                    timeout=30,
                                    **subprocess_no_window(),
                                )
                                if dst.exists():
                                    png_path = str(dst)
            except Exception:
                pass
            try:
                self.ui_queue.put(("meta", item_id, title, png_path))
            except Exception:
                pass

        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            pass

    def _handle_meta(self, item_id: int, title: Any, png_path: Any) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        if title:
            item.title = str(title)
        if png_path:
            item.thumb_path = str(png_path)
            thumb_label = item.widgets.get("thumb_label")
            if thumb_label is not None:
                self._load_thumb_into_label(str(png_path), thumb_label)
        self._refresh_queue_row_state(item)

    # ------------------------------------------------------------------
    # Queue item actions
    # ------------------------------------------------------------------
    def _remove_item(self, item_id: int) -> None:
        if self._active_item_id == item_id:
            return
        item = self._item_by_id.get(item_id)
        if not item:
            return
        try:
            row = item.widgets.get("row")
            if row is not None:
                row.destroy()
        except Exception:
            pass
        self._items = [i for i in self._items if i.item_id != item_id]
        self._item_by_id.pop(item_id, None)
        self._refresh_queue_count()
        self._set_status("Ready", f"{len(self._items)} item(s) in queue.")

    def _cancel_item(self, item_id: int) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        if self._active_item_id != item_id:
            return
        item.cancel_event.set()
        if self._paused and self._active_engine is not None:
            try:
                self._active_engine.resume()
            except Exception:
                pass
            self._paused = False
        self._log(f"Cancel requested: {item.url}")
        self._set_button_enabled(self.stop_button, False)

    def _toggle_pause(self, item_id: int) -> None:
        if self._active_item_id != item_id:
            return
        item = self._item_by_id.get(item_id)
        engine = self._active_engine
        if not item or engine is None:
            return
        if not self._paused:
            ok = False
            try:
                ok = engine.pause()
            except Exception:
                ok = False
            if ok:
                self._paused = True
                item.status = "paused"
                item.status_text = (
                    self._progress_text(item, paused=True)
                    if (item.percent is not None or item.speed or item.eta)
                    else "Paused"
                )
                self._log("Download paused.")
                self._set_status("Paused", _shorten(item.url, 80), warn=True)
            else:
                self._log("Pause is not supported on this system for this download.")
                try:
                    item.widgets["pause_btn"].configure(state=tk.DISABLED)
                except Exception:
                    pass
        else:
            ok = False
            try:
                ok = engine.resume()
            except Exception:
                ok = False
            if ok:
                self._paused = False
                item.status = "downloading"
                item.status_text = (
                    self._progress_text(item, paused=False)
                    if (item.percent is not None or item.speed or item.eta)
                    else "Downloading…"
                )
                self._log("Download resumed.")
                self._set_status("Downloading…", _shorten(item.url, 80))
            else:
                self._log("Could not resume this download.")
        self._refresh_queue_row_state(item)

    def _open_item_file(self, item_id: int) -> None:
        item = self._item_by_id.get(item_id)
        if not item or not item.files:
            return
        path = item.files[0]
        if not os.path.exists(path):
            self._log(f"File no longer exists: {path}")
            self._set_status("File not found", path, error=True)
            return
        try:
            open_path(path)
        except Exception as exc:
            self._log(f"Could not open file: {exc}")
            self._set_status("Could not open file", str(exc), error=True)

    def _open_item_folder(self, item_id: int) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        target = str(item.save_dir)
        if item.files:
            first = Path(item.files[0])
            if first.exists():
                target = str(first.parent)
        try:
            open_path(target)
        except Exception as exc:
            self._log(f"Could not open folder: {exc}")
            self._set_status("Could not open folder", str(exc), error=True)

    # ------------------------------------------------------------------
    # Download execution
    # ------------------------------------------------------------------
    def _start_next_queued(self) -> None:
        if self._active_item_id is not None:
            return
        next_item = None
        for item in self._items:
            if item.status == "queued":
                next_item = item
                break
        if next_item is None:
            self._set_button_enabled(self.stop_button, False)
            self._set_view_switch_actions_enabled(True)
            if self._stop_all:
                self._set_status("Stopped", "Remaining queued items were left in the queue.")
            else:
                if any(i.status in {"downloading", "paused"} for i in self._items):
                    return
                done_clean = sum(1 for i in self._items if i.status == "done")
                with_errors = sum(1 for i in self._items if i.status == "completed_with_errors")
                done = done_clean + with_errors
                failed = sum(1 for i in self._items if i.status == "failed")
                cancelled = sum(1 for i in self._items if i.status == "cancelled")
                if done or failed or cancelled:
                    if done_clean > 0 and failed == 0 and cancelled == 0 and with_errors == 0:
                        main = "Done"
                        success = True
                        warn = False
                    elif with_errors > 0 and failed == 0 and cancelled == 0:
                        main = "Completed with errors"
                        success = False
                        warn = True
                    else:
                        main = "Finished"
                        success = False
                        warn = True
                    detail_parts = [f"{done} completed"]
                    if with_errors > 0:
                        detail_parts.append(f"{with_errors} with errors")
                    detail_parts.append(f"{failed} failed")
                    detail_parts.append(f"{cancelled} cancelled")
                    self._set_status(main, ", ".join(detail_parts) + ".", success=success, warn=warn)
                else:
                    self._set_status("Ready", "No downloads running.")
            return

        self._start_item(next_item)

    def _start_item(self, item: QueueItem) -> None:
        self._active_item_id = item.item_id
        self._paused = False
        self._stop_all = False if not self._stop_all else self._stop_all
        item.cancel_event = threading.Event()
        item.status = "downloading"
        item.status_text = "Starting…"
        item.files = []
        item.errors = []
        item.result = None
        item.percent = None
        item.speed = ""
        item.eta = ""
        self._refresh_queue_row_state(item)
        self._refresh_all_queue_rows()
        self._set_button_enabled(self.stop_button, True)
        self._set_view_switch_actions_enabled(False)
        self._sync_sidebar_guards()
        self._set_status("Downloading…", _shorten(item.url, 80))
        self._log(f"Starting download: {item.url}")

        ytdlp_cmd = ytdlp_command()
        if ytdlp_cmd is None:
            self._log("yt-dlp was not found. Open Setup tools to install it.")
            item.status = "failed"
            item.status_text = "Failed — yt-dlp not found. Run Setup tools."
            item.errors = ["yt-dlp not found — run Setup"]
            self._active_item_id = None
            self._active_engine = None
            self._refresh_queue_row_state(item)
            self._set_button_enabled(self.stop_button, False)
            self._set_view_switch_actions_enabled(True)
            self._set_status("Failed", "yt-dlp not found. Run Setup tools.", error=True)
            if not self._stop_all:
                self._start_next_queued()
            return

        ffmpeg_path = find_ffmpeg()
        req = DownloadRequest(
            url=item.url,
            save_dir=item.save_dir,
            quality=item.quality,
            container=item.container,
            playlist_start=item.playlist_start,
            playlist_end=item.playlist_end,
            ytdlp_cmd=ytdlp_cmd,
            ffmpeg_path=ffmpeg_path,
        )

        def on_event(event: Event) -> None:
            try:
                self.ui_queue.put(("event", item.item_id, event))
            except Exception:
                pass

        engine = DownloaderEngine(on_event)
        self._active_engine = engine

        def worker() -> None:
            try:
                result = engine.download(req, item.cancel_event)
            except Exception as exc:
                try:
                    self.ui_queue.put(("worker_error", item.item_id, str(exc)))
                except Exception:
                    pass
                return
            try:
                self.ui_queue.put(("done", item.item_id, result))
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # UI queue polling / event handling
    # ------------------------------------------------------------------
    def _poll_ui_queue(self) -> None:
        if self._destroyed:
            return
        try:
            while True:
                try:
                    msg = self.ui_queue.get_nowait()
                except queue.Empty:
                    break
                self._handle_ui_message(msg)
        except Exception:
            pass
        finally:
            if not self._destroyed:
                try:
                    self._sync_sidebar_guards()
                except Exception:
                    pass
                try:
                    self._poll_job = self.after(40, self._poll_ui_queue)
                except Exception:
                    self._poll_job = None

    def _handle_ui_message(self, msg: tuple[Any, ...]) -> None:
        if not msg:
            return
        kind = msg[0]
        if kind == "dep_result":
            self._handle_dep_result(msg[1])
            return
        if kind == "event":
            _, item_id, event = msg
            self._handle_engine_event(item_id, event)
            return
        if kind == "worker_error":
            _, item_id, error = msg
            self._handle_worker_error(item_id, error)
            return
        if kind == "done":
            _, item_id, result = msg
            self._handle_item_done(item_id, result)
            return
        if kind == "meta":
            item_id = msg[1] if len(msg) > 1 else None
            title = msg[2] if len(msg) > 2 else None
            png_path = msg[3] if len(msg) > 3 else None
            self._handle_meta(item_id, title, png_path)
            return

    def _handle_engine_event(self, item_id: int, event: Event) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        if event.type == "progress":
            item.speed = event.speed or ""
            item.eta = event.eta or ""
            pct_val = None
            if event.percent is not None:
                try:
                    pct_val = max(0.0, min(100.0, float(event.percent)))
                except Exception:
                    pct_val = 0.0
                item.percent = pct_val
                try:
                    item.widgets["pbar"]["value"] = pct_val
                except Exception:
                    pass
            item.status = "paused" if self._paused and self._active_item_id == item_id else "downloading"
            if item.percent is not None or item.speed or item.eta:
                item.status_text = self._progress_text(item, paused=item.status == "paused")
            else:
                item.status_text = "Paused" if item.status == "paused" else "Downloading…"
            self._refresh_queue_row_state(item)
            if self._active_item_id == item_id and not self._paused:
                self._set_status("Downloading…", item.status_text)
            return

        if event.type == "log":
            if event.message:
                self._log(event.message)
            return

        if event.type == "error":
            msg = event.message or "Download error"
            item.errors.append(msg)
            self._log(msg)
            return

        if event.type == "file_finished":
            if event.filepath:
                item.files.append(event.filepath)
                name = event.filename or Path(event.filepath).name
                self._log(f"File finished: {name}")
                item.status_text = name
                self._refresh_queue_row_state(item)
            return

        if event.type == "finished":
            if event.message:
                self._log(event.message)
            return

    def _handle_worker_error(self, item_id: int, error: str) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        item.errors.append(error)
        item.status = "failed"
        item.status_text = _shorten(error, 120)
        self._log(f"Download failed: {error}")
        self._active_item_id = None
        self._active_engine = None
        self._paused = False
        self._refresh_queue_row_state(item)
        self._set_button_enabled(self.stop_button, False)
        self._set_view_switch_actions_enabled(True)
        self._set_status("Failed", _shorten(error, 100), error=True)
        if not self._stop_all:
            self._start_next_queued()

    def _handle_item_done(self, item_id: int, result: Any) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            if self._active_item_id == item_id:
                self._active_item_id = None
                self._active_engine = None
                self._paused = False
            return

        item.result = result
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
            getattr(result, "returncode", None) is None and not getattr(result, "ok", False) and item.cancel_event.is_set()
        )

        ok = bool(getattr(result, "ok", False))
        succeeded = int(getattr(result, "succeeded", 0) or 0)

        if cancelled and not ok:
            item.status = "cancelled"
            first_err = item.errors[0] if item.errors else "Cancelled"
            item.status_text = _shorten(first_err, 120) or "Cancelled"
            self._set_status("Cancelled", _shorten(item.url, 80), warn=True)
        elif ok:
            item.status = "done"
            if succeeded == 1 and item.files:
                item.status_text = Path(item.files[0]).name
            else:
                item.status_text = f"Done — {succeeded} file(s) downloaded"
            self._set_status("Done", item.status_text, success=True)
            self._record_history_for_item(item, status="completed")
            if self.open_after_var.get() and succeeded == 1 and item.files:
                try:
                    open_path(item.files[0])
                except Exception as exc:
                    self._log(f"Could not open downloaded file: {exc}")
        elif succeeded > 0 and not ok:
            item.status = "completed_with_errors"
            first_err = item.errors[0] if item.errors else "Some items failed"
            item.status_text = f"Completed with errors — {_shorten(first_err, 70)}"
            self._set_status("Completed with errors", item.status_text, warn=True)
            self._record_history_for_item(item, status="completed_with_errors")
        else:
            item.status = "failed"
            first_err = item.errors[0] if item.errors else "Download failed"
            item.status_text = _shorten(first_err, 120)
            self._set_status("Failed", _shorten(first_err, 100), error=True)

        try:
            item.widgets["pbar"]["value"] = 100 if item.status in {"done", "completed_with_errors"} else item.widgets["pbar"]["value"]
        except Exception:
            pass

        was_active = self._active_item_id == item_id
        if was_active:
            self._active_item_id = None
            self._active_engine = None
            self._paused = False
            self._set_button_enabled(self.stop_button, False)
            self._set_view_switch_actions_enabled(True)

        self._refresh_queue_row_state(item)
        self._refresh_all_queue_rows()

        if was_active and not self._stop_all:
            self._start_next_queued()
        elif was_active and self._stop_all:
            self._set_status("Stopped", "Current download stopped. Remaining items are still queued.", warn=True)

    def _record_history_for_item(self, item: QueueItem, *, status: str) -> None:
        for path_str in item.files:
            try:
                p = Path(path_str)
                size_bytes = p.stat().st_size if p.exists() else 0
            except Exception:
                size_bytes = 0
            entry = {
                "url": item.url,
                "title": Path(path_str).stem,
                "filepath": str(path_str),
                "quality": item.quality,
                "status": status,
                "size_bytes": size_bytes,
                "downloaded_at": _utc_now_iso(),
                "thumb_path": item.thumb_path or "",
            }
            try:
                add_history(entry)
            except Exception:
                pass
        self._refresh_history_tree()

    # ------------------------------------------------------------------
    # History page
    # ------------------------------------------------------------------
    def _build_history_page(self, parent: tk.Misc) -> None:
        t = self.theme

        header = tk.Frame(parent, bg=t.bg)
        header.pack(fill=tk.X, padx=20, pady=(16, 8))
        section_title(header, "History", t).pack(side=tk.LEFT)
        self.clear_history_btn = tk.Button(
            header,
            text="Clear history",
            font=FONT_SMALL,
            bg=t.bg,
            fg=t.text_dim,
            activebackground=t.bg,
            activeforeground=t.danger,
            relief="flat",
            bd=0,
            padx=4,
            pady=2,
            cursor="hand2",
            command=self._on_clear_history,
        )
        self.clear_history_btn.pack(side=tk.RIGHT)

        self.history_message_var = tk.StringVar(value="")
        tk.Label(
            parent,
            textvariable=self.history_message_var,
            font=FONT_SMALL,
            bg=t.bg,
            fg=t.danger,
            anchor="w",
            justify="left",
        ).pack(fill=tk.X, padx=20, pady=(0, 6))

        scroll_outer = tk.Frame(parent, bg=t.bg)
        scroll_outer.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 20))

        self._history_canvas = tk.Canvas(scroll_outer, bg=t.bg, highlightthickness=0, bd=0)
        self._history_scrollbar = ttk.Scrollbar(scroll_outer, orient="vertical", command=self._history_canvas.yview)
        self._history_canvas.configure(yscrollcommand=self._history_scrollbar.set)
        self._history_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._history_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._history_inner = tk.Frame(self._history_canvas, bg=t.bg)
        self._history_page_window = self._history_canvas.create_window(
            (0, 0), window=self._history_inner, anchor="nw"
        )
        self._history_inner.bind("<Configure>", self._on_history_page_configure)
        self._history_canvas.bind("<Configure>", self._on_history_canvas_configure)

        self.history_rows_frame = tk.Frame(self._history_inner, bg=t.bg)
        self.history_rows_frame.pack(fill=tk.X)
        self.history_empty_label = tk.Label(
            self.history_rows_frame,
            text="No downloads yet.",
            font=FONT_BODY,
            bg=t.bg,
            fg=t.text_dim,
            anchor="w",
            justify="left",
        )
        self.history_empty_label.pack(fill=tk.X, anchor="w")

    def _history_date_text(self, entry: dict[str, Any]) -> str:
        raw = str(entry.get("downloaded_at", "") or "")
        if not raw:
            return ""
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt.strftime("%d %b %Y %H:%M")
        except Exception:
            return raw[:16].replace("T", " ")

    def _refresh_history_tree(self) -> None:
        rows_frame = getattr(self, "history_rows_frame", None)
        if rows_frame is None:
            return
        try:
            for child in list(rows_frame.winfo_children()):
                if child is not getattr(self, "history_empty_label", None):
                    try:
                        child.destroy()
                    except Exception:
                        pass
        except Exception:
            return
        try:
            items = load_history()
        except Exception:
            items = []
        entries = [e for e in items if isinstance(e, dict)]
        empty_label = getattr(self, "history_empty_label", None)
        if not entries:
            if empty_label is not None:
                try:
                    if not empty_label.winfo_ismapped():
                        empty_label.pack(fill=tk.X, anchor="w")
                except Exception:
                    pass
            return
        if empty_label is not None:
            try:
                empty_label.pack_forget()
            except Exception:
                pass
        for entry in entries:
            self._build_history_row(entry)

    def _build_history_row(self, entry: dict[str, Any]) -> None:
        t = self.theme
        filepath = str(entry.get("filepath", "") or "")
        title_text = str(entry.get("title", "") or "") or (Path(filepath).stem if filepath else "") or "(unknown)"
        date_text = self._history_date_text(entry)
        quality = str(entry.get("quality", "") or "")
        status = str(entry.get("status", "") or "")
        try:
            size_bytes = int(entry.get("size_bytes", 0) or 0)
        except Exception:
            size_bytes = 0
        meta_text = f"{date_text} · {quality} · {status} · {size_bytes / 1024 / 1024:.1f} MB"

        row = tk.Frame(self.history_rows_frame, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=10, pady=8)
        row.pack(fill=tk.X, pady=(0, 8))
        row.columnconfigure(1, weight=1)
        row.columnconfigure(2, minsize=96)

        thumb_frame, thumb_label = self._make_thumb_widgets(row)
        thumb_frame.grid(row=0, column=0, sticky="nw")
        thumb_path = str(entry.get("thumb_path", "") or "")
        if thumb_path and Path(thumb_path).exists():
            self._load_thumb_into_label(thumb_path, thumb_label)

        middle = tk.Frame(row, bg=t.surface)
        middle.grid(row=0, column=1, sticky="ew", padx=(12, 8))
        hist_title = tk.Label(
            middle,
            text=_shorten(title_text, 90),
            font=FONT_BODY_BOLD,
            bg=t.surface,
            fg=t.text,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        hist_title.pack(fill=tk.X, anchor="w")
        self._bind_wraplength(hist_title)
        hist_meta = tk.Label(
            middle,
            text=meta_text,
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        hist_meta.pack(fill=tk.X, pady=(2, 0))
        self._bind_wraplength(hist_meta)

        right = tk.Frame(row, bg=t.surface, width=96)
        right.grid(row=0, column=2, sticky="new")
        self._small_row_button(right, "Open file", lambda e=dict(entry): self._open_history_entry_file(e)).pack(fill=tk.X, pady=(0, 6))
        self._small_row_button(right, "Open folder", lambda e=dict(entry): self._open_history_entry_folder(e)).pack(fill=tk.X)

    def _open_history_entry_file(self, entry: dict[str, Any]) -> None:
        path = str(entry.get("filepath", "") or "")
        if not path or not os.path.exists(path):
            self.history_message_var.set(f"File no longer exists: {path}")
            return
        self.history_message_var.set("")
        try:
            open_path(path)
        except Exception as exc:
            self.history_message_var.set(f"Could not open file: {exc}")

    def _open_history_entry_folder(self, entry: dict[str, Any]) -> None:
        path = str(entry.get("filepath", "") or "")
        folder = str(Path(path).parent) if path else ""
        if not folder or not os.path.exists(folder):
            self.history_message_var.set(f"Folder no longer exists: {folder}")
            return
        self.history_message_var.set("")
        try:
            open_path(folder)
        except Exception as exc:
            self.history_message_var.set(f"Could not open folder: {exc}")

    def _on_clear_history(self) -> None:
        if not self._clear_history_armed:
            self._clear_history_armed = True
            self.clear_history_btn.configure(text="Click again to confirm", fg=self.theme.danger)
            if self._clear_history_arm_job is not None:
                try:
                    self.after_cancel(self._clear_history_arm_job)
                except Exception:
                    pass
            self._clear_history_arm_job = self.after(3000, self._disarm_clear_history)
            return
        self._disarm_clear_history()
        try:
            clear_history()
        except Exception:
            pass
        self._refresh_history_tree()
        self.history_message_var.set("History cleared.")
        self._log("History cleared.")

    def _disarm_clear_history(self) -> None:
        self._clear_history_armed = False
        try:
            self.clear_history_btn.configure(text="Clear history", fg=self.theme.text_dim)
        except Exception:
            pass
        self._clear_history_arm_job = None

    # ------------------------------------------------------------------
    # Logs popup
    # ------------------------------------------------------------------
    def _open_logs(self) -> None:
        existing = self._logs_popup
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    try:
                        existing.focus_set()
                    except Exception:
                        pass
                    return
            except Exception:
                pass
            self._logs_popup = None
            self._logs_text = None

        t = self.theme
        popup = tk.Toplevel(self)
        popup.title("Logs")
        try:
            popup.configure(bg=t.bg)
        except Exception:
            pass
        # 680x440 centered over the root window, guarded.
        try:
            root = self.winfo_toplevel()
            x = max(0, root.winfo_rootx() + (root.winfo_width() - 680) // 2)
            y = max(0, root.winfo_rooty() + (root.winfo_height() - 440) // 2)
            popup.geometry(f"680x440+{x}+{y}")
        except Exception:
            try:
                popup.geometry("680x440")
            except Exception:
                pass

        scrollbar = ttk.Scrollbar(popup, orient="vertical")
        text = tk.Text(
            popup,
            font=FONT_MONO,
            bg=t.surface_alt,
            fg=t.text,
            insertbackground=t.accent,
            selectbackground=t.accent,
            selectforeground=t.on_accent,
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="word",
            padx=8,
            pady=6,
            state="disabled",
        )
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 12), pady=(12, 6))
        scrollbar.configure(command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(12, 6), pady=(12, 6))

        bottom = tk.Frame(popup, bg=t.bg)
        bottom.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=(6, 12))
        primary_button(bottom, "Close", self._close_logs, t).pack(side=tk.RIGHT)

        self._logs_popup = popup
        self._logs_text = text
        popup.protocol("WM_DELETE_WINDOW", self._close_logs)
        popup.bind("<Destroy>", self._on_logs_popup_destroy)

        # Populate from the source-of-truth line list.
        try:
            text.configure(state="normal")
            try:
                text.delete("1.0", tk.END)
                for line in self._log_lines:
                    text.insert(tk.END, line + "\n")
                text.see(tk.END)
            finally:
                if self._logs_text is text and not self._destroyed:
                    try:
                        text.configure(state="disabled")
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            popup.lift()
            popup.focus_set()
        except Exception:
            pass

    def _on_logs_popup_destroy(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self._logs_popup:
            return
        self._logs_popup = None
        self._logs_text = None

    def _close_logs(self) -> None:
        popup = self._logs_popup
        self._logs_popup = None
        self._logs_text = None
        if popup is not None:
            try:
                popup.destroy()
            except Exception:
                pass

    def _log(self, message: str) -> None:
        if not message:
            return
        text_line = message.rstrip()
        self._log_lines.append(text_line)
        if len(self._log_lines) > self._log_max_lines:
            del self._log_lines[: len(self._log_lines) - self._log_max_lines]
        self._log_line_count = len(self._log_lines)

        text = self._logs_text
        if text is None:
            return
        try:
            if not text.winfo_exists():
                self._logs_text = None
                return
        except Exception:
            self._logs_text = None
            return
        try:
            text.configure(state="normal")
            try:
                text.insert(tk.END, text_line + "\n")
                text.see(tk.END)
            finally:
                try:
                    text.configure(state="disabled")
                except Exception:
                    pass
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Dependency check
    # ------------------------------------------------------------------
    def _start_dep_check(self) -> None:
        if self._dep_job_started:
            return
        self._dep_job_started = True

        def worker() -> None:
            try:
                report = check_dependencies()
            except Exception as exc:
                try:
                    self.ui_queue.put(("dep_result", {"error": str(exc)}))
                except Exception:
                    pass
                return
            try:
                self.ui_queue.put(("dep_result", {"ready": report.ready}))
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _handle_dep_result(self, payload: dict[str, Any]) -> None:
        if payload.get("error"):
            self._show_dep_banner(True)
            self._log(f"Dependency check failed: {payload['error']}")
            return
        ready = bool(payload.get("ready"))
        self._deps_ready = ready
        self._show_dep_banner(not ready)
        if ready:
            self._log("Dependency check: yt-dlp and ffmpeg are available.")
        else:
            self._log("Dependency check: yt-dlp or ffmpeg is missing. Use Setup tools.")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _on_destroy(self, event: tk.Event | None = None) -> None:
        if event is not None and getattr(event, "widget", None) is not self:
            return
        if self._destroyed:
            return
        self._destroyed = True
        try:
            self._close_logs()
        except Exception:
            pass
        try:
            if self._active_item_id is not None:
                item = self._item_by_id.get(self._active_item_id)
                if item is not None:
                    item.cancel_event.set()
                if self._paused and self._active_engine is not None:
                    try:
                        self._active_engine.resume()
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            if self._poll_job is not None:
                self.after_cancel(self._poll_job)
        except Exception:
            pass
        try:
            if self._clear_history_arm_job is not None:
                self.after_cancel(self._clear_history_arm_job)
        except Exception:
            pass
