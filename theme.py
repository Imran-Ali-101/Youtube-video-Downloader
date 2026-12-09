"""Shared theme tokens and small widget helpers for StreamGet v2.1.

Importing this module has no side effects and never creates a Tk window.
"""

from __future__ import annotations

import os
import platform
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    surface: str
    surface_alt: str
    border: str
    text: str
    text_dim: str
    accent: str
    accent_hover: str
    on_accent: str
    success: str
    warning: str
    danger: str


LIGHT_THEME = Theme(name="light", bg="#f4f6fb", surface="#ffffff", surface_alt="#e9eef7", border="#d3dae6", text="#141a26", text_dim="#5b6b82", accent="#2456e6", accent_hover="#1c43b4", on_accent="#ffffff", success="#178a4c", warning="#b25e09", danger="#d13438")
DARK_THEME = Theme(name="dark", bg="#10131a", surface="#181d29", surface_alt="#212838", border="#2d3648", text="#e8edf6", text_dim="#93a1b8", accent="#5b84ff", accent_hover="#7aa0ff", on_accent="#ffffff", success="#3fb96f", warning="#e79a3c", danger="#ff6b6f")

FONT_FAMILY: str = "Segoe UI" if platform.system() == "Windows" else "DejaVu Sans"

FONT_TITLE = (FONT_FAMILY, 22, "bold")
FONT_HEADING = (FONT_FAMILY, 12, "bold")
FONT_BODY = (FONT_FAMILY, 11)
FONT_BODY_BOLD = (FONT_FAMILY, 11, "bold")
FONT_SMALL = (FONT_FAMILY, 10)
FONT_SMALL_BOLD = (FONT_FAMILY, 10, "bold")
FONT_MONO = ("Consolas" if platform.system() == "Windows" else "DejaVu Sans Mono", 9)


def resolve_theme(setting: str) -> Theme:
    """Resolve ``"light"`` / ``"dark"`` / ``"system"`` (or anything else) to a Theme.

    Explicit ``"dark"`` and ``"light"`` settings win. For system mode the
    ``STREAMGET_THEME`` environment variable wins next, then the Windows
    personalization setting, then the light theme as the fallback.
    """
    normalized = (setting or "").strip().lower() if isinstance(setting, str) else ""
    if normalized == "dark":
        return DARK_THEME
    if normalized == "light":
        return LIGHT_THEME

    env_setting = os.environ.get("STREAMGET_THEME", "").strip().lower()
    if env_setting == "dark":
        return DARK_THEME
    if env_setting == "light":
        return LIGHT_THEME

    if platform.system() == "Windows":
        try:
            import winreg

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return DARK_THEME if int(value) == 0 else LIGHT_THEME
        except Exception:
            pass

    return LIGHT_THEME


def apply_theme(root, theme: Theme) -> None:
    """Apply *theme* to *root* and to the shared ttk styles."""
    try:
        root.configure(bg=theme.bg)
    except Exception:
        pass

    try:
        style = ttk.Style(root)
    except Exception:
        try:
            style = ttk.Style()
        except Exception:
            return

    try:
        style.theme_use("clam")
    except Exception:
        pass

    def _configure(style_name: str, **kwargs) -> None:
        try:
            style.configure(style_name, **kwargs)
        except Exception:
            pass

    _configure("TFrame", background=theme.bg)
    _configure("Card.TFrame", background=theme.surface)
    _configure("TLabel", background=theme.bg, foreground=theme.text, font=FONT_BODY)
    _configure("Dim.TLabel", background=theme.bg, foreground=theme.text_dim, font=FONT_SMALL)
    _configure("Surface.TLabel", background=theme.surface, foreground=theme.text, font=FONT_BODY)
    _configure("Title.TLabel", background=theme.bg, foreground=theme.text, font=FONT_TITLE)
    _configure(
        "TButton",
        background=theme.surface_alt,
        foreground=theme.text,
        font=FONT_BODY,
        bordercolor=theme.border,
    )
    _configure(
        "Accent.TButton",
        background=theme.accent,
        foreground=theme.on_accent,
        font=FONT_BODY_BOLD,
        bordercolor=theme.accent,
    )
    _configure(
        "Ghost.TButton",
        background=theme.surface_alt,
        foreground=theme.text_dim,
        font=FONT_BODY,
        bordercolor=theme.border,
    )
    _configure(
        "Danger.TButton",
        background=theme.surface_alt,
        foreground=theme.danger,
        font=FONT_BODY,
        bordercolor=theme.border,
    )
    _configure(
        "TEntry",
        fieldbackground=theme.surface_alt,
        foreground=theme.text,
        insertcolor=theme.accent,
        bordercolor=theme.border,
    )
    _configure(
        "TCombobox",
        fieldbackground=theme.surface_alt,
        foreground=theme.text,
        insertcolor=theme.accent,
        bordercolor=theme.border,
    )
    _configure(
        "Horizontal.TProgressbar",
        troughcolor=theme.surface_alt,
        background=theme.accent,
        bordercolor=theme.border,
    )
    _configure(
        "Treeview",
        background=theme.surface,
        fieldbackground=theme.surface,
        foreground=theme.text,
        rowheight=30,
        bordercolor=theme.border,
        font=FONT_BODY,
    )
    _configure(
        "Treeview.Heading",
        background=theme.surface_alt,
        foreground=theme.text_dim,
        font=FONT_SMALL_BOLD,
        bordercolor=theme.border,
    )
    _configure(
        "TScrollbar",
        troughcolor=theme.bg,
        background=theme.surface_alt,
        arrowcolor=theme.text_dim,
        bordercolor=theme.bg,
    )

    # Active / disabled feedback. Guarded so a style engine that lacks one
    # of these states cannot break the rest of the theme application.
    def _map(style_name: str, **kwargs) -> None:
        try:
            style.map(style_name, **kwargs)
        except Exception:
            pass

    _map(
        "Accent.TButton",
        background=[("active", theme.accent_hover), ("disabled", theme.surface_alt)],
        foreground=[("active", theme.on_accent), ("disabled", theme.text_dim)],
    )
    _map(
        "TButton",
        background=[("active", theme.border)],
        foreground=[("active", theme.text), ("disabled", theme.text_dim)],
    )
    _map(
        "Ghost.TButton",
        background=[("active", theme.border)],
        foreground=[("active", theme.text), ("disabled", theme.text_dim)],
    )
    _map(
        "Danger.TButton",
        background=[("active", theme.border)],
        foreground=[("active", theme.danger), ("disabled", theme.text_dim)],
    )
    _map(
        "Treeview",
        background=[("selected", theme.accent)],
        foreground=[("selected", theme.on_accent)],
    )


def card(parent, theme: Theme, padx=16, pady=14, **kw) -> tk.Frame:
    """Return a surface-coloured frame bordered with the theme border.

    The caller packs or grids the returned frame.
    """
    options = {
        "bg": theme.surface,
        "highlightbackground": theme.border,
        "highlightthickness": 1,
        "padx": padx,
        "pady": pady,
    }
    options.update(kw)
    return tk.Frame(parent, **options)


def section_title(parent, text, theme: Theme) -> tk.Label:
    """Return a heading label for a section on the page background."""
    return tk.Label(
        parent,
        text=text,
        font=FONT_HEADING,
        fg=theme.text,
        bg=theme.bg,
        anchor="w",
        justify="left",
    )


def primary_button(parent, text, command, theme: Theme) -> tk.Button:
    """Return a flat accent button. The caller packs or grids it."""
    return tk.Button(
        parent,
        text=text,
        command=command,
        font=FONT_BODY_BOLD,
        bg=theme.accent,
        fg=theme.on_accent,
        activebackground=theme.accent_hover,
        activeforeground=theme.on_accent,
        disabledforeground=theme.text_dim,
        bd=0,
        relief="flat",
        highlightthickness=0,
        highlightbackground=theme.accent,
        cursor="hand2",
        padx=14,
        pady=8,
    )


def secondary_button(parent, text, command, theme: Theme) -> tk.Button:
    """Return a flat secondary button. The caller packs or grids it."""
    return tk.Button(
        parent,
        text=text,
        command=command,
        font=FONT_BODY,
        bg=theme.surface_alt,
        fg=theme.text_dim,
        activebackground=theme.border,
        activeforeground=theme.text,
        disabledforeground=theme.text_dim,
        bd=0,
        relief="flat",
        highlightthickness=0,
        highlightbackground=theme.border,
        cursor="hand2",
        padx=14,
        pady=8,
    )


def danger_button(parent, text, command, theme: Theme) -> tk.Button:
    """Return a flat danger-coloured button. The caller packs or grids it."""
    return tk.Button(
        parent,
        text=text,
        command=command,
        font=FONT_BODY,
        bg=theme.surface_alt,
        fg=theme.danger,
        activebackground=theme.border,
        activeforeground=theme.danger,
        disabledforeground=theme.text_dim,
        bd=0,
        relief="flat",
        highlightthickness=0,
        highlightbackground=theme.border,
        cursor="hand2",
        padx=14,
        pady=8,
    )

def styled_dropdown(parent, theme: Theme, values: list[str], textvariable, width: int = 12, on_select=None):
    """Entry(display, readonly-style) + '▾' button opening a tk.Menu of values.
    Returns the container frame. Selecting a menu item sets textvariable and calls on_select() if given.
    Styling: container bg=theme.surface_alt; entry bg=theme.surface_alt fg=theme.text insertbackground=theme.accent relief=flat highlightbackground=theme.border highlightthickness=1 font=FONT_BODY; button bg=theme.surface_alt fg=theme.text_dim text='▾' flat relief, cursor hand2, activebackground=theme.border.
    Menu styling best-effort: tearoff=0, bg=theme.surface, fg=theme.text, activebackground=theme.accent, activeforeground=theme.on_accent.
    The entry must be non-editable by typing (state='readonly' is fine — note readonlybackground must equal theme.surface_alt so it stays dark).
    """
    container = tk.Frame(parent, bg=theme.surface_alt, highlightthickness=0, bd=0)

    entry = tk.Entry(
        container,
        textvariable=textvariable,
        width=width,
        font=FONT_BODY,
        bg=theme.surface_alt,
        fg=theme.text,
        disabledforeground=theme.text,
        insertbackground=theme.accent,
        relief="flat",
        highlightthickness=1,
        highlightbackground=theme.border,
        highlightcolor=theme.accent,
        readonlybackground=theme.surface_alt,
        state="readonly",
        justify="left",
    )
    entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=6)

    menu = tk.Menu(container, tearoff=0)
    try:
        menu.configure(
            bg=theme.surface,
            fg=theme.text,
            activebackground=theme.accent,
            activeforeground=theme.on_accent,
            bd=1,
            relief="solid",
        )
    except Exception:
        pass

    def _choose(value: str) -> None:
        try:
            textvariable.set(value)
        except Exception:
            pass
        if on_select is not None:
            try:
                on_select()
            except Exception:
                pass

    for value in values:
        try:
            menu.add_command(label=str(value), command=lambda v=str(value): _choose(v))
        except Exception:
            pass

    def _open_menu(_event=None):
        try:
            container.update_idletasks()
            x = button.winfo_rootx()
            y = button.winfo_rooty() + button.winfo_height()
            try:
                menu.tk_popup(x, y)
            finally:
                try:
                    menu.grab_release()
                except Exception:
                    pass
        except Exception:
            try:
                x = container.winfo_rootx()
                y = container.winfo_rooty() + container.winfo_height()
                menu.tk_popup(x, y)
                try:
                    menu.grab_release()
                except Exception:
                    pass
            except Exception:
                pass
        return "break"

    button = tk.Button(
        container,
        text="▾",
        font=FONT_BODY,
        bg=theme.surface_alt,
        fg=theme.text_dim,
        activebackground=theme.border,
        activeforeground=theme.text,
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=theme.border,
        cursor="hand2",
        padx=8,
        pady=4,
        command=_open_menu,
        takefocus=False,
    )
    button.pack(side=tk.LEFT, fill=tk.Y)

    try:
        entry.bind("<Button-1>", _open_menu, add="+")
        entry.bind("<space>", _open_menu, add="+")
        entry.bind("<Down>", _open_menu, add="+")
    except Exception:
        pass

    return container

