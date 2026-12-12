"""StreamGet v2.2 entry point (pywebview UI).

Bootstrap: makes sure the pywebview libraries are importable (installing
them into the per-user libs folder on first run via a small Tk installer
window), then launches the HTML UI in a pywebview window backed by
`web_api.Api`. Importing this module has no side effects; `webview` is
only imported inside functions, after the bootstrap.
"""

from __future__ import annotations

import os
import platform
import queue
import sys
import threading
from pathlib import Path

import runtime_imports  # noqa: F401  (force-bundle stdlib for runtime-loaded pywebview stack)
import deps
from app_paths import APP_NAME, APP_VERSION, ensure_desktop_shortcut, load_config

try:  # backend contract (lands with the v2.3 backend upgrade)
    from app_paths import libs_dir
except ImportError:  # pragma: no cover - pre-upgrade fallback

    def libs_dir() -> Path:
        from app_paths import app_data_dir

        result = app_data_dir() / "libs"
        result.mkdir(parents=True, exist_ok=True)
        return result


def _ensure_libs_on_path() -> None:
    try:
        libs = Path(libs_dir())
    except Exception:
        return
    try:
        text = str(libs)
        if libs.exists() and text not in sys.path:
            sys.path.insert(0, text)
    except Exception:
        pass


def _import_webview():
    _ensure_libs_on_path()
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import webview

    return webview


def _run_bootstrap() -> bool:
    """Tk installer window for the pywebview libraries. Returns success."""
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception as exc:
        print(
            "StreamGet: pywebview is not installed yet, and Tkinter is unavailable "
            f"for the setup window ({exc}).\n"
            "Install the interface libraries manually, e.g.:\n"
            "  pip install pywebview\n"
            "or install python3-tk and run StreamGet again so the setup window can download them for you.",
            file=sys.stderr,
        )
        return False

    state: dict = {"ok": False, "cancel": threading.Event(), "running": False}
    ui_queue: queue.Queue = queue.Queue()

    root = tk.Tk()
    root.title("StreamGet Setup")
    root.geometry("540x400")
    root.minsize(460, 340)
    try:
        icon = Path(__file__).resolve().parent / "logo.png"
        if icon.exists():
            root.iconphoto(True, tk.PhotoImage(file=str(icon)))
    except Exception:
        pass

    tk.Label(root, text="StreamGet Setup", font=("TkDefaultFont", 14, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
    tk.Label(
        root,
        text="Installing the StreamGet interface (pywebview)…\nThis downloads a few libraries into your user folder and needs an internet connection.",
        justify="left",
    ).pack(anchor="w", padx=16, pady=(0, 10))

    progress = ttk.Progressbar(root, orient="horizontal", mode="determinate", maximum=100)
    progress.pack(fill=tk.X, padx=16, pady=(0, 10))

    log_text = tk.Text(root, height=9, wrap="word", state="disabled")
    log_text.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 10))

    error_label = tk.Label(root, text="", fg="#c0392b", justify="left", anchor="w")
    error_label.pack(fill=tk.X, padx=16, pady=(0, 6))

    buttons = tk.Frame(root)
    buttons.pack(fill=tk.X, padx=16, pady=(0, 14))
    cancel_btn = tk.Button(buttons, text="Cancel", command=lambda: state["cancel"].set())
    cancel_btn.pack(side=tk.LEFT)
    retry_btn = tk.Button(buttons, text="Retry", state="disabled")
    retry_btn.pack(side=tk.RIGHT, padx=(8, 0))
    close_btn = tk.Button(buttons, text="Close", command=root.destroy)
    close_btn.pack(side=tk.RIGHT)

    progress_indeterminate = {"active": False}

    def append_log(message: str) -> None:
        try:
            log_text.configure(state="normal")
            try:
                log_text.insert(tk.END, message.rstrip() + "\n")
                # Cap the bootstrap log at ~300 lines.
                try:
                    count = int(log_text.index("end-1c").split(".")[0])
                except Exception:
                    count = 0
                if count > 300:
                    log_text.delete("1.0", f"{count - 300 + 1}.0")
                log_text.see(tk.END)
            finally:
                log_text.configure(state="disabled")
        except Exception:
            pass

    def set_progress(percent, message: str) -> None:
        append_log(message)
        try:
            if percent is None:
                if not progress_indeterminate["active"]:
                    progress.configure(mode="indeterminate")
                    progress.start(12)
                    progress_indeterminate["active"] = True
            else:
                if progress_indeterminate["active"]:
                    progress.stop()
                    progress_indeterminate["active"] = False
                progress.configure(mode="determinate", maximum=100, value=max(0, min(100, int(percent))))
        except Exception:
            pass

    def worker() -> None:
        cancel = state["cancel"]

        def cb(percent, msg) -> None:
            ui_queue.put(("progress", percent, msg))

        try:
            installer = getattr(deps, "install_webview_stack", None)
            if not callable(installer):
                raise RuntimeError("The pywebview installer is not available in this build.")
            installer(cb, cancel.is_set)
            if cancel.is_set():
                raise RuntimeError("Install cancelled.")
            if os.name == "nt":
                checker = getattr(deps, "check_webview2", None)
                runtime_installer = getattr(deps, "install_webview2_runtime", None)
                if callable(checker) and checker() is False and callable(runtime_installer):
                    cb(None, "Installing Microsoft Edge WebView2 Runtime…")
                    runtime_installer(cb, cancel.is_set)
        except Exception as exc:
            ui_queue.put(("error", str(exc) or "Install failed."))
        else:
            ui_queue.put(("done", ""))

    def start_worker() -> None:
        if state["running"]:
            return
        state["running"] = True
        state["cancel"] = threading.Event()
        try:
            error_label.configure(text="")
        except Exception:
            pass
        try:
            retry_btn.configure(state="disabled")
        except Exception:
            pass
        threading.Thread(target=worker, daemon=True).start()
        try:
            root.after(50, poll_queue)
        except Exception:
            pass

    def poll_queue() -> None:
        try:
            while True:
                try:
                    kind, payload = ui_queue.get_nowait()
                except queue.Empty:
                    break
                if kind == "progress":
                    percent, message = payload
                    if message:
                        set_progress(percent, str(message))
                elif kind == "done":
                    state["ok"] = True
                    state["running"] = False
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                elif kind == "error":
                    state["running"] = False
                    if progress_indeterminate["active"]:
                        try:
                            progress.stop()
                            progress_indeterminate["active"] = False
                        except Exception:
                            pass
                    try:
                        error_label.configure(text=str(payload))
                    except Exception:
                        pass
                    append_log(str(payload))
                    try:
                        retry_btn.configure(state="normal")
                    except Exception:
                        pass
                    return
        except Exception:
            pass
        if state["running"]:
            try:
                root.after(50, poll_queue)
            except Exception:
                pass

    retry_btn.configure(command=start_worker)
    append_log("Checking interface libraries…")
    start_worker()
    try:
        root.mainloop()
    except Exception:
        return False
    return bool(state["ok"])


def _webui_index_path() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent
    nested = root / "webui" / "index.html"
    if nested.exists():
        return nested
    # PyInstaller --add-data "webui:." (CI uses "webui;.") flattens the folder
    # contents to the bundle root, so index.html sits beside app.js/styles.css
    # in _MEIPASS rather than under webui/. Fall back to that frozen layout;
    # otherwise report the canonical nested path (missing-asset diagnostic).
    if base:
        flattened = root / "index.html"
        if flattened.exists():
            return flattened
    return nested


def launch() -> int:
    _ensure_libs_on_path()
    try:
        webview = _import_webview()
    except ImportError:
        if not _run_bootstrap():
            return 1
        try:
            webview = _import_webview()
        except ImportError as exc:
            print(
                f"StreamGet: pywebview could not be imported after setup ({exc}).\n"
                "Try running StreamGet again, or install it manually with: pip install pywebview",
                file=sys.stderr,
            )
            return 1

    from web_api import Api

    config = load_config()
    theme_setting = str(config.get("theme", "system") or "system").lower()
    background = "#eef3f8" if theme_setting == "light" else "#0a141f"

    api = Api()
    api.start_requirements_watcher()
    try:
        install_result = api.auto_install_if_needed()
        if install_result and not install_result.get("skipped"):
            api._log(f"Auto-install: {install_result}")
    except Exception as exc:
        try:
            api._log(f"Auto-install failed: {exc}")
        except Exception:
            print(f"Auto-install failed: {exc}", file=sys.stderr)
    try:
        api.start_dep_check()
    except Exception:
        pass

    index_path = _webui_index_path()
    if not index_path.exists():
        error_html = f"""<html><body style="font-family: sans-serif; padding: 24px;">
        <h2>StreamGet could not find its interface files</h2>
        <p>Expected: <code>{index_path}</code></p>
        <p>Reinstall StreamGet, or report this message including the path above.</p>
        </body></html>"""
        window = webview.create_window("StreamGet", html=error_html, width=720, height=320)
        api.set_window(window)
        webview.start()
        return 1
    # local path (not file URI) so pywebview serves webui/ over its internal HTTP server; relative css/js load reliably on WebView2
    window = webview.create_window(
        "StreamGet",
        url=str(index_path),
        js_api=api,
        width=1180,
        height=760,
        min_size=(920, 600),
        background_color=background,
    )
    api.set_window(window)
    webview.start()
    return 0


def _run_self_test(result_path: Path | None = None) -> int:
    """Probe stdlib modules the frozen app must ship for runtime-loaded libs.

    Writes JSON to *result_path* (default: ./selftest-result.json). Returns 0 on
    success, 1 if any module failed to import. Does NOT require a display/Tk/webview.
    """
    import importlib
    import json as _json

    failed: list[str] = []
    for name in runtime_imports.MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:
            failed.append(f"{name}: {exc}")

    index_path = _webui_index_path()
    webui_ok = index_path.is_file()
    if not webui_ok:
        failed.append(f"webui asset missing: {index_path}")

    # Informational only: webview may be unavailable in a thin/frozen build without
    # the managed libs folder present; that is not a self-test failure.
    webview_present = False
    try:
        _ensure_libs_on_path()
        importlib.import_module("webview")
        webview_present = True
    except Exception:
        webview_present = False

    payload = {
        "ok": not failed,
        "failed": failed,
        "webview_present": webview_present,
        "webui_index": webui_ok,
        "modules_checked": len(runtime_imports.MODULES),
    }
    out = result_path or (Path.cwd() / "selftest-result.json")
    try:
        out.write_text(_json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    # Also print a short summary for CI logs.
    status = "OK" if not failed else "FAILED"
    print(f"SELFTEST {status}: {len(runtime_imports.MODULES)} modules checked, {len(failed)} failed, webview_present={webview_present}, webui_index={webui_ok}")
    for item in failed:
        print(f"  - {item}")
    return 0 if not failed else 1


def _doctor_webview_line() -> str:
    """Report whether pywebview can be imported (never raises)."""
    try:
        webview = _import_webview()
    except Exception as exc:
        return f"Webview: not importable: {exc}"
    version = None
    try:
        import importlib.metadata as _metadata

        version = _metadata.version("pywebview")
    except Exception:
        version = None
    detail = version or getattr(webview, "__file__", None) or "unknown version"
    return f"Webview: ok ({detail})"


def _doctor_gi_line() -> str:
    """Report whether the GTK introspection bindings (gi) can be imported."""
    try:
        import gi  # type: ignore
    except Exception as exc:
        return f"gi (GTK): not importable: {exc}"
    version = getattr(gi, "__version__", None) or "unknown version"
    return f"gi (GTK): ok ({version})"


def _doctor_tool_line(
    label: str,
    display: str | None,
    cmd: list[str] | None,
    extra_args: list[str],
) -> str:
    """Format one external-tool line: found with version, not found, or unverified."""
    if not display:
        return f"{label}: not found"
    version = None
    if cmd:
        try:
            version = deps._run_version(list(cmd) + list(extra_args))
        except Exception:
            version = None
    if version:
        return f"{label}: {display} {version}"
    return f"{label}: unverified ({display} exists but could not be run)"


def _run_doctor() -> int:
    """Print a plain-text diagnostic report; always returns 0.

    A missing optional tool must never make the diagnostic fail: each probe is
    guarded individually. Only an unexpected error while building the report
    prints a message and returns 1. Needs no display, Tk or webview.
    """
    try:
        try:
            frozen = bool(deps.is_frozen())
        except Exception:
            frozen = bool(getattr(sys, "frozen", False))

        print(f"{APP_NAME} doctor (v{APP_VERSION})")
        print(f"OS: {platform.system()} {platform.release()} ({platform.platform()})")
        print(f"Architecture: {platform.machine()}")
        print(f"Python: {platform.python_version()} ({platform.python_implementation()}), {sys.executable}")
        print(f"Frozen: {'yes' if frozen else 'no'}")
        print(_doctor_webview_line())
        if sys.platform.startswith("linux"):
            print(_doctor_gi_line())

        try:
            ytdlp_cmd = deps.ytdlp_command()
        except Exception:
            ytdlp_cmd = None
        print(
            _doctor_tool_line(
                "yt-dlp",
                " ".join(str(part) for part in ytdlp_cmd) if ytdlp_cmd else None,
                ytdlp_cmd,
                ["--version"],
            )
        )

        try:
            ffmpeg_path = deps.find_ffmpeg()
        except Exception:
            ffmpeg_path = None
        print(
            _doctor_tool_line(
                "ffmpeg",
                str(ffmpeg_path) if ffmpeg_path else None,
                [str(ffmpeg_path)] if ffmpeg_path else None,
                ["-version"],
            )
        )

        try:
            js_value = deps.find_js_runtime()
        except Exception:
            js_value = None
        js_cmd = None
        if js_value:
            # Split on the first ":" only, so Windows drive letters stay intact.
            _js_name, _sep, js_path = str(js_value).partition(":")
            js_cmd = [js_path] if js_path else None
        print(
            _doctor_tool_line(
                "JavaScript runtime",
                str(js_value) if js_value else None,
                js_cmd,
                ["--version"],
            )
        )
    except Exception as exc:
        print(f"doctor failed: {exc}", file=sys.stderr)
        return 1
    return 0


def _handle_uninstall() -> int:
    if not sys.platform.startswith("win"):
        print("Uninstall is only available on Windows.", file=sys.stderr)
        return 1
    try:
        import ctypes

        MB_YESNO = 0x04
        MB_ICONQUESTION = 0x20
        IDYES = 6
        answer = ctypes.windll.user32.MessageBoxW(
            None,
            "Uninstall StreamGet and remove it from the apps list?",
            "StreamGet",
            MB_YESNO | MB_ICONQUESTION,
        )
        if answer != IDYES:
            return 0
        from web_api import Api

        result = Api().uninstall_from_apps()
        if not result.get("ok"):
            ctypes.windll.user32.MessageBoxW(
                None,
                f"Could not remove StreamGet:\n{result.get('error', 'Unknown error')}",
                "StreamGet",
                0x10,  # MB_ICONERROR
            )
            return 1
        ctypes.windll.user32.MessageBoxW(
            None,
            "StreamGet has been removed.",
            "StreamGet",
            0x40,  # MB_ICONINFORMATION
        )
        return 0
    except Exception as exc:
        print(f"Uninstall failed: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    if "--uninstall" in sys.argv:
        sys.exit(_handle_uninstall())
    if "--self-test" in sys.argv:
        sys.exit(_run_self_test())
    if "--doctor" in sys.argv:
        sys.exit(_run_doctor())
    try:
        ensure_desktop_shortcut()
    except Exception:
        pass
    code = launch()
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
