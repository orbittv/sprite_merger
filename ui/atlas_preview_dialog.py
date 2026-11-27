from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, Optional
from PIL import Image, ImageTk

from core.models import PackResult
from ui.theme import BG_MODES, composite_on_backdrop, style_widget_tree
from ui.utils import fit_window


_RESAMPLE_BILINEAR = (
    Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
)
_RESAMPLE_NEAREST = (
    Image.Resampling.NEAREST if hasattr(Image, "Resampling") else Image.NEAREST
)


class AtlasPreviewDialog:
    """Interactive zoomable preview of the packed sprite atlas with clipping highlights."""

    def __init__(
        self,
        parent: tk.Misc,
        pack_result: PackResult,
        palette: Dict[str, str],
        on_save_click: Optional[Callable[[PackResult], None]] = None,
    ) -> None:
        self.parent = parent
        self.pack_result = pack_result
        self.palette = palette
        self.on_save_click = on_save_click
        self.photo_ref: Optional[ImageTk.PhotoImage] = None

        self.dlg = tk.Toplevel(parent)
        self.dlg.title("Предпросмотр итогового атласа")
        self.dlg.transient(parent)
        self.win_w, self.win_h = fit_window(self.dlg, parent, 1280, 880)
        self.dlg.grab_set()
        self.dlg.protocol("WM_DELETE_WINDOW", self.close)

        # Calculate initial fit zoom
        aw, ah = pack_result.image.size
        avail_w = max(400, self.win_w - 80)
        avail_h = max(300, self.win_h - 170)
        fit_z = min(1.0, avail_w / max(1, aw), avail_h / max(1, ah))
        self.zoom = max(0.05, round(fit_z, 2))

        self.bg_mode_var = tk.StringVar(value="Шахматка")
        self.show_grid_var = tk.BooleanVar(value=True)
        self.show_numbers_var = tk.BooleanVar(value=True)
        self.show_clips_var = tk.BooleanVar(value=True)

        self._build_ui()
        style_widget_tree(self.dlg, self.palette)
        self._render()

    def _build_ui(self) -> None:
        p = self.palette
        r = self.pack_result
        aw, ah = r.image.size
        ram_mb = (aw * ah * 4) / (1024 * 1024)

        top = tk.Frame(self.dlg, pady=8, padx=14)
        top.pack(fill=tk.X)

        stats = (
            f"Атлас: {aw}x{ah} px (~{ram_mb:.1f} МБ) | "
            f"Ячейка: {r.frame_width}x{r.frame_height} | "
            f"Сетка: {r.grid_cols}x{r.grid_rows} | "
            f"Кадров: {len(r.placements)}"
        )
        if r.clipped_count > 0:
            stats += f" | ⚠ Обрезано: {r.clipped_count}"
        if r.dropped_count > 0:
            stats += f" | ⚠ Не влезло: {r.dropped_count}"

        lbl_stats = tk.Label(top, text=stats, font=("Segoe UI", 10, "bold"))
        lbl_stats._preserve_fg = True  # type: ignore[attr-defined]
        lbl_stats.configure(fg=p["warn"] if (r.clipped_count or r.dropped_count) else p["ok"])
        lbl_stats.pack(side=tk.LEFT)

        # Controls bar
        ctrl = tk.Frame(self.dlg, pady=4, padx=14)
        ctrl.pack(fill=tk.X)

        tk.Button(ctrl, text="−", width=3, command=lambda: self._adjust_zoom(0.8), bg=p["accent_gray"], fg="white").pack(side=tk.LEFT, padx=2)
        self.zoom_lbl = tk.Label(ctrl, text=f"{int(self.zoom * 100)}%", width=6, font=("Segoe UI", 9, "bold"))
        self.zoom_lbl.pack(side=tk.LEFT, padx=2)
        tk.Button(ctrl, text="+", width=3, command=lambda: self._adjust_zoom(1.25), bg=p["accent_gray"], fg="white").pack(side=tk.LEFT, padx=2)
        tk.Button(ctrl, text="100%", command=lambda: self._set_zoom(1.0), bg=p["accent_gray"], fg="white", padx=6).pack(side=tk.LEFT, padx=4)
        tk.Button(ctrl, text="Вместить", command=self._fit_zoom, bg=p["accent_gray"], fg="white", padx=6).pack(side=tk.LEFT, padx=4)

        tk.Label(ctrl, text="Фон:", font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(14, 4))
        bg_cb = ttk.Combobox(ctrl, textvariable=self.bg_mode_var, values=list(BG_MODES), state="readonly", width=11)
        bg_cb.pack(side=tk.LEFT, padx=(0, 12))
        bg_cb.bind("<<ComboboxSelected>>", lambda _e: self._render())

        tk.Checkbutton(ctrl, text="Сетка", variable=self.show_grid_var, command=self._render).pack(side=tk.LEFT, padx=4)
        tk.Checkbutton(ctrl, text="Номера", variable=self.show_numbers_var, command=self._render).pack(side=tk.LEFT, padx=4)
        tk.Checkbutton(ctrl, text="Подсветка обрезки (красный)", variable=self.show_clips_var, command=self._render).pack(side=tk.LEFT, padx=4)

        if self.on_save_click is not None:
            tk.Button(
                ctrl,
                text="💾 Сохранить этот атлас...",
                command=self._handle_save,
                bg=p["accent_blue"],
                fg="white",
                font=("Segoe UI", 10, "bold"),
                padx=14,
                pady=4,
            ).pack(side=tk.RIGHT)

        # Scrollable canvas
        wrap = tk.Frame(self.dlg, padx=14, pady=8)
        wrap.pack(fill=tk.BOTH, expand=True)

        h_scroll = tk.Scrollbar(wrap, orient=tk.HORIZONTAL)
        h_scroll.pack(side=tk.BOTTOM, fill=tk.X)
        v_scroll = tk.Scrollbar(wrap, orient=tk.VERTICAL)
        v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.canvas = tk.Canvas(
            wrap,
            xscrollcommand=h_scroll.set,
            yscrollcommand=v_scroll.set,
            bg=p["canvas_bg"],
            highlightthickness=0,
        )
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        h_scroll.config(command=self.canvas.xview)
        v_scroll.config(command=self.canvas.yview)
        self.canvas.bind("<MouseWheel>", self._on_wheel)

    def _on_wheel(self, event: tk.Event) -> None:
        if event.state & 0x4:  # Ctrl + Wheel -> zoom
            self._adjust_zoom(1.15 if event.delta > 0 else 0.87)
        elif event.state & 0x1:
            self.canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")
        else:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _adjust_zoom(self, factor: float) -> None:
        self._set_zoom(self.zoom * factor)

    def _set_zoom(self, new_zoom: float) -> None:
        self.zoom = max(0.05, min(4.0, new_zoom))
        self.zoom_lbl.config(text=f"{int(round(self.zoom * 100))}%")
        self._render()

    def _fit_zoom(self) -> None:
        aw, ah = self.pack_result.image.size
        cw = max(200, self.canvas.winfo_width() - 20)
        ch = max(200, self.canvas.winfo_height() - 20)
        self._set_zoom(min(1.0, cw / max(1, aw), ch / max(1, ah)))

    def _render(self) -> None:
        r = self.pack_result
        aw, ah = r.image.size
        disp_w = max(1, round(aw * self.zoom))
        disp_h = max(1, round(ah * self.zoom))

        resample = _RESAMPLE_NEAREST if self.zoom >= 1.5 else _RESAMPLE_BILINEAR
        scaled = r.image if (disp_w == aw and disp_h == ah) else r.image.resize((disp_w, disp_h), resample)
        composed = composite_on_backdrop(
            scaled, bg_mode=self.bg_mode_var.get(), dark=(self.palette["name"] == "dark")
        )
        photo = ImageTk.PhotoImage(composed)

        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=photo, anchor=tk.NW)
        self.photo_ref = photo
        self.canvas.image = photo

        cell_w = r.frame_width * self.zoom
        cell_h = r.frame_height * self.zoom

        if self.show_grid_var.get():
            grid_w = r.grid_cols * cell_w
            grid_h = r.grid_rows * cell_h
            for col in range(r.grid_cols + 1):
                x = col * cell_w
                self.canvas.create_line(x, 0, x, grid_h, fill="#00bcd4", dash=(2, 2))
            for row in range(r.grid_rows + 1):
                y = row * cell_h
                self.canvas.create_line(0, y, grid_w, y, fill="#00bcd4", dash=(2, 2))

        if self.show_clips_var.get() and r.clipped_cells:
            for g_row, g_col in set(r.clipped_cells):
                x0 = g_col * cell_w
                y0 = g_row * cell_h
                x1 = x0 + cell_w
                y1 = y0 + cell_h
                self.canvas.create_rectangle(
                    x0 + 1, y0 + 1, x1 - 1, y1 - 1, outline="#ff1744", width=3
                )
                self.canvas.create_line(x0, y0, x1, y1, fill="#ff1744", width=1, dash=(4, 4))

        if self.show_numbers_var.get() and cell_w >= 26 and cell_h >= 20:
            for idx, p in enumerate(r.placements, start=1):
                x0 = p.x * self.zoom + 4
                y0 = p.y * self.zoom + 3
                color = "#ff5252" if p.clipped else "#ffeb3b"
                self.canvas.create_text(
                    x0, y0, text=f"{idx}", fill=color, font=("Segoe UI", 8, "bold"), anchor=tk.NW
                )

        self.canvas.config(scrollregion=(0, 0, disp_w, disp_h))

    def _handle_save(self) -> None:
        cb = self.on_save_click
        res = self.pack_result
        # Hand ownership of res.image to caller instead of closing it on close()
        self.pack_result = None  # type: ignore[assignment]
        self.close()
        if cb:
            cb(res)

    def close(self) -> None:
        self.photo_ref = None
        if hasattr(self, "canvas"):
            self.canvas.image = None
        if self.pack_result is not None:
            try:
                self.pack_result.image.close()
            except Exception:
                pass
        try:
            self.dlg.grab_release()
        except tk.TclError:
            pass
        if self.dlg.winfo_exists():
            self.dlg.destroy()
