"""StreamGet v2.2 entry point.

Thin launcher: builds the main window, which hosts the first-run setup
wizard as its "setup" page. Importing this module has no side effects.
"""

from __future__ import annotations

import os
import sys
import tkinter as tk
from pathlib import Path

from app_paths import APP_VERSION, load_config, update_config
from main_window import MainView
from theme import apply_theme, resolve_theme


def _asset_path(name: str) -> Path:
    """Return path to a bundled asset, working in dev and frozen builds."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / name
    return Path(__file__).resolve().parent / name


def _apply_window_icon(root: tk.Tk) -> None:
    """Best-effort window icon; never raises."""
    try:
        if sys.platform.startswith("win"):
            ico = _asset_path("logo.ico")
            if ico.exists():
                root.iconbitmap(str(ico))
                return
    except Exception:
        pass
    try:
        png = _asset_path("logo.png")
        if png.exists():
            img = tk.PhotoImage(file=str(png))
            root.iconphoto(True, img)
            # Keep a reference so the image is not garbage-collected.
            root._icon_photo = img  # type: ignore[attr-defined]
    except Exception:
        pass


def main() -> None:
    config = load_config()
    root = tk.Tk()
    root.title("StreamGet")
    _apply_window_icon(root)

    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    width = min(880, int(screen_w * 0.92))
    height = min(700, int(screen_h * 0.90))
    x = max((screen_w - width) // 2, 0)
    y = max((screen_h - height) // 2, 0)
    root.geometry(f"{width}x{height}+{x}+{y}")
    root.minsize(680, 560)
    root.resizable(True, True)

    container = tk.Frame(root)
    container.pack(fill=tk.BOTH, expand=True)

    state = {
        "config": config,
        "theme_setting": config.get("theme", "system"),
        "theme": resolve_theme(config.get("theme", "system")),
        "page": "download" if config.get("onboarded") else "setup",
    }

    def _clear_container() -> None:
        for child in container.winfo_children():
            child.destroy()

    def toggle_theme() -> None:
        new_setting = "light" if state["theme"].name == "dark" else "dark"
        state["theme_setting"] = new_setting
        state["config"] = update_config(theme=new_setting)
        state["theme"] = resolve_theme(new_setting)
        apply_theme(root, state["theme"])
        # Rebuild the main view so all widgets pick up the new theme,
        # preserving the current page.
        show_main()

    def show_main() -> None:
        state["config"] = load_config()
        state["theme_setting"] = state["config"].get("theme", "system")
        state["theme"] = resolve_theme(state["theme_setting"])
        apply_theme(root, state["theme"])
        _clear_container()
        view = MainView(
            container,
            theme=state["theme"],
            config=state["config"],
            on_toggle_theme=toggle_theme,
            initial_page=state["page"],
            on_page_change=lambda p: state.__setitem__("page", p),
        )
        view.pack(fill=tk.BOTH, expand=True)

    apply_theme(root, state["theme"])
    show_main()

    root.mainloop()


if __name__ == "__main__":
    main()
