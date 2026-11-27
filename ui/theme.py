from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Dict, Tuple
from PIL import Image


DARK_PALETTE: Dict[str, str] = {
    "name": "dark",
    "bg": "#1e1e2e",
    "surface": "#252638",
    "panel": "#2b2c40",
    "input_bg": "#313244",
    "input_fg": "#cdd6f4",
    "fg": "#cdd6f4",
    "muted": "#9399b2",
    "border": "#45475a",
    "tree_bg": "#232436",
    "tree_fg": "#cdd6f4",
    "tree_sel": "#45475a",
    "tree_head_bg": "#2b2c40",
    "tree_head_fg": "#89b4fa",
    "canvas_bg": "#181825",
    "accent_green": "#2e7d32",
    "accent_red": "#c62828",
    "accent_orange": "#e65100",
    "accent_purple": "#7b1fa2",
    "accent_pink": "#ad1457",
    "accent_blue": "#1565c0",
    "accent_teal": "#00838f",
    "accent_amber": "#f9a825",
    "accent_gray": "#455a64",
    "warn": "#f38ba8",
    "ok": "#a6e3a1",
}

LIGHT_PALETTE: Dict[str, str] = {
    "name": "light",
    "bg": "#f3f4f6",
    "surface": "#ffffff",
    "panel": "#e5e7eb",
    "input_bg": "#ffffff",
    "input_fg": "#111827",
    "fg": "#111827",
    "muted": "#4b5563",
    "border": "#d1d5db",
    "tree_bg": "#ffffff",
    "tree_fg": "#111827",
    "tree_sel": "#bfdbfe",
    "tree_head_bg": "#e5e7eb",
    "tree_head_fg": "#1f2937",
    "canvas_bg": "#e0e0e0",
    "accent_green": "#4CAF50",
    "accent_red": "#e53935",
    "accent_orange": "#FB8C00",
    "accent_purple": "#8E24AA",
    "accent_pink": "#D81B60",
    "accent_blue": "#1E88E5",
    "accent_teal": "#00ACC1",
    "accent_amber": "#FFB300",
    "accent_gray": "#607D8B",
    "warn": "#D32F2F",
    "ok": "#2E7D32",
}


BG_MODES = ("Шахматка", "Тёмный", "Светлый", "Зелёный")


def get_palette(dark: bool = True) -> Dict[str, str]:
    return DARK_PALETTE if dark else LIGHT_PALETTE


def apply_ttk_theme(root: tk.Misc, palette: Dict[str, str]) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(
        "Treeview",
        background=palette["tree_bg"],
        foreground=palette["tree_fg"],
        fieldbackground=palette["tree_bg"],
        rowheight=28,
        font=("Segoe UI", 10),
        borderwidth=0,
    )
    style.map(
        "Treeview",
        background=[("selected", palette["tree_sel"])],
        foreground=[("selected", palette["fg"])],
    )
    style.configure(
        "Treeview.Heading",
        background=palette["tree_head_bg"],
        foreground=palette["tree_head_fg"],
        font=("Segoe UI", 10, "bold"),
        relief="flat",
    )
    style.map("Treeview.Heading", background=[("active", palette["border"])])

    style.configure(
        "TCombobox",
        fieldbackground=palette["input_bg"],
        background=palette["panel"],
        foreground=palette["input_fg"],
        arrowcolor=palette["fg"],
        bordercolor=palette["border"],
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", palette["input_bg"])],
        foreground=[("readonly", palette["input_fg"])],
    )
    style.configure(
        "TProgressbar",
        background=palette["accent_blue"],
        troughcolor=palette["input_bg"],
        bordercolor=palette["border"],
    )
    style.configure(
        "Vertical.TScrollbar",
        background=palette["panel"],
        troughcolor=palette["surface"],
        arrowcolor=palette["fg"],
        bordercolor=palette["border"],
    )


def style_widget_tree(widget: tk.Misc, palette: Dict[str, str]) -> None:
    """Recursively apply background/foreground colors to standard tk widgets."""
    cls = widget.winfo_class()
    try:
        if cls in ("Tk", "Toplevel", "Frame"):
            # Preserve intentionally dark canvas wrappers if flagged
            if not getattr(widget, "_preserve_bg", False):
                widget.configure(bg=palette["bg"])
        elif cls == "Labelframe":
            widget.configure(bg=palette["bg"], fg=palette["fg"])
        elif cls == "Label":
            if not getattr(widget, "_preserve_fg", False):
                widget.configure(bg=palette["bg"], fg=palette["fg"])
            else:
                widget.configure(bg=palette["bg"])
        elif cls == "Checkbutton":
            widget.configure(
                bg=palette["bg"],
                fg=palette["fg"],
                activebackground=palette["bg"],
                activeforeground=palette["fg"],
                selectcolor=palette["input_bg"],
            )
        elif cls == "Entry":
            widget.configure(
                bg=palette["input_bg"],
                fg=palette["input_fg"],
                insertbackground=palette["fg"],
                disabledbackground=palette["panel"],
                disabledforeground=palette["muted"],
                highlightbackground=palette["border"],
                highlightcolor=palette["accent_blue"],
                highlightthickness=1,
                relief=tk.FLAT,
            )
        elif cls == "Scale":
            widget.configure(
                bg=palette["bg"],
                fg=palette["fg"],
                troughcolor=palette["input_bg"],
                highlightthickness=0,
                activebackground=palette["accent_blue"],
            )
    except tk.TclError:
        pass

    for child in widget.winfo_children():
        style_widget_tree(child, palette)


_checker_cache: Dict[Tuple[int, int, int, bool], Image.Image] = {}


def make_checkerboard_image(
    width: int, height: int, tile: int = 12, dark: bool = True
) -> Image.Image:
    """Create (and cache) an RGBA checkerboard background image."""
    w = max(1, int(width))
    h = max(1, int(height))
    key = (w, h, tile, dark)
    cached = _checker_cache.get(key)
    if cached is not None:
        return cached

    c1 = (42, 43, 58, 255) if dark else (225, 225, 225, 255)
    c2 = (56, 58, 76, 255) if dark else (195, 195, 195, 255)

    # Build a 2x2 tile pattern and tile it rapidly
    pat = Image.new("RGBA", (tile * 2, tile * 2), c1)
    block = Image.new("RGBA", (tile, tile), c2)
    pat.paste(block, (tile, 0))
    pat.paste(block, (0, tile))

    img = Image.new("RGBA", (w, h), c1)
    for y in range(0, h, tile * 2):
        for x in range(0, w, tile * 2):
            img.paste(pat, (x, y))

    # Bound cache size so memory stays tiny
    if len(_checker_cache) >= 12:
        old_key = next(iter(_checker_cache))
        old_img = _checker_cache.pop(old_key)
        try:
            old_img.close()
        except Exception:
            pass
    _checker_cache[key] = img
    return img


def composite_on_backdrop(
    fg: Image.Image, bg_mode: str = "Шахматка", dark: bool = True
) -> Image.Image:
    """Composite an RGBA image over the selected backdrop mode."""
    w, h = fg.size
    if bg_mode == "Шахматка":
        base = make_checkerboard_image(w, h, tile=12, dark=dark).copy()
    elif bg_mode == "Тёмный":
        base = Image.new("RGBA", (w, h), (30, 30, 46, 255))
    elif bg_mode == "Светлый":
        base = Image.new("RGBA", (w, h), (240, 240, 240, 255))
    elif bg_mode == "Зелёный":
        base = Image.new("RGBA", (w, h), (0, 177, 64, 255))
    else:
        base = Image.new("RGBA", (w, h), (48, 48, 60, 255))
    base.paste(fg, (0, 0), fg)
    return base
