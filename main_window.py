"""Main application view for StreamGet v2.1.

This module defines MainView, the primary download UI. It is import-safe and
performs no Tk work at import time.
"""

from __future__ import annotations

import os
import queue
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
    clear_history,
    load_history,
    open_path,
    update_config,
)
from deps import check_dependencies, find_ffmpeg, ytdlp_command
from engine import DownloadRequest, DownloaderEngine, Event
from theme import (
    FONT_BODY,
    FONT_BODY_BOLD,
    FONT_HEADING,
    FONT_MONO,
    FONT_SMALL,
    FONT_SMALL_BOLD,
    FONT_TITLE,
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


class MainView(tk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        theme,
        config: dict,
        on_open_onboarding: Callable[[], None],
        on_toggle_theme: Callable[[], None],
    ) -> None:
        super().__init__(master, bg=theme.bg)
        self.theme = theme
        self.config = dict(config)
        self.on_open_onboarding = on_open_onboarding
        self.on_toggle_theme = on_toggle_theme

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

        self._log_visible = True
        self._log_line_count = 0
        self._log_max_lines = 800
        self._destroyed = False
        self._clear_history_armed = False
        self._clear_history_arm_job: str | None = None

        self._build_ui()
        self._refresh_history_tree()
        self._start_dep_check()
        self._poll_ui_queue()
        self.bind("<Destroy>", self._on_destroy)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        t = self.theme

        # Footer pinned to bottom first.
        self.footer = tk.Frame(self, bg=t.surface, padx=20, pady=10)
        self.footer.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Frame(self, bg=t.border, height=1).pack(side=tk.BOTTOM, fill=tk.X)

        footer_left = tk.Frame(self.footer, bg=t.surface)
        footer_left.pack(side=tk.LEFT, anchor="w")
        tk.Label(
            footer_left,
            text="Developed by Md. Imran Ali",
            font=FONT_SMALL_BOLD,
            bg=t.surface,
            fg=t.text,
        ).pack(anchor="w")
        links = tk.Frame(footer_left, bg=t.surface)
        links.pack(anchor="w", pady=(4, 0))
        self._link_button(links, "GitHub", "https://github.com/Imran-Ali-101/").pack(side=tk.LEFT, padx=(0, 10))
        self._link_button(links, "LinkedIn", "https://www.linkedin.com/in/imran-ali101/").pack(side=tk.LEFT, padx=(0, 10))
        self._link_button(links, "Email", "mailto:imran.28279@gmail.com").pack(side=tk.LEFT)

        tk.Label(
            self.footer,
            text=f"StreamGet v{APP_VERSION}",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
        ).pack(side=tk.RIGHT, anchor="e")

        # Scrollable content area.
        self.canvas = tk.Canvas(self, bg=t.bg, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.page = tk.Frame(self.canvas, bg=t.bg)
        self._page_window = self.canvas.create_window((0, 0), window=self.page, anchor="nw")
        self.page.bind("<Configure>", self._on_page_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        # Mouse wheel (Linux/Windows/macOS variants)
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.canvas.bind_all("<Button-4>", self._on_mousewheel_linux, add="+")
        self.canvas.bind_all("<Button-5>", self._on_mousewheel_linux, add="+")

        content = tk.Frame(self.page, bg=t.bg, padx=20, pady=16)
        content.pack(fill=tk.BOTH, expand=True)

        self._build_header(content)
        self._build_dep_banner(content)
        self._build_url_section(content)
        self._build_controls_section(content)
        self._build_action_row(content)
        self._build_status_line(content)
        self._build_queue_section(content)
        self._build_history_section(content)
        self._build_log_section(content)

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

    def _on_mousewheel(self, event: tk.Event) -> None:
        # Only scroll if this view still exists.
        if self._destroyed:
            return
        try:
            delta = event.delta
            if delta == 0:
                return
            # Windows/macOS: delta is multiple of 120; Linux sometimes uses other values.
            step = -1 if delta > 0 else 1
            if abs(delta) >= 120:
                step = int(-delta / 120)
            self.canvas.yview_scroll(step, "units")
        except Exception:
            pass

    def _on_mousewheel_linux(self, event: tk.Event) -> None:
        if self._destroyed:
            return
        try:
            if event.num == 4:
                self.canvas.yview_scroll(-1, "units")
            elif event.num == 5:
                self.canvas.yview_scroll(1, "units")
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
        lbl.bind("<Enter>", lambda _e: lbl.configure(fg=t.accent_hover))
        lbl.bind("<Leave>", lambda _e: lbl.configure(fg=t.accent))
        return lbl

    def _open_url(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as exc:
            self._log(f"Could not open link: {exc}")

    # ------------------------------------------------------------------
    # Header / banner
    # ------------------------------------------------------------------
    def _build_header(self, parent: tk.Misc) -> None:
        t = self.theme
        header = tk.Frame(parent, bg=t.bg)
        header.pack(fill=tk.X, pady=(0, 12))

        left = tk.Frame(header, bg=t.bg)
        left.pack(side=tk.LEFT, anchor="w")
        title_row = tk.Frame(left, bg=t.bg)
        title_row.pack(anchor="w")
        tk.Label(title_row, text="Stream", font=FONT_TITLE, bg=t.bg, fg=t.text).pack(side=tk.LEFT)
        tk.Label(title_row, text="Get", font=FONT_TITLE, bg=t.bg, fg=t.accent).pack(side=tk.LEFT)
        tk.Label(
            title_row,
            text=f"  v{APP_VERSION}  ",
            font=FONT_SMALL_BOLD,
            bg=t.surface_alt,
            fg=t.accent,
            padx=6,
            pady=2,
        ).pack(side=tk.LEFT, padx=(10, 0))
        tk.Label(
            left,
            text="Download videos and playlists with a simple, reliable queue.",
            font=FONT_SMALL,
            bg=t.bg,
            fg=t.text_dim,
        ).pack(anchor="w", pady=(4, 0))

        right = tk.Frame(header, bg=t.bg)
        right.pack(side=tk.RIGHT, anchor="e")
        self._setup_button = secondary_button(right, "Setup tools", self.on_open_onboarding, t)
        self._setup_button.pack(side=tk.LEFT, padx=(0, 8))
        theme_label = "Light mode" if t.name == "dark" else "Dark mode"
        self._theme_toggle_button = secondary_button(right, theme_label, self.on_toggle_theme, t)
        self._theme_toggle_button.pack(side=tk.LEFT)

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
        self._banner_setup_button = secondary_button(self.dep_banner, "Open setup", self.on_open_onboarding, t)
        self._banner_setup_button.pack(side=tk.RIGHT)
        self._deps_ready = None

    def _set_view_switch_actions_enabled(self, enabled: bool) -> None:
        """Enable/disable actions that rebuild the view (would cancel active download)."""
        for name in ("_setup_button", "_theme_toggle_button", "_banner_setup_button"):
            btn = getattr(self, name, None)
            if btn is None:
                continue
            try:
                btn.configure(state=tk.NORMAL if enabled else tk.DISABLED)
            except Exception:
                pass

    def _show_dep_banner(self, show: bool) -> None:
        try:
            if show:
                if not self.dep_banner.winfo_ismapped():
                    # place after header (second child area) by packing near top of scroll content
                    self.dep_banner.pack(fill=tk.X, pady=(0, 12), after=self.dep_banner.master.winfo_children()[0])
            else:
                if self.dep_banner.winfo_ismapped():
                    self.dep_banner.pack_forget()
        except Exception:
            # Fallback: simple pack/forget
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
        section_title(parent, "Video link", t).pack(anchor="w", pady=(0, 8))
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
    # Controls
    # ------------------------------------------------------------------
    def _build_controls_section(self, parent: tk.Misc) -> None:
        t = self.theme
        section_title(parent, "Download settings", t).pack(anchor="w", pady=(0, 8))
        card = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=12, pady=12)
        card.pack(fill=tk.X, pady=(0, 14))

        # Row 1: quality/format/open-after
        row1 = tk.Frame(card, bg=t.surface)
        row1.pack(fill=tk.X, pady=(0, 10))

        q_wrap = tk.Frame(row1, bg=t.surface)
        q_wrap.pack(side=tk.LEFT, padx=(0, 16))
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

        f_wrap = tk.Frame(row1, bg=t.surface)
        f_wrap.pack(side=tk.LEFT, padx=(0, 16))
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

        self.open_after_var = tk.BooleanVar(value=bool(self.config.get("open_after", False)))
        self.open_after_cb = tk.Checkbutton(
            row1,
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
        self.open_after_cb.pack(side=tk.LEFT, anchor="s", pady=(18, 0))

        # Row 2: save location
        row2 = tk.Frame(card, bg=t.surface)
        row2.pack(fill=tk.X, pady=(0, 10))
        tk.Label(row2, text="Save location", font=FONT_SMALL_BOLD, bg=t.surface, fg=t.text).pack(anchor="w")
        row2b = tk.Frame(card, bg=t.surface)
        row2b.pack(fill=tk.X, pady=(0, 10))
        self.folder_var = tk.StringVar(value=str(self.config.get("last_folder", str(Path.home() / "Videos"))))
        self.folder_entry = tk.Entry(
            row2b,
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
        self.folder_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=7, padx=(0, 8))
        secondary_button(row2b, "Browse…", self._browse_folder, t).pack(side=tk.LEFT, padx=(0, 8))
        secondary_button(row2b, "Open folder", self._open_save_folder, t).pack(side=tk.LEFT)

        # Row 3: playlist range
        row3 = tk.Frame(card, bg=t.surface)
        row3.pack(fill=tk.X)
        tk.Label(row3, text="Playlist range", font=FONT_SMALL_BOLD, bg=t.surface, fg=t.text).pack(anchor="w")
        row3b = tk.Frame(card, bg=t.surface)
        row3b.pack(fill=tk.X, pady=(4, 0))
        tk.Label(row3b, text="From", font=FONT_SMALL, bg=t.surface, fg=t.text_dim).pack(side=tk.LEFT)
        self.range_start_var = tk.StringVar()
        self.range_start_entry = tk.Entry(
            row3b,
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
        tk.Label(row3b, text="To", font=FONT_SMALL, bg=t.surface, fg=t.text_dim).pack(side=tk.LEFT)
        self.range_end_var = tk.StringVar()
        self.range_end_entry = tk.Entry(
            row3b,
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
            row3b,
            text="(blank = all)",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
        ).pack(side=tk.LEFT)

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
            # Keep the selection anyway; download will surface errors later.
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

    def _set_button_enabled(self, button: tk.Button, enabled: bool) -> None:
        try:
            button.configure(state=tk.NORMAL if enabled else tk.DISABLED)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Queue section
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

        self.queue_card = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=10, pady=10)
        self.queue_card.pack(fill=tk.X, pady=(0, 14))

        self.queue_empty_label = tk.Label(
            self.queue_card,
            text="No downloads queued yet.",
            font=FONT_BODY,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
            justify="left",
        )
        self.queue_empty_label.pack(fill=tk.X, anchor="w")

        self.queue_items_frame = tk.Frame(self.queue_card, bg=t.surface)
        self.queue_items_frame.pack(fill=tk.X)

    def _refresh_queue_count(self) -> None:
        n = len(self._items)
        self.queue_count_var.set(f"{n} item" if n == 1 else f"{n} items")
        if n == 0:
            if not self.queue_empty_label.winfo_ismapped():
                self.queue_empty_label.pack(fill=tk.X, anchor="w")
        else:
            if self.queue_empty_label.winfo_ismapped():
                self.queue_empty_label.pack_forget()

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
        )
        self._next_item_id += 1
        self._items.append(item)
        self._item_by_id[item.item_id] = item
        self._build_queue_row(item)
        self._refresh_queue_count()
        self._set_url_error("")
        # Clear URL for next entry.
        self._set_url_placeholder()
        self._log(f"Queued: {url}")
        self._set_status("Ready", f"{len(self._items)} item(s) in queue.")

    def _on_download_all(self) -> None:
        # If queue is empty but URL is filled, enqueue it first.
        if not self._items:
            url = self._get_url()
            if url:
                self._on_add_to_queue()
        if not self._items:
            self._set_url_error("Add a link to the queue first.")
            return
        # Start if nothing active.
        self._stop_all = False
        if self._active_item_id is None:
            self._start_next_queued()
        else:
            self._set_status("Downloading…", "Already downloading. New items will run after the current one.")

    def _on_stop(self) -> None:
        # Stop active and prevent auto-starting remaining items.
        self._stop_all = True
        if self._active_item_id is None:
            self._set_status("Stopped", "No active download.")
            return
        item = self._item_by_id.get(self._active_item_id)
        if item is None:
            return
        item.cancel_event.set()
        if self._paused and self._active_engine is not None:
            # Resume the process so it can observe termination.
            try:
                self._active_engine.resume()
            except Exception:
                pass
            self._paused = False
        self._log("Stop requested for the current download.")
        self._set_status("Stopping…", "Cancelling the current download.")
        self._set_button_enabled(self.stop_button, False)

    def _build_queue_row(self, item: QueueItem) -> None:
        t = self.theme
        row = tk.Frame(self.queue_items_frame, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=10, pady=8)
        row.pack(fill=tk.X, pady=(0, 8))

        top = tk.Frame(row, bg=t.surface)
        top.pack(fill=tk.X)
        title = tk.Label(
            top,
            text=_shorten(item.url, 90),
            font=FONT_BODY_BOLD,
            bg=t.surface,
            fg=t.text,
            anchor="w",
            justify="left",
            wraplength=700,
        )
        title.pack(side=tk.LEFT, fill=tk.X, expand=True)

        btns = tk.Frame(top, bg=t.surface)
        btns.pack(side=tk.RIGHT, anchor="n")

        pause_btn = tk.Button(
            btns,
            text="Pause",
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
            command=lambda i=item.item_id: self._toggle_pause(i),
        )
        pause_btn.pack(side=tk.LEFT, padx=(0, 6))

        cancel_btn = tk.Button(
            btns,
            text="Cancel",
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
            command=lambda i=item.item_id: self._cancel_item(i),
        )
        cancel_btn.pack(side=tk.LEFT, padx=(0, 6))

        remove_btn = tk.Button(
            btns,
            text="Remove",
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
            command=lambda i=item.item_id: self._remove_item(i),
        )
        remove_btn.pack(side=tk.LEFT)

        meta = tk.Label(
            row,
            text=f"{item.quality} · {item.container.upper()} · {item.save_dir}",
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
            justify="left",
            wraplength=760,
        )
        meta.pack(fill=tk.X, pady=(4, 2))

        status = tk.Label(
            row,
            text=item.status_text,
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.text_dim,
            anchor="w",
            justify="left",
            wraplength=760,
        )
        status.pack(fill=tk.X, pady=(0, 6))

        pbar = ttk.Progressbar(row, orient="horizontal", mode="determinate", maximum=100)
        pbar.pack(fill=tk.X)
        pbar["value"] = 0

        action_row = tk.Frame(row, bg=t.surface)
        action_row.pack(fill=tk.X, pady=(6, 0))
        open_file_btn = tk.Button(
            action_row,
            text="Open file",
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
            command=lambda i=item.item_id: self._open_item_file(i),
        )
        open_file_btn.pack(side=tk.LEFT, padx=(0, 6))
        open_folder_btn = tk.Button(
            action_row,
            text="Open folder",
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
            command=lambda i=item.item_id: self._open_item_folder(i),
        )
        open_folder_btn.pack(side=tk.LEFT)

        item.widgets = {
            "row": row,
            "title": title,
            "status": status,
            "pbar": pbar,
            "pause_btn": pause_btn,
            "cancel_btn": cancel_btn,
            "remove_btn": remove_btn,
            "open_file_btn": open_file_btn,
            "open_folder_btn": open_folder_btn,
        }
        self._refresh_queue_row_state(item)

    def _refresh_queue_row_state(self, item: QueueItem) -> None:
        w = item.widgets
        if not w:
            return
        is_active = self._active_item_id == item.item_id and item.status in {"downloading", "paused"}
        is_queued = item.status == "queued"
        is_done = item.status in {"done", "completed_with_errors"}
        # Pause: only active. Enabled regardless of platform; _toggle_pause handles
        # unsupported platforms (engine.pause() returns False) and disables the button.
        self._set_button_enabled(w["pause_btn"], is_active)
        w["pause_btn"].configure(text="Resume" if (is_active and self._paused) else "Pause")
        # Cancel: only active
        self._set_button_enabled(w["cancel_btn"], is_active)
        # Remove: not active
        self._set_button_enabled(w["remove_btn"], not is_active)
        # Open file/folder: when we have a file (done) or at least folder
        has_file = bool(item.files)
        self._set_button_enabled(w["open_file_btn"], has_file)
        self._set_button_enabled(w["open_folder_btn"], True)
        # Status color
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
        try:
            w["status"].configure(text=item.status_text, fg=color)
        except Exception:
            pass
        # progress bar visibility: keep visible but reset when queued
        try:
            if is_queued:
                w["pbar"]["value"] = 0
        except Exception:
            pass

    def _refresh_all_queue_rows(self) -> None:
        for item in self._items:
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
                item.status_text = "Paused"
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
                item.status_text = "Downloading…"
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
            # No more work.
            if self._stop_all:
                self._set_status("Stopped", "Remaining queued items were left in the queue.")
            else:
                # Keep last status if it was a terminal state; otherwise Ready.
                if any(i.status in {"downloading", "paused"} for i in self._items):
                    return
                # If we have any completed items, summarize.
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
        self._refresh_queue_row_state(item)
        self._refresh_all_queue_rows()
        self._set_button_enabled(self.stop_button, True)
        self._set_view_switch_actions_enabled(False)
        self._set_status("Downloading…", _shorten(item.url, 80))
        self._log(f"Starting download: {item.url}")

        ytdlp_cmd = ytdlp_command()
        if ytdlp_cmd is None:
            # Fail the item without calling the engine.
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
            # Worker thread: enqueue only.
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
                # Engine is not expected to raise, but keep UI consistent.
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
            # Never let polling errors kill the UI loop.
            pass
        finally:
            if not self._destroyed:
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

    def _handle_engine_event(self, item_id: int, event: Event) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        # Only mutate UI for known item.
        if event.type == "progress":
            pct = event.percent
            if pct is None:
                pct_display = ""
            else:
                try:
                    pct_val = max(0.0, min(100.0, float(pct)))
                except Exception:
                    pct_val = 0.0
                pct_display = f"{pct_val:.1f}%"
                try:
                    item.widgets["pbar"]["value"] = pct_val
                except Exception:
                    pass
            parts = ["Downloading"]
            if pct_display:
                parts[0] = f"Downloading {pct_display}"
            if event.speed:
                parts.append(event.speed)
            if event.eta:
                parts.append(f"ETA {event.eta}")
            if event.filename:
                parts.append(_shorten(event.filename, 40))
            item.status = "paused" if self._paused and self._active_item_id == item_id else "downloading"
            item.status_text = " · ".join(parts)
            if item.status == "paused":
                item.status_text = "Paused · " + item.status_text.replace("Downloading", "Download", 1)
            self._refresh_queue_row_state(item)
            # Keep overall status in sync.
            if self._active_item_id == item_id and not self._paused:
                detail = item.status_text
                self._set_status("Downloading…", detail)
            return

        if event.type == "log":
            if event.message:
                self._log(event.message)
            return

        if event.type == "error":
            msg = event.message or "Download error"
            item.errors.append(msg)
            self._log(msg)
            # Do not mark failed here; final result decides.
            return

        if event.type == "file_finished":
            if event.filepath:
                item.files.append(event.filepath)
                name = event.filename or Path(event.filepath).name
                self._log(f"File finished: {name}")
                item.status_text = f"File ready: {_shorten(name, 60)}"
                self._refresh_queue_row_state(item)
            return

        if event.type == "finished":
            # Final result message handled in done handler; log for visibility.
            if event.message:
                self._log(event.message)
            return

    def _handle_worker_error(self, item_id: int, error: str) -> None:
        item = self._item_by_id.get(item_id)
        if not item:
            return
        # Synthesize a failed result-like outcome.
        item.errors.append(error)
        item.status = "failed"
        item.status_text = f"Failed — {_shorten(error, 90)}"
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
            # Still clear active state if it matches.
            if self._active_item_id == item_id:
                self._active_item_id = None
                self._active_engine = None
                self._paused = False
            return

        item.result = result
        # Collect files/errors from result (authoritative).
        try:
            result_files = list(getattr(result, "files", []) or [])
        except Exception:
            result_files = []
        try:
            result_errors = list(getattr(result, "errors", []) or [])
        except Exception:
            result_errors = []

        if result_files:
            item.files = result_files
        for err in result_errors:
            if err and err not in item.errors:
                item.errors.append(err)

        cancelled = any("cancelled" in str(e).lower() for e in item.errors) or (
            getattr(result, "returncode", None) is None and not getattr(result, "ok", False) and item.cancel_event.is_set()
        )

        # Determine outcome strictly from DownloadResult.ok + counts.
        ok = bool(getattr(result, "ok", False))
        succeeded = int(getattr(result, "succeeded", 0) or 0)
        failed = int(getattr(result, "failed", 0) or 0)

        if cancelled and not ok:
            item.status = "cancelled"
            item.status_text = "Cancelled"
            self._set_status("Cancelled", _shorten(item.url, 80), warn=True)
        elif ok:
            item.status = "done"
            if succeeded == 1 and item.files:
                name = Path(item.files[0]).name
                item.status_text = f"Done — { _shorten(name, 70) }"
            else:
                item.status_text = f"Done — {succeeded} file(s) downloaded"
            self._set_status("Done", item.status_text, success=True)
            # Record history per file.
            self._record_history_for_item(item, status="completed")
            # Open after single-file success.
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
            item.status_text = f"Failed — {_shorten(first_err, 90)}"
            self._set_status("Failed", _shorten(first_err, 100), error=True)

        try:
            item.widgets["pbar"]["value"] = 100 if item.status in {"done", "completed_with_errors"} else item.widgets["pbar"]["value"]
        except Exception:
            pass

        # Clear active state.
        was_active = self._active_item_id == item_id
        if was_active:
            self._active_item_id = None
            self._active_engine = None
            self._paused = False
            self._set_button_enabled(self.stop_button, False)
            self._set_view_switch_actions_enabled(True)

        self._refresh_queue_row_state(item)
        self._refresh_all_queue_rows()

        # Auto-start next unless stop_all was requested.
        if was_active and not self._stop_all:
            self._start_next_queued()
        elif was_active and self._stop_all:
            # Leave remaining queued items as queued.
            self._set_status("Stopped", "Current download stopped. Remaining items are still queued.", warn=True)

    def _record_history_for_item(self, item: QueueItem, *, status: str) -> None:
        # Add one history entry per downloaded file.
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
            }
            try:
                add_history(entry)
            except Exception:
                pass
        self._refresh_history_tree()

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    def _build_history_section(self, parent: tk.Misc) -> None:
        t = self.theme
        header = tk.Frame(parent, bg=t.bg)
        header.pack(fill=tk.X, pady=(0, 8))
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

        card = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=10, pady=10)
        card.pack(fill=tk.BOTH, expand=False, pady=(0, 14))

        tree_frame = tk.Frame(card, bg=t.surface)
        tree_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("date", "title", "quality", "status")
        self.history_tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=5)
        self.history_tree.heading("date", text="Date")
        self.history_tree.heading("title", text="Title")
        self.history_tree.heading("quality", text="Quality")
        self.history_tree.heading("status", text="Status")
        self.history_tree.column("date", width=90, anchor="w", stretch=False)
        self.history_tree.column("title", width=320, minwidth=140, anchor="w", stretch=True)
        self.history_tree.column("quality", width=70, anchor="w", stretch=False)
        self.history_tree.column("status", width=130, anchor="w", stretch=False)
        self.history_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.history_tree.yview)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.history_tree.configure(yscrollcommand=tree_scroll.set)
        self.history_tree.bind("<Double-1>", self._on_history_double_click, add="+")

        btn_row = tk.Frame(card, bg=t.surface)
        btn_row.pack(fill=tk.X, pady=(8, 0))
        secondary_button(btn_row, "Open file", self._open_selected_history_file, t).pack(side=tk.LEFT, padx=(0, 8))
        secondary_button(btn_row, "Open folder", self._open_selected_history_folder, t).pack(side=tk.LEFT)

        self.history_message_var = tk.StringVar(value="")
        tk.Label(
            card,
            textvariable=self.history_message_var,
            font=FONT_SMALL,
            bg=t.surface,
            fg=t.danger,
            anchor="w",
            justify="left",
        ).pack(fill=tk.X, pady=(6, 0))

    def _refresh_history_tree(self) -> None:
        if not hasattr(self, "history_tree"):
            return
        try:
            for row in self.history_tree.get_children():
                self.history_tree.delete(row)
        except Exception:
            return
        try:
            items = load_history()
        except Exception:
            items = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            downloaded_at = str(entry.get("downloaded_at", ""))
            date_text = downloaded_at[:10] if downloaded_at else ""
            title = str(entry.get("title", "")) or "(unknown)"
            quality = str(entry.get("quality", ""))
            status = str(entry.get("status", ""))
            filepath = str(entry.get("filepath", ""))
            # iid uses index-like unique value; store filepath in values by lookup map.
            iid = self.history_tree.insert("", tk.END, values=(date_text, title, quality, status))
            # stash filepath on the item via a side map
            if not hasattr(self, "_history_paths"):
                self._history_paths = {}
            self._history_paths[iid] = {"filepath": filepath, "entry": entry}

    def _selected_history_entry(self) -> dict[str, Any] | None:
        try:
            sel = self.history_tree.selection()
        except Exception:
            return None
        if not sel:
            return None
        iid = sel[0]
        data = getattr(self, "_history_paths", {}).get(iid)
        if not data:
            return None
        return data

    def _open_selected_history_file(self) -> None:
        data = self._selected_history_entry()
        if not data:
            self.history_message_var.set("Select a history item first.")
            return
        path = str(data.get("filepath", ""))
        if not path or not os.path.exists(path):
            self.history_message_var.set(f"File no longer exists: {path}")
            return
        self.history_message_var.set("")
        try:
            open_path(path)
        except Exception as exc:
            self.history_message_var.set(f"Could not open file: {exc}")

    def _open_selected_history_folder(self) -> None:
        data = self._selected_history_entry()
        if not data:
            self.history_message_var.set("Select a history item first.")
            return
        path = str(data.get("filepath", ""))
        folder = str(Path(path).parent) if path else ""
        if not folder or not os.path.exists(folder):
            self.history_message_var.set(f"Folder no longer exists: {folder}")
            return
        self.history_message_var.set("")
        try:
            open_path(folder)
        except Exception as exc:
            self.history_message_var.set(f"Could not open folder: {exc}")

    def _on_history_double_click(self, _event: tk.Event | None = None) -> None:
        self._open_selected_history_file()

    def _on_clear_history(self) -> None:
        if not self._clear_history_armed:
            self._clear_history_armed = True
            self.clear_history_btn.configure(text="Click again to confirm", fg=self.theme.danger)
            # Disarm after 3 seconds.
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
        self._history_paths = {}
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
    # Log drawer
    # ------------------------------------------------------------------
    def _build_log_section(self, parent: tk.Misc) -> None:
        t = self.theme
        header = tk.Frame(parent, bg=t.bg)
        header.pack(fill=tk.X, pady=(0, 8))
        section_title(header, "Log", t).pack(side=tk.LEFT)
        self.log_toggle_btn = tk.Button(
            header,
            text="Hide",
            font=FONT_SMALL,
            bg=t.bg,
            fg=t.text_dim,
            activebackground=t.bg,
            activeforeground=t.text,
            relief="flat",
            bd=0,
            padx=4,
            pady=2,
            cursor="hand2",
            command=self._toggle_log,
        )
        self.log_toggle_btn.pack(side=tk.RIGHT)
        self.log_clear_btn = tk.Button(
            header,
            text="Clear",
            font=FONT_SMALL,
            bg=t.bg,
            fg=t.text_dim,
            activebackground=t.bg,
            activeforeground=t.text,
            relief="flat",
            bd=0,
            padx=4,
            pady=2,
            cursor="hand2",
            command=self._clear_log,
        )
        self.log_clear_btn.pack(side=tk.RIGHT, padx=(0, 8))

        self.log_card = tk.Frame(parent, bg=t.surface, highlightthickness=1, highlightbackground=t.border, padx=8, pady=8)
        self.log_card.pack(fill=tk.BOTH, expand=False, pady=(0, 8))
        self.log_text = tk.Text(
            self.log_card,
            height=8,
            font=FONT_MONO,
            bg=t.surface_alt,
            fg=t.text,
            insertbackground=t.text,
            relief="flat",
            bd=0,
            wrap="word",
            state=tk.DISABLED,
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def _toggle_log(self) -> None:
        if self._log_visible:
            try:
                self.log_card.pack_forget()
            except Exception:
                pass
            self._log_visible = False
            self.log_toggle_btn.configure(text="Show")
        else:
            try:
                self.log_card.pack(fill=tk.BOTH, expand=False, pady=(0, 8))
            except Exception:
                pass
            self._log_visible = True
            self.log_toggle_btn.configure(text="Hide")

    def _clear_log(self) -> None:
        try:
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.delete("1.0", tk.END)
            self.log_text.configure(state=tk.DISABLED)
            self._log_line_count = 0
        except Exception:
            pass

    def _log(self, message: str) -> None:
        if not message:
            return
        # Append on UI thread only; this method is called from UI handlers.
        try:
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.insert(tk.END, message.rstrip() + "\n")
            self._log_line_count += 1
            # Trim oldest lines if needed.
            if self._log_line_count > self._log_max_lines:
                extra = self._log_line_count - self._log_max_lines
                # delete first `extra` lines
                self.log_text.delete("1.0", f"{extra + 1}.0")
                self._log_line_count = self._log_max_lines
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)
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
            # On error, show banner to be safe.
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
        # Tkinter fires <Destroy> for child widgets too; only act on self.
        if event is not None and getattr(event, "widget", None) is not self:
            return
        if self._destroyed:
            return
        self._destroyed = True
        # Cancel active download to avoid orphaned process.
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
        # Cancel pending after jobs.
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
