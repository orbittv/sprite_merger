from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Dict, Optional
from PIL import Image, ImageTk

from core.image_cache import SpriteImageCache
from core.image_processor import (
    detect_grid_heuristic,
    extract_frame,
    get_alpha_bbox,
)
from core.models import ExportConfig, SpriteEntry, sanitize_anim_name
from ui.theme import BG_MODES, composite_on_backdrop, get_palette, style_widget_tree
from ui.utils import fit_window


_RESAMPLE_NEAREST = (
    Image.Resampling.NEAREST if hasattr(Image, "Resampling") else Image.NEAREST
)
_RESAMPLE_BILINEAR = (
    Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
)


class SpriteEditorDialog:
    """Modal dialog for adding/editing a SpriteEntry with live animation player, zoom, and checkerboard."""

    def __init__(
        self,
        parent: tk.Misc,
        file_path: str,
        cache: SpriteImageCache,
        export_config: ExportConfig,
        on_confirm: Callable[[SpriteEntry], None],
        existing_entry: Optional[SpriteEntry] = None,
        palette: Optional[Dict[str, str]] = None,
    ) -> None:
        self.parent = parent
        self.file_path = file_path
        self.cache = cache
        self.export_config = export_config
        self.on_confirm = on_confirm
        self.existing = existing_entry
        self.palette = palette or get_palette(dark=True)

        try:
            self.original_img = self.cache.get(file_path)
        except Exception as exc:
            messagebox.showerror(
                "Ошибка", f"Не удалось загрузить изображение:\n{exc}", parent=parent
            )
            return

        self.current_frame = 0
        self.zoom = 1.0
        self.playing = False
        self.play_job: Optional[str] = None
        self.photo_ref: Optional[ImageTk.PhotoImage] = None

        self.dlg = tk.Toplevel(parent)
        self.dlg.title(
            "Редактирование спрайта"
            if existing_entry is not None
            else "Добавление спрайта и предпросмотр"
        )
        self.dlg.transient(parent)
        fit_window(self.dlg, parent, 1280, 900)
        self.dlg.grab_set()
        self.dlg.protocol("WM_DELETE_WINDOW", self.close)

        self._build_ui()
        style_widget_tree(self.dlg, self.palette)
        self._bind_shortcuts()
        self.update_preview(reset_frame=True)

    def _build_ui(self) -> None:
        p = self.palette

        # Left panel: preview canvas & player bar
        left_frame = tk.Frame(self.dlg)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=10, pady=10)

        self.info_label = tk.Label(
            left_frame, text="Размер кадра: 0x0 px", font=("Segoe UI", 10, "bold")
        )
        self.info_label.pack(side=tk.TOP, anchor=tk.W, pady=(0, 6))

        nav_frame = tk.Frame(left_frame)
        nav_frame.pack(side=tk.TOP, fill=tk.X, pady=(0, 6))

        tk.Button(
            nav_frame, text="◀ Пред.", command=self.prev_frame, bg=p["accent_gray"], fg="white", font=("Segoe UI", 9), padx=8
        ).pack(side=tk.LEFT, padx=(0, 4))

        self.btn_play = tk.Button(
            nav_frame, text="▶ Play", command=self.toggle_play, bg=p["accent_green"], fg="white", font=("Segoe UI", 9, "bold"), width=9
        )
        self.btn_play.pack(side=tk.LEFT, padx=4)

        tk.Button(
            nav_frame, text="След. ▶", command=self.next_frame, bg=p["accent_gray"], fg="white", font=("Segoe UI", 9), padx=8
        ).pack(side=tk.LEFT, padx=(4, 14))

        # Zoom controls
        tk.Button(nav_frame, text="−", width=3, command=lambda: self._adjust_zoom(0.8), bg=p["accent_gray"], fg="white").pack(side=tk.LEFT, padx=1)
        self.zoom_lbl = tk.Label(nav_frame, text="100%", width=5, font=("Segoe UI", 9, "bold"))
        self.zoom_lbl.pack(side=tk.LEFT, padx=2)
        tk.Button(nav_frame, text="+", width=3, command=lambda: self._adjust_zoom(1.25), bg=p["accent_gray"], fg="white").pack(side=tk.LEFT, padx=1)
        tk.Button(nav_frame, text="1:1", width=3, command=lambda: self._set_zoom(1.0), bg=p["accent_gray"], fg="white").pack(side=tk.LEFT, padx=(3, 14))

        # Backdrop selector
        tk.Label(nav_frame, text="Фон:", font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(0, 4))
        self.bg_mode_var = tk.StringVar(value="Шахматка")
        bg_cb = ttk.Combobox(
            nav_frame, textvariable=self.bg_mode_var, values=list(BG_MODES), state="readonly", width=11
        )
        bg_cb.pack(side=tk.LEFT)
        bg_cb.bind("<<ComboboxSelected>>", lambda _e: self.update_preview(reset_frame=False))

        canvas_frame = tk.Frame(left_frame)
        canvas_frame.pack(fill=tk.BOTH, expand=True)

        h_scroll = tk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL)
        h_scroll.pack(side=tk.BOTTOM, fill=tk.X)
        v_scroll = tk.Scrollbar(canvas_frame, orient=tk.VERTICAL)
        v_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.canvas = tk.Canvas(
            canvas_frame,
            xscrollcommand=h_scroll.set,
            yscrollcommand=v_scroll.set,
            bg=p["canvas_bg"],
            highlightthickness=0,
        )
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        h_scroll.config(command=self.canvas.xview)
        v_scroll.config(command=self.canvas.yview)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)

        # Right panel: parameters
        right_frame = tk.Frame(self.dlg, width=320)
        right_frame.pack(side=tk.RIGHT, fill=tk.Y, padx=10, pady=10)

        tk.Label(
            right_frame, text="Параметры нарезки", font=("Segoe UI", 12, "bold")
        ).pack(pady=(0, 8))
        tk.Label(
            right_frame,
            text=f"Файл:\n{os.path.basename(self.file_path)}",
            font=("Segoe UI", 9),
            justify=tk.LEFT,
            wraplength=290,
        ).pack(anchor=tk.W, pady=(0, 10))

        inputs = tk.Frame(right_frame)
        inputs.pack(fill=tk.X)

        ex = self.existing
        default_name = (
            ex.name
            if ex
            else sanitize_anim_name(os.path.splitext(os.path.basename(self.file_path))[0], "anim")
        )

        self.name_var = tk.StringVar(value=default_name)
        self.rows_var = tk.IntVar(value=ex.rows if ex else 1)
        self.cols_var = tk.IntVar(value=ex.cols if ex else 1)
        self.scale_var = tk.StringVar(value=str(ex.scale if ex else 1.0))
        self.flip_h_var = tk.BooleanVar(value=ex.flip_h if ex else False)
        self.offset_x_var = tk.IntVar(value=ex.offset_x if ex else 0)
        self.offset_y_var = tk.IntVar(value=ex.offset_y if ex else 0)
        self.frame_start_var = tk.IntVar(value=ex.frame_start if ex else 1)
        self.frame_end_var = tk.StringVar(
            value="" if (ex is None or ex.frame_end is None) else str(ex.frame_end)
        )
        self.fps_var = tk.StringVar(value=str(ex.fps if ex else 12.0))
        self.loop_var = tk.BooleanVar(value=ex.loop if ex else True)

        fields = [
            ("Имя анимации:", self.name_var, 16),
            ("Кол-во строк:", self.rows_var, 10),
            ("Кол-во столбцов:", self.cols_var, 10),
            ("Коэф. масштаба:", self.scale_var, 10),
        ]
        for idx, (label, var, width) in enumerate(fields):
            tk.Label(inputs, text=label, font=("Segoe UI", 10)).grid(
                row=idx, column=0, padx=5, pady=5, sticky=tk.W
            )
            tk.Entry(inputs, textvariable=var, width=width, font=("Segoe UI", 10)).grid(
                row=idx, column=1, padx=5, pady=5, sticky=tk.W
            )

        btn_row = tk.Frame(inputs)
        btn_row.grid(row=4, column=0, columnspan=2, pady=8)
        tk.Button(
            btn_row,
            text="Обновить превью",
            command=lambda: self.update_preview(reset_frame=True),
            bg=p["accent_orange"],
            fg="white",
            font=("Segoe UI", 10, "bold"),
            padx=10,
            pady=4,
        ).pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(
            btn_row,
            text="✨ Авто-сетка",
            command=self.auto_detect_grid,
            bg=p["accent_teal"],
            fg="white",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=4,
        ).pack(side=tk.LEFT)

        presets_frame = tk.Frame(inputs)
        presets_frame.grid(row=5, column=0, columnspan=2, pady=4)
        for i in range(1, 7):
            tk.Button(
                presets_frame,
                text=f"{i}x{i}",
                font=("Segoe UI", 9),
                width=3,
                bg=p["accent_gray"],
                fg="white",
                command=lambda n=i: self._set_preset(n),
            ).pack(side=tk.LEFT, padx=2)

        adv_frame = tk.LabelFrame(
            right_frame, text="Анимация и сдвиг", padx=8, pady=8, font=("Segoe UI", 9, "bold")
        )
        adv_frame.pack(fill=tk.X, pady=(10, 6))

        tk.Checkbutton(
            adv_frame,
            text="Отразить по горизонтали (Flip H)",
            variable=self.flip_h_var,
            command=lambda: self.update_preview(reset_frame=False),
            font=("Segoe UI", 9),
        ).grid(row=0, column=0, columnspan=2, sticky=tk.W, pady=2)

        tk.Label(adv_frame, text="Сдвиг X / Y (px):", font=("Segoe UI", 9)).grid(
            row=1, column=0, sticky=tk.W, pady=4
        )
        off_row = tk.Frame(adv_frame)
        off_row.grid(row=1, column=1, sticky=tk.W, pady=4)
        tk.Entry(off_row, textvariable=self.offset_x_var, width=5, font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        tk.Entry(off_row, textvariable=self.offset_y_var, width=5, font=("Segoe UI", 9)).pack(
            side=tk.LEFT
        )

        tk.Label(adv_frame, text="Кадры (от / до):", font=("Segoe UI", 9)).grid(
            row=2, column=0, sticky=tk.W, pady=4
        )
        rng_row = tk.Frame(adv_frame)
        rng_row.grid(row=2, column=1, sticky=tk.W, pady=4)
        tk.Entry(rng_row, textvariable=self.frame_start_var, width=5, font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        tk.Entry(rng_row, textvariable=self.frame_end_var, width=5, font=("Segoe UI", 9)).pack(
            side=tk.LEFT
        )

        tk.Label(adv_frame, text="FPS / Цикл:", font=("Segoe UI", 9)).grid(
            row=3, column=0, sticky=tk.W, pady=4
        )
        fps_row = tk.Frame(adv_frame)
        fps_row.grid(row=3, column=1, sticky=tk.W, pady=4)
        tk.Entry(fps_row, textvariable=self.fps_var, width=5, font=("Segoe UI", 9)).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        tk.Checkbutton(fps_row, text="Loop", variable=self.loop_var, font=("Segoe UI", 9)).pack(
            side=tk.LEFT
        )

        tk.Label(
            right_frame,
            text="Горячие клавиши: ← / → кадры, Space — Play/Pause, Ctrl+Колесо — зум",
            font=("Segoe UI", 8),
            wraplength=290,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(6, 0))

        btn_text = "Сохранить изменения" if self.existing is not None else "Добавить в список"
        tk.Button(
            right_frame,
            text=btn_text,
            command=self.confirm,
            bg=p["accent_green"],
            fg="white",
            font=("Segoe UI", 10, "bold"),
            padx=20,
            pady=10,
        ).pack(side=tk.BOTTOM, pady=12)

    def _bind_shortcuts(self) -> None:
        def safe_key(fn):
            def handler(event):
                if isinstance(event.widget, tk.Entry):
                    return
                fn()
                return "break"
            return handler

        self.dlg.bind("<Left>", safe_key(self.prev_frame))
        self.dlg.bind("<Right>", safe_key(self.next_frame))
        self.dlg.bind("<space>", safe_key(self.toggle_play))
        self.dlg.bind("<Escape>", lambda _e: self.close())

    def _on_mousewheel(self, event: tk.Event) -> None:
        if event.state & 0x4:
            self._adjust_zoom(1.15 if event.delta > 0 else 0.87)
        elif event.state & 0x1:
            self.canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")
        else:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _adjust_zoom(self, factor: float) -> None:
        self._set_zoom(self.zoom * factor)

    def _set_zoom(self, new_zoom: float) -> None:
        self.zoom = max(0.1, min(6.0, new_zoom))
        self.zoom_lbl.config(text=f"{int(round(self.zoom * 100))}%")
        self.update_preview(reset_frame=False)

    def _set_preset(self, n: int) -> None:
        self.rows_var.set(n)
        self.cols_var.set(n)
        self.update_preview(reset_frame=True)

    def auto_detect_grid(self) -> None:
        est_r, est_c = detect_grid_heuristic(
            self.original_img, alpha_threshold=self.export_config.alpha_threshold
        )
        self.rows_var.set(est_r)
        self.cols_var.set(est_c)
        self.update_preview(reset_frame=True)

    def _build_entry_from_inputs(self) -> SpriteEntry:
        r = self.rows_var.get()
        c = self.cols_var.get()
        s = float(self.scale_var.get().strip().replace(",", "."))
        if r <= 0 or c <= 0 or s <= 0:
            raise ValueError("Строки, столбцы и масштаб должны быть больше 0")
        if c > self.original_img.width or r > self.original_img.height:
            raise ValueError(
                f"Сетка {c}x{r} больше изображения ({self.original_img.width}x{self.original_img.height})"
            )

        f_start = max(1, int(self.frame_start_var.get()))
        raw_end = self.frame_end_var.get().strip()
        f_end = int(raw_end) if raw_end else None
        if f_end is not None and f_end < f_start:
            raise ValueError("Конечный кадр не может быть меньше начального")

        fps = float(self.fps_var.get().strip().replace(",", "."))
        if fps <= 0:
            raise ValueError("FPS должен быть больше 0")

        name = sanitize_anim_name(
            self.name_var.get(),
            os.path.splitext(os.path.basename(self.file_path))[0],
        )

        return SpriteEntry(
            path=self.file_path,
            rows=r,
            cols=c,
            scale=s,
            name=name,
            flip_h=self.flip_h_var.get(),
            offset_x=self.offset_x_var.get(),
            offset_y=self.offset_y_var.get(),
            frame_start=f_start,
            frame_end=f_end,
            fps=fps,
            loop=self.loop_var.get(),
        )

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
        try:
            entry = self._build_entry_from_inputs()
        except (tk.TclError, ValueError):
            self._stop_play()
            return

        indices = entry.effective_frame_indices()
        if not indices:
            self._stop_play()
            return

        if self.current_frame not in indices:
            self.current_frame = indices[0]
        else:
            pos = indices.index(self.current_frame)
            if pos + 1 < len(indices):
                self.current_frame = indices[pos + 1]
            elif entry.loop:
                self.current_frame = indices[0]
            else:
                self._stop_play()
                return

        self.update_preview(reset_frame=False)
        delay_ms = max(16, int(round(1000.0 / max(0.5, entry.fps))))
        self.play_job = self.dlg.after(delay_ms, self._tick_play)

    def prev_frame(self) -> None:
        self._stop_play()
        self.current_frame = max(0, self.current_frame - 1)
        self.update_preview(reset_frame=False)

    def next_frame(self) -> None:
        self._stop_play()
        try:
            total = self.rows_var.get() * self.cols_var.get()
            if total <= 0:
                return
            self.current_frame = min(total - 1, self.current_frame + 1)
            self.update_preview(reset_frame=False)
        except tk.TclError:
            pass

    def update_preview(self, reset_frame: bool = True) -> None:
        try:
            entry = self._build_entry_from_inputs()
        except (tk.TclError, ValueError) as err:
            if reset_frame:
                messagebox.showerror("Ошибка", f"Некорректные значения: {err}", parent=self.dlg)
            return

        total = entry.total_grid_frames
        if reset_frame or self.current_frame >= total:
            self.current_frame = 0

        frame_img = extract_frame(
            self.original_img,
            entry,
            self.current_frame,
            resample=self.export_config.resample,
            alpha_threshold=self.export_config.alpha_threshold,
            clean_alpha_noise=self.export_config.clean_alpha_noise,
        )

        scaled_w, scaled_h = frame_img.size
        bbox = get_alpha_bbox(frame_img, alpha_threshold=self.export_config.alpha_threshold)

        div_warn = ""
        if self.original_img.width % entry.cols != 0 or self.original_img.height % entry.rows != 0:
            div_warn = " [некратная сетка]"

        frame_title = f"Кадр {self.current_frame + 1}/{total}"
        if bbox:
            useful_w = bbox[2] - bbox[0]
            useful_h = bbox[3] - bbox[1]
            info_text = (
                f"Спрайтшит: {self.original_img.width}x{self.original_img.height} px{div_warn} | "
                f"{frame_title}: {scaled_w}x{scaled_h} px | "
                f"Спрайт: {useful_w}x{useful_h} px"
            )
        else:
            info_text = (
                f"Спрайтшит: {self.original_img.width}x{self.original_img.height} px{div_warn} | "
                f"{frame_title}: {scaled_w}x{scaled_h} px | Спрайт: пустой"
            )
        self.info_label.config(text=info_text)

        disp_w = max(1, round(scaled_w * self.zoom))
        disp_h = max(1, round(scaled_h * self.zoom))
        if disp_w != scaled_w or disp_h != scaled_h:
            z_resample = _RESAMPLE_NEAREST if self.zoom >= 1.5 else _RESAMPLE_BILINEAR
            disp_frame = frame_img.resize((disp_w, disp_h), z_resample)
        else:
            disp_frame = frame_img

        composed = composite_on_backdrop(
            disp_frame,
            bg_mode=self.bg_mode_var.get(),
            dark=(self.palette["name"] == "dark"),
        )

        photo = ImageTk.PhotoImage(composed)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=photo, anchor=tk.NW)
        self.photo_ref = photo
        self.canvas.image = photo

        self.canvas.create_rectangle(
            1, 1, max(2, disp_w - 1), max(2, disp_h - 1), outline="#29b6f6", width=2
        )
        if bbox:
            self.canvas.create_rectangle(
                bbox[0] * self.zoom,
                bbox[1] * self.zoom,
                bbox[2] * self.zoom,
                bbox[3] * self.zoom,
                outline="#00e676",
                width=2,
            )

        self.canvas.config(scrollregion=(0, 0, disp_w, disp_h))

    def confirm(self) -> None:
        self._stop_play()
        try:
            entry = self._build_entry_from_inputs()
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("Ошибка", f"Некорректные параметры: {exc}", parent=self.dlg)
            return

        self.close()
        self.on_confirm(entry)

    def close(self) -> None:
        self._stop_play()
        self.photo_ref = None
        if hasattr(self, "canvas"):
            self.canvas.image = None
        try:
            self.dlg.grab_release()
        except tk.TclError:
            pass
        if self.dlg.winfo_exists():
            self.dlg.destroy()
