from __future__ import annotations

import math
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Dict, List, Optional
from PIL import Image, ImageTk

from core.image_cache import SpriteImageCache
from core.image_processor import compute_safe_margin, extract_frame, get_alpha_bbox, scale_frame
from core.models import ExportConfig, SpriteEntry
from ui.theme import BG_MODES, composite_on_backdrop, get_palette, style_widget_tree
from ui.utils import fit_window


class ScaleMatcherDialog:
    """Visual scale matcher with Onion Skinning, Guide Auto-Fit, Live Playback, and persistent guides."""

    HIT_RADIUS = 8

    def __init__(
        self,
        parent: tk.Misc,
        sprites: List[SpriteEntry],
        target_index: int,
        cache: SpriteImageCache,
        export_config: ExportConfig,
        on_save_scale: Callable[[int, float], None],
        palette: Optional[Dict[str, str]] = None,
    ) -> None:
        self.parent = parent
        self.sprites = sprites
        self.target_index = target_index
        self.ref_index = 0 if target_index != 0 else 1
        self.cache = cache
        self.export_config = export_config
        self.on_save_scale = on_save_scale
        self.palette = palette or get_palette(dark=True)

        self.tgt_sprite = sprites[target_index]
        self.ref_sprite = sprites[self.ref_index]

        try:
            self.ref_img_full = self.cache.get(self.ref_sprite.path)
            self.tgt_img_full = self.cache.get(self.tgt_sprite.path)
        except Exception as exc:
            messagebox.showerror(
                "Ошибка загрузки", f"Не удалось загрузить спрайты:\n{exc}", parent=parent
            )
            return

        self.dlg = tk.Toplevel(parent)
        self.dlg.title("Ручная подгонка scale (Pro)")
        self.dlg.transient(parent)
        self.win_w, self.win_h = fit_window(self.dlg, parent, 1340, 960)
        self.dlg.grab_set()
        self.dlg.protocol("WM_DELETE_WINDOW", self.close)

        self.cv_w = max(360, min(610, (self.win_w - 80) // 2))
        self.cv_h = max(400, min(780, self.win_h - 235))

        self.ref_frame = 0
        self.tgt_frame = 0
        self.current_scale = float(self.tgt_sprite.scale)
        self.photo_ref: Optional[ImageTk.PhotoImage] = None
        self.photo_tgt: Optional[ImageTk.PhotoImage] = None
        self.photo_bg_ref: Optional[ImageTk.PhotoImage] = None
        self.photo_bg_tgt: Optional[ImageTk.PhotoImage] = None
        self.ref_rendered_canvas: Optional[Image.Image] = None
        self.hq_job: Optional[str] = None
        self.play_job: Optional[str] = None
        self.playing = False
        self.syncing_vars = False
        self.active_guide: Optional[str] = None
        self.entry_trace_id: Optional[str] = None

        self.ref_base_frame: Optional[Image.Image] = None
        self.tgt_base_frame: Optional[Image.Image] = None
        self._refresh_ref_base()
        self._refresh_tgt_base()

        self._build_ui()
        style_widget_tree(self.dlg, self.palette)
        self._bind_shortcuts()
        self._render_ref()
        self._render_tgt(resample=self.export_config.resample)

    def _refresh_ref_base(self) -> None:
        self.ref_base_frame = extract_frame(
            self.ref_img_full,
            self.ref_sprite,
            self.ref_frame,
            scale_override=1.0,
            resample=self.export_config.resample,
            alpha_threshold=self.export_config.alpha_threshold,
            clean_alpha_noise=self.export_config.clean_alpha_noise,
        )

    def _refresh_tgt_base(self) -> None:
        self.tgt_base_frame = extract_frame(
            self.tgt_img_full,
            self.tgt_sprite,
            self.tgt_frame,
            scale_override=1.0,
            resample=self.export_config.resample,
            alpha_threshold=self.export_config.alpha_threshold,
            clean_alpha_noise=self.export_config.clean_alpha_noise,
        )

    def _build_ui(self) -> None:
        p = self.palette

        # Row 0: Tools bar (Onion Skinning, Guide Auto-Fit, Playback, Backdrop)
        tools_bar = tk.Frame(self.dlg, pady=6, padx=20)
        tools_bar.pack(fill=tk.X)

        self.onion_var = tk.BooleanVar(value=False)
        self.onion_alpha_var = tk.IntVar(value=45)
        self.unlock_h4_var = tk.BooleanVar(value=False)
        self.bg_mode_var = tk.StringVar(value="Тёмный")

        tk.Checkbutton(
            tools_bar,
            text="👻 Наложить эталон поверх (Onion Skin)",
            variable=self.onion_var,
            command=lambda: self._render_tgt(resample=self.export_config.resample),
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Label(tools_bar, text="Прозр.%:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Scale(
            tools_bar,
            variable=self.onion_alpha_var,
            from_=10,
            to=90,
            orient=tk.HORIZONTAL,
            length=100,
            showvalue=True,
            command=lambda _v: self._render_tgt(resample=self.export_config.resample)
            if self.onion_var.get()
            else None,
        ).pack(side=tk.LEFT, padx=(2, 14))

        tk.Checkbutton(
            tools_bar,
            text="🔓 Разбл. линию 4",
            variable=self.unlock_h4_var,
            command=self._on_toggle_unlock_h4,
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            tools_bar,
            text="📐 Подогнать по линиям",
            command=self.auto_fit_by_guides,
            bg=p["accent_teal"],
            fg="white",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=2,
        ).pack(side=tk.LEFT, padx=(0, 14))

        self.btn_play = tk.Button(
            tools_bar,
            text="▶ Play",
            command=self.toggle_play,
            bg=p["accent_green"],
            fg="white",
            font=("Segoe UI", 9, "bold"),
            width=8,
        )
        self.btn_play.pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(tools_bar, text="Фон:", font=("Segoe UI", 9)).pack(side=tk.RIGHT, padx=(6, 0))
        bg_cb = ttk.Combobox(
            tools_bar, textvariable=self.bg_mode_var, values=list(BG_MODES), state="readonly", width=10
        )
        bg_cb.pack(side=tk.RIGHT)
        bg_cb.bind("<<ComboboxSelected>>", lambda _e: self._rerender_both())

        # Row 1: Frame Navigation bar
        top_frame = tk.Frame(self.dlg)
        top_frame.pack(fill=tk.X, padx=20, pady=(2, 0))

        ref_top = tk.Frame(top_frame, width=self.cv_w, height=34)
        ref_top.pack_propagate(False)
        ref_top.pack(side=tk.LEFT, padx=10, expand=True)

        tgt_top = tk.Frame(top_frame, width=self.cv_w, height=34)
        tgt_top.pack_propagate(False)
        tgt_top.pack(side=tk.RIGHT, padx=10, expand=True)

        ref_choices = [f"{i + 1}. {s.display_name}" for i, s in enumerate(self.sprites)]
        self.ref_combo_var = tk.StringVar(value=ref_choices[self.ref_index])
        ref_combo = ttk.Combobox(
            ref_top, textvariable=self.ref_combo_var, values=ref_choices, state="readonly", width=18
        )
        ref_combo.pack(side=tk.LEFT, padx=(0, 6))
        ref_combo.bind("<<ComboboxSelected>>", self._on_ref_selected)

        tk.Button(
            ref_top, text="◀", font=("Segoe UI", 12), bg=p["accent_gray"], fg="white", command=lambda: self._change_ref_frame(-1)
        ).pack(side=tk.LEFT, expand=True, anchor=tk.E, padx=6)
        tk.Button(
            ref_top, text="▶", font=("Segoe UI", 12), bg=p["accent_gray"], fg="white", command=lambda: self._change_ref_frame(1)
        ).pack(side=tk.RIGHT, expand=True, anchor=tk.W, padx=6)

        tk.Button(
            tgt_top, text="◀", font=("Segoe UI", 12), bg=p["accent_gray"], fg="white", command=lambda: self._change_tgt_frame(-1)
        ).pack(side=tk.LEFT, expand=True, anchor=tk.E, padx=6)
        tk.Button(
            tgt_top, text="▶", font=("Segoe UI", 12), bg=p["accent_gray"], fg="white", command=lambda: self._change_tgt_frame(1)
        ).pack(side=tk.RIGHT, expand=True, anchor=tk.W, padx=6)

        # Canvases
        canvas_frame = tk.Frame(self.dlg, bg="#181825")
        canvas_frame._preserve_bg = True  # type: ignore[attr-defined]
        canvas_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=4)

        self.cv_ref = tk.Canvas(
            canvas_frame, width=self.cv_w, height=self.cv_h, bg="#252638", relief=tk.SUNKEN, bd=2, highlightthickness=0
        )
        self.cv_ref.pack(side=tk.LEFT, padx=8, pady=6, expand=True)

        self.cv_tgt = tk.Canvas(
            canvas_frame, width=self.cv_w, height=self.cv_h, bg="#252638", relief=tk.SUNKEN, bd=2, highlightthickness=0
        )
        self.cv_tgt.pack(side=tk.RIGHT, padx=8, pady=6, expand=True)

        self._draw_static_overlays(self.cv_ref)
        self._draw_static_overlays(self.cv_tgt)
        self._init_guides()

        # Bottom Scale Controls + Fine-Tune Buttons
        bottom_frame = tk.Frame(self.dlg, pady=10, padx=20)
        bottom_frame.pack(fill=tk.X)

        tk.Label(bottom_frame, text="Scale:", font=("Segoe UI", 11, "bold")).pack(
            side=tk.LEFT, padx=(6, 8)
        )

        init_scale = self.current_scale
        slider_min = min(0.1, round(init_scale * 0.5, 2)) if init_scale > 0 else 0.1
        slider_max = max(3.0, math.ceil(init_scale + 0.5))

        self.slider_var = tk.DoubleVar(value=init_scale)
        self.entry_var = tk.StringVar(value=f"{init_scale:.3f}".rstrip("0").rstrip("."))
        self.entry_trace_id = self.entry_var.trace_add("write", self._on_entry_write)

        slider_len = max(240, min(620, self.win_w - 640))
        self.scale_slider = tk.Scale(
            bottom_frame,
            variable=self.slider_var,
            from_=slider_min,
            to=slider_max,
            resolution=0.01,
            orient=tk.HORIZONTAL,
            length=slider_len,
            command=self._on_slider_move,
            showvalue=False,
        )
        self.scale_slider.pack(side=tk.LEFT)

        tk.Entry(
            bottom_frame, textvariable=self.entry_var, width=8, font=("Segoe UI", 11)
        ).pack(side=tk.LEFT, padx=(10, 8))

        # Fine-tune nudge buttons
        for delta, lbl in ((-0.01, "-0.01"), (-0.001, "-.001"), (0.001, "+.001"), (0.01, "+0.01")):
            tk.Button(
                bottom_frame,
                text=lbl,
                font=("Segoe UI", 8, "bold"),
                bg=p["accent_gray"],
                fg="white",
                width=5,
                command=lambda d=delta: self._nudge_scale(d),
            ).pack(side=tk.LEFT, padx=2)

        tk.Button(
            bottom_frame,
            text="💾 Сохранить",
            command=self.save_scale,
            bg=p["accent_blue"],
            fg="white",
            font=("Segoe UI", 11, "bold"),
            padx=20,
            pady=6,
        ).pack(side=tk.RIGHT, padx=(10, 4))

    def _bind_shortcuts(self) -> None:
        def safe(fn):
            def handler(event):
                if isinstance(event.widget, tk.Entry):
                    return
                fn()
                return "break"
            return handler

        self.dlg.bind("<Left>", safe(lambda: self._change_tgt_frame(-1)))
        self.dlg.bind("<Right>", safe(lambda: self._change_tgt_frame(1)))
        self.dlg.bind("<Up>", safe(lambda: self._nudge_scale(0.005)))
        self.dlg.bind("<Down>", safe(lambda: self._nudge_scale(-0.005)))
        self.dlg.bind("<space>", safe(self.toggle_play))
        self.dlg.bind("<Escape>", lambda _e: self.close())

    def _nudge_scale(self, delta: float) -> None:
        new_s = max(0.01, round(self.current_scale + delta, 4))
        self._apply_scale_value(new_s)

    def _apply_scale_value(self, new_s: float) -> None:
        self.current_scale = new_s
        self.syncing_vars = True
        if new_s > float(self.scale_slider.cget("to")):
            self.scale_slider.config(to=math.ceil(new_s + 0.5))
        if new_s < float(self.scale_slider.cget("from")):
            self.scale_slider.config(from_=max(0.01, new_s))
        self.slider_var.set(new_s)
        self.entry_var.set(f"{new_s:.4f}".rstrip("0").rstrip("."))
        self.syncing_vars = False
        self._render_tgt(resample=self.export_config.resample)

    def _on_toggle_unlock_h4(self) -> None:
        unlocked = self.unlock_h4_var.get()
        color = "#FF4081" if unlocked else "#80D8FF"
        for c in (self.cv_ref, self.cv_tgt):
            items = self.guide_items[c]
            c.itemconfig(items["line_h4"], fill=color)
            c.itemconfig(items["lbl_h4"], fill=color)
        if not unlocked:
            h4_raw = self.guides["h3"] + (self.guides["h2"] - self.guides["h1"])
            self.guides["h4"] = max(0, min(self.cv_h, h4_raw))
            self._update_guides()

    def auto_fit_by_guides(self) -> None:
        """Compute exact scale from ratio dist(h1,h2) [reference] / dist(h3,h4) [target]."""
        ref_span = abs(self.guides["h2"] - self.guides["h1"])
        tgt_span = abs(self.guides["h4"] - self.guides["h3"])
        if not self.unlock_h4_var.get():
            messagebox.showinfo(
                "Подсказка: Автоподгонка по линиям",
                "1. Включите галочку «🔓 Разбл. линию 4».\n"
                "2. Поставьте линии 1–2 по эталонной части тела (например, голове эталона).\n"
                "3. Поставьте линии 3–4 по той же части тела у правого персонажа.\n"
                "4. Нажмите «📐 Подогнать по линиям» — масштаб вычислится автоматически!",
                parent=self.dlg,
            )
            return
        if ref_span < 3 or tgt_span < 3:
            messagebox.showwarning(
                "Внимание",
                "Расстояние между линиями 1–2 и 3–4 должно быть не меньше 3 px.",
                parent=self.dlg,
            )
            return
        ratio = ref_span / tgt_span
        new_scale = round(self.current_scale * ratio, 4)
        self._apply_scale_value(new_scale)

    def _draw_static_overlays(self, canvas: tk.Canvas) -> None:
        for i in range(0, self.cv_w, 10):
            canvas.create_line(i, 0, i, self.cv_h, fill="#4a4a4a", dash=(1, 3), tags="grid")
        for i in range(0, self.cv_h, 10):
            canvas.create_line(0, i, self.cv_w, i, fill="#4a4a4a", dash=(1, 3), tags="grid")

        for i in range(50, self.cv_w, 50):
            canvas.create_line(i, 0, i, 15, fill="#aaa", width=2, tags="ruler")
            canvas.create_text(i, 22, text=str(i), fill="#ccc", font=("Arial", 8), tags="ruler")
        for i in range(50, self.cv_h, 50):
            canvas.create_line(0, i, 15, i, fill="#aaa", width=2, tags="ruler")
            canvas.create_text(25, i, text=str(i), fill="#ccc", font=("Arial", 8), tags="ruler")

        floor_margin = compute_safe_margin(self.cv_h, self.export_config.bottom_margin)
        floor_y = self.cv_h - floor_margin
        canvas.create_line(0, floor_y, self.cv_w, floor_y, fill="#00ff00", dash=(4, 4), tags="floor")

        cx = self.cv_w // 2
        cy = self.cv_h // 2
        canvas.create_line(cx, 0, cx, self.cv_h, fill="red", dash=(4, 4), tags="center")
        canvas.create_line(0, cy, self.cv_w, cy, fill="red", dash=(4, 4), tags="center")

    def _init_guides(self) -> None:
        self.guides = {
            "h1": int(self.cv_h * 0.25),
            "h2": int(self.cv_h * 0.375),
            "h3": int(self.cv_h * 0.50),
            "h4": int(self.cv_h * 0.625),
            "v1": int(self.cv_w * 0.33),
            "v2": int(self.cv_w * 0.67),
        }
        self.guide_items: Dict[tk.Canvas, Dict[str, int]] = {self.cv_ref: {}, self.cv_tgt: {}}

        for c in (self.cv_ref, self.cv_tgt):
            items = self.guide_items[c]
            for key in ("h1", "h2", "h3", "h4"):
                y = self.guides[key]
                color = "#00BFFF" if key != "h4" else "#80D8FF"
                items[f"line_{key}"] = c.create_line(0, y, self.cv_w, y, fill=color, width=2, tags="guide")
                items[f"lbl_{key}"] = c.create_text(
                    25, y - 10, text=key[1], fill=color, font=("Arial", 10, "bold"), tags="guide"
                )
            for key in ("v1", "v2"):
                x = self.guides[key]
                items[f"line_{key}"] = c.create_line(x, 0, x, self.cv_h, fill="#00BFFF", width=2, tags="guide")
                items[f"lbl_{key}"] = c.create_text(
                    x - 10, 25, text=key[1], fill="#00BFFF", font=("Arial", 10, "bold"), tags="guide"
                )
            for tag in ("dist1_w", "dist1_h", "dist2_w", "dist2_h"):
                items[tag] = c.create_text(
                    0, 0, text="", fill="#FF9800", font=("Arial", 10, "bold"), anchor=tk.NW, tags="guide"
                )

            c.bind("<Motion>", lambda e, can=c: self._on_canvas_motion(e, can))
            c.bind("<ButtonPress-1>", lambda e, can=c: self._on_guide_press(e, can))
            c.bind("<B1-Motion>", self._on_guide_drag)
            c.bind("<ButtonRelease-1>", lambda e, can=c: self._on_guide_release(e, can))

        self._update_guides()

    def _update_guides(self) -> None:
        g = self.guides
        dist_h1_h2 = abs(g["h2"] - g["h1"])
        dist_h3_h4 = abs(g["h4"] - g["h3"])
        dist_v1_v2 = abs(g["v2"] - g["v1"])
        tl_x = min(g["v1"], g["v2"])
        tl_y1 = min(g["h1"], g["h2"])
        tl_y2 = min(g["h3"], g["h4"])

        for c in (self.cv_ref, self.cv_tgt):
            items = self.guide_items[c]
            for key in ("h1", "h2", "h3", "h4"):
                y = g[key]
                c.coords(items[f"line_{key}"], 0, y, self.cv_w, y)
                c.coords(items[f"lbl_{key}"], 25, max(10, y - 10))
            for key in ("v1", "v2"):
                x = g[key]
                c.coords(items[f"line_{key}"], x, 0, x, self.cv_h)
                c.coords(items[f"lbl_{key}"], max(10, x - 10), 25)

            c.coords(items["dist1_w"], tl_x + 5, tl_y1 + 5)
            c.itemconfig(items["dist1_w"], text=f"↔ {int(dist_v1_v2)}px")
            c.coords(items["dist1_h"], tl_x + 5, tl_y1 + 20)
            c.itemconfig(items["dist1_h"], text=f"↕ {int(dist_h1_h2)}px")

            c.coords(items["dist2_w"], tl_x + 5, tl_y2 + 5)
            c.itemconfig(items["dist2_w"], text=f"↔ {int(dist_v1_v2)}px")
            c.coords(items["dist2_h"], tl_x + 5, tl_y2 + 20)
            c.itemconfig(items["dist2_h"], text=f"↕ {int(dist_h3_h4)}px")
            c.tag_raise("guide")

    def _find_guide_at(self, x: int, y: int) -> Optional[str]:
        h_keys = ("h1", "h2", "h3", "h4") if self.unlock_h4_var.get() else ("h1", "h2", "h3")
        best_key = None
        best_dist = self.HIT_RADIUS + 1
        for key in h_keys:
            d = abs(y - self.guides[key])
            if d < best_dist:
                best_dist = d
                best_key = key
        for key in ("v1", "v2"):
            d = abs(x - self.guides[key])
            if d < best_dist:
                best_dist = d
                best_key = key
        return best_key

    def _on_canvas_motion(self, event: tk.Event, canvas: tk.Canvas) -> None:
        if self.active_guide:
            return
        key = self._find_guide_at(event.x, event.y)
        if key is None:
            canvas.config(cursor="")
        elif key.startswith("h"):
            canvas.config(cursor="sb_v_double_arrow")
        else:
            canvas.config(cursor="sb_h_double_arrow")

    def _on_guide_press(self, event: tk.Event, canvas: tk.Canvas) -> None:
        key = self._find_guide_at(event.x, event.y)
        if key:
            self.active_guide = key
            canvas.config(
                cursor="sb_v_double_arrow" if key.startswith("h") else "sb_h_double_arrow"
            )

    def _on_guide_drag(self, event: tk.Event) -> None:
        key = self.active_guide
        if not key:
            return
        if key == "h4" and not self.unlock_h4_var.get():
            return
        if key.startswith("h"):
            self.guides[key] = max(0, min(self.cv_h, event.y))
            if not self.unlock_h4_var.get():
                h4_raw = self.guides["h3"] + (self.guides["h2"] - self.guides["h1"])
                self.guides["h4"] = max(0, min(self.cv_h, h4_raw))
        elif key.startswith("v"):
            self.guides[key] = max(0, min(self.cv_w, event.x))
        self._update_guides()

    def _on_guide_release(self, event: tk.Event, canvas: tk.Canvas) -> None:
        self.active_guide = None
        self._on_canvas_motion(event, canvas)

    def _on_ref_selected(self, event: tk.Event) -> None:
        idx = event.widget.current()
        if idx < 0 or idx >= len(self.sprites):
            return
        self.ref_index = idx
        self.ref_sprite = self.sprites[idx]
        self.ref_frame = 0
        try:
            self.ref_img_full = self.cache.get(self.ref_sprite.path)
            self._refresh_ref_base()
            self._rerender_both()
        except Exception as exc:
            messagebox.showerror("Ошибка", f"Не удалось загрузить эталон:\n{exc}", parent=self.dlg)

    def _change_ref_frame(self, delta: int) -> None:
        total = max(1, self.ref_sprite.total_grid_frames)
        self.ref_frame = (self.ref_frame + delta) % total
        self._refresh_ref_base()
        self._render_ref()
        if self.onion_var.get():
            self._render_tgt(resample=self.export_config.resample)

    def _change_tgt_frame(self, delta: int) -> None:
        total = max(1, self.tgt_sprite.total_grid_frames)
        self.tgt_frame = (self.tgt_frame + delta) % total
        self._refresh_tgt_base()
        self._render_tgt(resample=self.export_config.resample)

    def toggle_play(self) -> None:
        if self.playing:
            self._stop_play()
        else:
            self.playing = True
            self.btn_play.config(text="⏸ Pause", bg=self.palette["accent_orange"])
            self._tick_play()

    def _stop_play(self) -> None:
        self.playing = False
        if self.play_job is not None:
            try:
                self.dlg.after_cancel(self.play_job)
            except tk.TclError:
                pass
            self.play_job = None
        if hasattr(self, "btn_play") and self.dlg.winfo_exists():
            self.btn_play.config(text="▶ Play", bg=self.palette["accent_green"])

    def _tick_play(self) -> None:
        if not self.playing or not self.dlg.winfo_exists():
            return
        ref_indices = self.ref_sprite.effective_frame_indices()
        tgt_indices = self.tgt_sprite.effective_frame_indices()
        if ref_indices:
            pos = ref_indices.index(self.ref_frame) if self.ref_frame in ref_indices else -1
            self.ref_frame = ref_indices[(pos + 1) % len(ref_indices)]
            self._refresh_ref_base()
        if tgt_indices:
            pos = tgt_indices.index(self.tgt_frame) if self.tgt_frame in tgt_indices else -1
            self.tgt_frame = tgt_indices[(pos + 1) % len(tgt_indices)]
            self._refresh_tgt_base()

        self._render_ref()
        self._render_tgt(resample=self.export_config.resample)
        fps = max(1.0, self.tgt_sprite.fps)
        self.play_job = self.dlg.after(max(20, int(round(1000.0 / fps))), self._tick_play)

    def _compose_aligned_layer(
        self, base_frame: Optional[Image.Image], entry: SpriteEntry, scale: float, resample: str
    ) -> Optional[Image.Image]:
        if base_frame is None or scale <= 0:
            return None
        frame_img = scale_frame(base_frame, scale, resample=resample)
        bbox = get_alpha_bbox(frame_img, alpha_threshold=self.export_config.alpha_threshold)
        if not bbox:
            return None

        floor_margin = compute_safe_margin(self.cv_h, self.export_config.bottom_margin)
        bbox_w = bbox[2] - bbox[0]
        pos_x = self.cv_w // 2 - bbox_w // 2 - bbox[0] + entry.offset_x
        pos_y = (self.cv_h - floor_margin) - bbox[3] + entry.offset_y

        layer = Image.new("RGBA", (self.cv_w, self.cv_h), (0, 0, 0, 0))
        layer.paste(frame_img, (pos_x, pos_y), frame_img)
        return layer

    def _rerender_both(self) -> None:
        self._render_ref()
        self._render_tgt(resample=self.export_config.resample)

    def _render_ref(self) -> None:
        layer = self._compose_aligned_layer(
            self.ref_base_frame, self.ref_sprite, self.ref_sprite.scale, self.export_config.resample
        )
        self.ref_rendered_canvas = layer
        self._paint_canvas(
            self.cv_ref,
            layer,
            is_ref=True,
            label_text=f"Эталон ({self.ref_sprite.display_name}): кадр {self.ref_frame + 1} (Scale: {self.ref_sprite.scale:.3f})",
        )

    def _render_tgt(self, resample: str = "lanczos") -> None:
        layer = self._compose_aligned_layer(
            self.tgt_base_frame, self.tgt_sprite, self.current_scale, resample
        )
        if layer is not None and self.onion_var.get() and self.ref_rendered_canvas is not None:
            opacity = max(0.05, min(0.95, self.onion_alpha_var.get() / 100.0))
            ghost = self.ref_rendered_canvas.copy()
            g_alpha = ghost.getchannel("A").point(lambda a: int(a * opacity))
            ghost.putalpha(g_alpha)
            combined = layer.copy()
            combined.alpha_composite(ghost)
            layer = combined

        self._paint_canvas(
            self.cv_tgt,
            layer,
            is_ref=False,
            label_text=f"Настраиваемый ({self.tgt_sprite.display_name}): кадр {self.tgt_frame + 1} (Scale: {self.current_scale:.3f})",
        )

    def _paint_backdrop(self, canvas: tk.Canvas, is_ref: bool) -> None:
        canvas.delete("backdrop")
        bg_mode = self.bg_mode_var.get()
        is_dark = self.palette["name"] == "dark"
        empty = Image.new("RGBA", (self.cv_w, self.cv_h), (0, 0, 0, 0))
        bg_img = composite_on_backdrop(empty, bg_mode=bg_mode, dark=is_dark)
        photo_bg = ImageTk.PhotoImage(bg_img)
        if is_ref:
            self.photo_bg_ref = photo_bg
        else:
            self.photo_bg_tgt = photo_bg
        canvas.create_image(0, 0, image=photo_bg, anchor=tk.NW, tags="backdrop")
        canvas.tag_lower("backdrop")

    def _paint_canvas(
        self, canvas: tk.Canvas, layer: Optional[Image.Image], is_ref: bool, label_text: str
    ) -> None:
        self._paint_backdrop(canvas, is_ref=is_ref)
        canvas.delete("sprite")
        tag_label = "ref_label" if is_ref else "tgt_label"
        canvas.delete(tag_label)

        bg_mode = self.bg_mode_var.get()
        txt_color = "#111111" if bg_mode == "Светлый" else "white"

        if layer is not None:
            photo = ImageTk.PhotoImage(layer)
            if is_ref:
                self.photo_ref = photo
            else:
                self.photo_tgt = photo
            canvas.create_image(0, 0, image=photo, anchor=tk.NW, tags="sprite")
            canvas.create_text(
                self.cv_w // 2, 45, text=label_text, fill=txt_color, font=("Segoe UI", 12, "bold"), tags=tag_label
            )
            # Exact Z-order: backdrop -> grid -> sprite -> floor/center/ruler -> guide -> label
            canvas.tag_lower("backdrop")
            canvas.tag_raise("grid", "backdrop")
            canvas.tag_raise("sprite", "grid")
            canvas.tag_raise("floor", "sprite")
            canvas.tag_raise("center", "sprite")
            canvas.tag_raise("ruler", "sprite")
            canvas.tag_raise("guide")
            canvas.tag_raise(tag_label)
        else:
            canvas.create_text(
                self.cv_w // 2, 45, text=f"Пустой кадр — {label_text}", fill="#ff5252", font=("Segoe UI", 12, "bold"), tags=tag_label
            )

    def _schedule_hq_render(self) -> None:
        if self.hq_job is not None:
            try:
                self.dlg.after_cancel(self.hq_job)
            except tk.TclError:
                pass
        self.hq_job = self.dlg.after(
            90, lambda: self._render_tgt(resample=self.export_config.resample)
        )

    def _on_slider_move(self, val_str: str) -> None:
        if self.syncing_vars:
            return
        try:
            s = float(val_str)
        except ValueError:
            return
        if s <= 0:
            return
        self.current_scale = s
        self.syncing_vars = True
        self.entry_var.set(f"{s:.3f}".rstrip("0").rstrip("."))
        self.syncing_vars = False
        fast_mode = "nearest" if self.export_config.resample == "nearest" else "bilinear"
        self._render_tgt(resample=fast_mode)
        self._schedule_hq_render()

    def _on_entry_write(self, *_args) -> None:
        if self.syncing_vars:
            return
        raw = self.entry_var.get().strip().replace(",", ".")
        if not raw or raw in (".", "-"):
            return
        try:
            s = float(raw)
        except ValueError:
            return
        if s <= 0:
            return
        self.current_scale = s
        self.syncing_vars = True
        if s > float(self.scale_slider.cget("to")):
            self.scale_slider.config(to=math.ceil(s + 0.5))
        if s < float(self.scale_slider.cget("from")):
            self.scale_slider.config(from_=max(0.01, s))
        self.slider_var.set(s)
        self.syncing_vars = False
        self._render_tgt(resample=self.export_config.resample)

    def save_scale(self) -> None:
        self._stop_play()
        raw = self.entry_var.get().strip().replace(",", ".")
        try:
            new_s = float(raw)
            if new_s <= 0 or math.isnan(new_s) or math.isinf(new_s):
                raise ValueError("Масштаб должен быть положительным числом")
        except ValueError as exc:
            messagebox.showerror("Ошибка", f"Некорректный scale: {exc}", parent=self.dlg)
            return

        final_scale = round(new_s, 4)
        self.close()
        self.on_save_scale(self.target_index, final_scale)

    def close(self) -> None:
        self._stop_play()
        if self.hq_job is not None:
            try:
                self.dlg.after_cancel(self.hq_job)
            except tk.TclError:
                pass
            self.hq_job = None
        if self.entry_trace_id is not None:
            try:
                self.entry_var.trace_remove("write", self.entry_trace_id)
            except tk.TclError:
                pass
            self.entry_trace_id = None
        self.photo_ref = None
        self.photo_tgt = None
        self.photo_bg_ref = None
        self.photo_bg_tgt = None
        self.ref_base_frame = None
        self.tgt_base_frame = None
        self.ref_rendered_canvas = None
        try:
            self.dlg.grab_release()
        except tk.TclError:
            pass
        if self.dlg.winfo_exists():
            self.dlg.destroy()
