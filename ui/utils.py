from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, Optional, Tuple

from ui.theme import style_widget_tree


def fit_window(
    win: tk.Misc,
    parent: Optional[tk.Misc],
    target_w: int,
    target_h: int,
    center_on_screen: bool = False,
) -> Tuple[int, int]:
    """Clamp window size to screen work area and center without negative coordinates."""
    win.update_idletasks()
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()

    w = min(target_w, max(640, screen_w - 60))
    h = min(target_h, max(500, screen_h - 100))

    if center_on_screen or parent is None or win is parent:
        x = max(0, (screen_w - w) // 2)
        y = max(0, (screen_h - h) // 2 - 20)
    else:
        parent.update_idletasks()
        x = parent.winfo_x() + (parent.winfo_width() - w) // 2
        y = parent.winfo_y() + (parent.winfo_height() - h) // 2
        x = max(0, min(x, max(0, screen_w - w)))
        y = max(0, min(y, max(0, screen_h - h - 40)))

    win.geometry(f"{w}x{h}+{x}+{y}")
    return w, h


def run_with_progress(
    parent: tk.Misc,
    title: str,
    worker_fn: Callable[[Callable[[int, int, str], None], threading.Event], Any],
    on_success: Callable[[Any], None],
    on_error: Optional[Callable[[Exception], None]] = None,
    cancellable: bool = True,
    palette: Optional[Dict[str, str]] = None,
) -> None:
    """Run a heavy task in a background thread with a modal progress dialog."""
    dlg = tk.Toplevel(parent)
    dlg.title(title)
    dlg.transient(parent)
    dlg.resizable(False, False)
    fit_window(dlg, parent, 440, 150)
    dlg.grab_set()

    cancel_event = threading.Event()
    msg_queue: queue.Queue[tuple] = queue.Queue()

    status_var = tk.StringVar(value="Подготовка...")
    tk.Label(
        dlg, textvariable=status_var, font=("Segoe UI", 10), anchor=tk.W, wraplength=400
    ).pack(fill=tk.X, padx=20, pady=(16, 8))

    pbar = ttk.Progressbar(dlg, orient=tk.HORIZONTAL, length=400, mode="determinate")
    pbar.pack(padx=20, pady=(0, 12))

    def request_cancel() -> None:
        if cancellable:
            cancel_event.set()
            status_var.set("Отмена операции...")

    if cancellable:
        btn_bg = palette["accent_gray"] if palette else "#607D8B"
        tk.Button(
            dlg, text="Отмена", command=request_cancel, bg=btn_bg, fg="white", padx=14, pady=3
        ).pack(pady=(0, 10))
        dlg.protocol("WM_DELETE_WINDOW", request_cancel)
    else:
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)

    if palette:
        style_widget_tree(dlg, palette)

    def progress_cb(done: int, total: int, text: str) -> None:
        msg_queue.put(("progress", done, total, text))

    def target() -> None:
        try:
            result = worker_fn(progress_cb, cancel_event)
            msg_queue.put(("done", result))
        except InterruptedError:
            msg_queue.put(("cancelled", None))
        except Exception as exc:
            msg_queue.put(("error", exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()

    def close_modal() -> None:
        try:
            dlg.grab_release()
        except tk.TclError:
            pass
        if dlg.winfo_exists():
            dlg.destroy()

    def poll() -> None:
        finished = False
        try:
            while True:
                item = msg_queue.get_nowait()
                kind = item[0]
                if kind == "progress":
                    _, done, total, text = item
                    status_var.set(text)
                    pbar["maximum"] = max(1, total)
                    pbar["value"] = min(done, max(1, total))
                elif kind == "done":
                    finished = True
                    close_modal()
                    on_success(item[1])
                    return
                elif kind == "cancelled":
                    finished = True
                    close_modal()
                    messagebox.showinfo("Отменено", "Операция была отменена.", parent=parent)
                    return
                elif kind == "error":
                    finished = True
                    close_modal()
                    err = item[1]
                    if on_error:
                        on_error(err)
                    else:
                        messagebox.showerror("Ошибка", str(err), parent=parent)
                    return
        except queue.Empty:
            pass

        if not finished and dlg.winfo_exists():
            dlg.after(35, poll)

    dlg.after(35, poll)
