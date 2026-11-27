from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional
from PIL import Image, ImageTk

from core.atlas_packer import (
    calculate_output_params,
    next_power_of_two,
    pack_atlas,
    sync_sprite_scales,
)
from core.exporters import (
    export_godot_tres,
    export_unity_importer_cs,
    export_unity_json,
    export_universal_atlas_json,
)
from core.history import HistoryManager
from core.image_cache import SpriteImageCache
from core.image_processor import detect_grid_heuristic, extract_frame
from core.models import ExportConfig, PackResult, ProjectData, SpriteEntry
from core.project_io import (
    load_any_project,
    save_project_json,
    save_sprites_csv,
)
from ui.atlas_preview_dialog import AtlasPreviewDialog
from ui.scale_matcher_dialog import ScaleMatcherDialog
from ui.sprite_editor_dialog import SpriteEditorDialog
from ui.theme import apply_ttk_theme, composite_on_backdrop, get_palette, style_widget_tree
from ui.utils import fit_window, run_with_progress


MAX_SAFE_SIDE_PX = 8192
MAX_SAFE_RAM_MB = 512.0

ANCHOR_LABELS = {
    "Низ-Центр (Пол)": "bottom_center",
    "Центр": "center",
    "Верх-Центр": "top_center",
    "Без сдвига": "none",
}
ANCHOR_TO_LABEL = {v: k for k, v in ANCHOR_LABELS.items()}

RESAMPLE_LABELS = {
    "LANCZOS (HD)": "lanczos",
    "NEAREST (Pixel Art)": "nearest",
    "BICUBIC": "bicubic",
    "BILINEAR": "bilinear",
}
RESAMPLE_TO_LABEL = {v: k for k, v in RESAMPLE_LABELS.items()}

_THUMB_RESAMPLE = (
    Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
)


class SpriteMergerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Sprite Sheet Merger — GameDev Studio")
        fit_window(self.root, None, 1380, 920, center_on_screen=True)

        self.dark_mode = True
        self.palette: Dict[str, str] = get_palette(dark=self.dark_mode)

        self.cache = SpriteImageCache(max_items=32)
        self.sprites: List[SpriteEntry] = []
        self.history: HistoryManager[List[SpriteEntry]] = HistoryManager(max_steps=50)

        # Inspector live preview state
        self.insp_playing = False
        self.insp_job: Optional[str] = None
        self.insp_frame_pos = 0
        self.insp_photo: Optional[ImageTk.PhotoImage] = None

        self.setup_ui()
        self._apply_theme()
        self._bind_hotkeys()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def on_close(self) -> None:
        self._stop_inspector_play()
        self.insp_photo = None
        self.cache.clear()
        self.root.destroy()

    def _apply_theme(self) -> None:
        self.palette = get_palette(dark=self.dark_mode)
        apply_ttk_theme(self.root, self.palette)
        style_widget_tree(self.root, self.palette)
        self.btn_theme.config(text="☀ Светлая" if self.dark_mode else "🌙 Тёмная")
        self.insp_canvas.configure(bg=self.palette["canvas_bg"])
        self.update_canvas_size_label()
        self._update_inspector(reset_frame=False)

    def toggle_theme(self) -> None:
        self.dark_mode = not self.dark_mode
        self._apply_theme()

    def _bind_hotkeys(self) -> None:
        def safe(fn):
            def handler(event):
                if isinstance(event.widget, tk.Entry):
                    return
                fn()
                return "break"
            return handler

        self.root.bind("<Control-z>", lambda _e: self.undo())
        self.root.bind("<Control-Z>", lambda _e: self.undo())
        self.root.bind("<Control-y>", lambda _e: self.redo())
        self.root.bind("<Control-Y>", lambda _e: self.redo())
        self.root.bind("<Delete>", safe(self.delete_sprite))
        self.root.bind("<Alt-Up>", safe(lambda: self.move_selected(-1)))
        self.root.bind("<Alt-Down>", safe(lambda: self.move_selected(1)))

    def _record_undo(self) -> None:
        self.history.push_state(self.sprites)
        self._update_undo_buttons()

    def _update_undo_buttons(self) -> None:
        self.btn_undo.config(state=tk.NORMAL if self.history.can_undo() else tk.DISABLED)
        self.btn_redo.config(state=tk.NORMAL if self.history.can_redo() else tk.DISABLED)

    def undo(self) -> None:
        prev = self.history.undo(self.sprites)
        if prev is not None:
            self.sprites = prev
            self._refresh_tree()
            self._update_undo_buttons()

    def redo(self) -> None:
        nxt = self.history.redo(self.sprites)
        if nxt is not None:
            self.sprites = nxt
            self._refresh_tree()
            self._update_undo_buttons()

    @staticmethod
    def _tree_values(entry: SpriteEntry) -> tuple:
        idx_list = entry.effective_frame_indices()
        frames_txt = (
            f"{len(idx_list)} ({entry.frame_start}..{entry.frame_end or entry.total_grid_frames})"
            if (entry.frame_start > 1 or entry.frame_end is not None)
            else str(entry.total_grid_frames)
        )
        flags = []
        if entry.flip_h:
            flags.append("FlipH")
        if entry.offset_x or entry.offset_y:
            flags.append(f"Off({entry.offset_x},{entry.offset_y})")
        return (
            entry.display_name,
            entry.path,
            entry.rows,
            entry.cols,
            frames_txt,
            f"{entry.scale:.3f}".rstrip("0").rstrip("."),
            ", ".join(flags) if flags else "—",
        )

    def _refresh_tree(self, select_index: Optional[int] = None) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        item_ids = []
        for entry in self.sprites:
            item_ids.append(self.tree.insert("", tk.END, values=self._tree_values(entry)))
        if select_index is not None and 0 <= select_index < len(item_ids):
            self.tree.selection_set(item_ids[select_index])
            self.tree.see(item_ids[select_index])
        self.update_canvas_size_label()
        self._update_inspector(reset_frame=True)

    def _read_export_config(self) -> ExportConfig:
        return ExportConfig(
            frame_width=self.out_width_var.get(),
            frame_height=self.out_height_var.get(),
            cols=self.out_cols_var.get(),
            use_custom_rows=self.use_custom_rows_var.get(),
            custom_rows=self.out_rows_var.get(),
            anchor=ANCHOR_LABELS.get(self.anchor_var.get(), "bottom_center"),
            bottom_margin=self.bottom_margin_var.get(),
            padding=self.padding_var.get(),
            alpha_threshold=self.alpha_threshold_var.get(),
            clean_alpha_noise=self.clean_alpha_var.get(),
            resample=RESAMPLE_LABELS.get(self.resample_var.get(), "lanczos"),
            skip_empty_frames=self.skip_empty_var.get(),
            power_of_two=self.pot_var.get(),
            unity_ppu=self.unity_ppu_var.get(),
            godot_res_dir=self.godot_res_dir_var.get(),
        )

    def _apply_export_config(self, cfg: ExportConfig) -> None:
        self.out_width_var.set(cfg.frame_width)
        self.out_height_var.set(cfg.frame_height)
        self.out_cols_var.set(cfg.cols)
        self.use_custom_rows_var.set(cfg.use_custom_rows)
        self.out_rows_var.set(cfg.custom_rows)
        self.anchor_var.set(ANCHOR_TO_LABEL.get(cfg.anchor, "Низ-Центр (Пол)"))
        self.bottom_margin_var.set(cfg.bottom_margin)
        self.padding_var.set(cfg.padding)
        self.alpha_threshold_var.set(cfg.alpha_threshold)
        self.clean_alpha_var.set(cfg.clean_alpha_noise)
        self.resample_var.set(RESAMPLE_TO_LABEL.get(cfg.resample, "LANCZOS (HD)"))
        self.skip_empty_var.set(cfg.skip_empty_frames)
        self.pot_var.set(cfg.power_of_two)
        self.unity_ppu_var.set(cfg.unity_ppu)
        self.godot_res_dir_var.set(cfg.godot_res_dir)
        self.toggle_custom_rows()
        self.update_canvas_size_label()

    def setup_ui(self) -> None:
        p = self.palette

        # Top Toolbar
        top_frame = tk.Frame(self.root, pady=8)
        top_frame.pack(side=tk.TOP, fill=tk.X)

        tk.Button(
            top_frame, text="+ Добавить PNG", command=self.add_sprite,
            font=("Segoe UI", 9, "bold"), bg=p["accent_green"], fg="white", padx=10, pady=5,
        ).pack(side=tk.LEFT, padx=(16, 4))

        tk.Button(
            top_frame, text="Редактировать", command=self.edit_sprite,
            font=("Segoe UI", 9), bg=p["accent_orange"], fg="white", padx=8, pady=5,
        ).pack(side=tk.LEFT, padx=3)

        tk.Button(
            top_frame, text="Удалить", command=self.delete_sprite,
            font=("Segoe UI", 9), bg=p["accent_red"], fg="white", padx=8, pady=5,
        ).pack(side=tk.LEFT, padx=3)

        tk.Button(
            top_frame, text="▲", command=lambda: self.move_selected(-1),
            font=("Segoe UI", 9, "bold"), bg=p["accent_gray"], fg="white", width=3, pady=5,
        ).pack(side=tk.LEFT, padx=(8, 1))

        tk.Button(
            top_frame, text="▼", command=lambda: self.move_selected(1),
            font=("Segoe UI", 9, "bold"), bg=p["accent_gray"], fg="white", width=3, pady=5,
        ).pack(side=tk.LEFT, padx=(1, 6))

        self.btn_undo = tk.Button(
            top_frame, text="↶", command=self.undo, state=tk.DISABLED,
            font=("Segoe UI", 10, "bold"), bg=p["accent_gray"], fg="white", width=3, pady=4,
        )
        self.btn_undo.pack(side=tk.LEFT, padx=(2, 1))

        self.btn_redo = tk.Button(
            top_frame, text="↷", command=self.redo, state=tk.DISABLED,
            font=("Segoe UI", 10, "bold"), bg=p["accent_gray"], fg="white", width=3, pady=4,
        )
        self.btn_redo.pack(side=tk.LEFT, padx=(1, 8))

        tk.Button(
            top_frame, text="Синхр. масштаб (1-я строка)", command=self.sync_scales,
            font=("Segoe UI", 9, "bold"), bg=p["accent_purple"], fg="white", padx=10, pady=5,
        ).pack(side=tk.LEFT, padx=3)

        tk.Button(
            top_frame, text="Подгонка scale", command=self.open_manual_scale_dialog,
            font=("Segoe UI", 9, "bold"), bg=p["accent_pink"], fg="white", padx=10, pady=5,
        ).pack(side=tk.LEFT, padx=3)

        self.btn_theme = tk.Button(
            top_frame, text="☀ Светлая", command=self.toggle_theme,
            font=("Segoe UI", 9), bg=p["accent_gray"], fg="white", padx=8, pady=5,
        )
        self.btn_theme.pack(side=tk.RIGHT, padx=(4, 16))

        tk.Button(
            top_frame, text="💾 Сохранить", command=self.save_project,
            font=("Segoe UI", 9), bg=p["accent_blue"], fg="white", padx=9, pady=5,
        ).pack(side=tk.RIGHT, padx=3)

        tk.Button(
            top_frame, text="📂 Открыть", command=self.load_project,
            font=("Segoe UI", 9), bg=p["accent_amber"], fg="black", padx=9, pady=5,
        ).pack(side=tk.RIGHT, padx=3)

        # Middle Area: Treeview (left) + Live Inspector Preview (right)
        mid_frame = tk.Frame(self.root)
        mid_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=16, pady=4)

        tree_container = tk.Frame(mid_frame)
        tree_container.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        columns = ("name", "path", "rows", "cols", "frames", "scale", "flags")
        self.tree = ttk.Treeview(tree_container, columns=columns, show="headings", height=13)
        self.tree.heading("name", text="Анимация")
        self.tree.heading("path", text="Файл")
        self.tree.heading("rows", text="Стр.")
        self.tree.heading("cols", text="Стлб.")
        self.tree.heading("frames", text="Кадры")
        self.tree.heading("scale", text="Scale")
        self.tree.heading("flags", text="Эффекты")

        self.tree.column("name", width=130)
        self.tree.column("path", width=440)
        self.tree.column("rows", width=55, anchor=tk.CENTER)
        self.tree.column("cols", width=55, anchor=tk.CENTER)
        self.tree.column("frames", width=85, anchor=tk.CENTER)
        self.tree.column("scale", width=65, anchor=tk.CENTER)
        self.tree.column("flags", width=110, anchor=tk.CENTER)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<Double-1>", lambda _e: self.edit_sprite())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_inspector(reset_frame=True))

        scrollbar = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # Right Live Preview Inspector
        insp_frame = tk.LabelFrame(
            mid_frame, text="Живое превью", width=270, padx=8, pady=8, font=("Segoe UI", 9, "bold")
        )
        insp_frame.pack_propagate(False)
        insp_frame.pack(side=tk.RIGHT, fill=tk.Y, padx=(10, 0))

        self.insp_canvas = tk.Canvas(
            insp_frame, width=240, height=240, bg=p["canvas_bg"], highlightthickness=0
        )
        self.insp_canvas.pack(pady=(0, 6))

        insp_ctrl = tk.Frame(insp_frame)
        insp_ctrl.pack(fill=tk.X, pady=(0, 6))
        self.btn_insp_play = tk.Button(
            insp_ctrl, text="▶ Play", command=self.toggle_inspector_play,
            bg=p["accent_green"], fg="white", font=("Segoe UI", 9, "bold"), width=9,
        )
        self.btn_insp_play.pack(side=tk.LEFT)
        self.insp_frame_lbl = tk.Label(insp_ctrl, text="Кадр: —", font=("Segoe UI", 9))
        self.insp_frame_lbl.pack(side=tk.RIGHT)

        self.insp_info_lbl = tk.Label(
            insp_frame,
            text="Выберите спрайт в таблице,\nчтобы увидеть его превью\nи проиграть анимацию.",
            font=("Segoe UI", 9),
            justify=tk.LEFT,
            wraplength=245,
        )
        self.insp_info_lbl.pack(anchor=tk.W, fill=tk.X)

        # Bottom Frame - Output & Game Engine Export Parameters
        bottom_frame = tk.LabelFrame(
            self.root,
            text="Параметры выходного спрайтшита и экспорт (Godot / Unity)",
            pady=10,
            padx=14,
            font=("Segoe UI", 10, "bold"),
        )
        bottom_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=16, pady=(6, 12))

        param_frame = tk.Frame(bottom_frame)
        param_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Row 1: Core dimensions
        row1 = tk.Frame(param_frame)
        row1.pack(anchor=tk.W, pady=2)

        self.out_width_var = tk.IntVar(value=560)
        self.out_height_var = tk.IntVar(value=740)
        self.out_cols_var = tk.IntVar(value=16)
        self.use_custom_rows_var = tk.BooleanVar(value=False)
        self.out_rows_var = tk.IntVar(value=1)

        tk.Label(row1, text="Ширина (px):", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Entry(row1, textvariable=self.out_width_var, width=6, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(4, 10))
        tk.Label(row1, text="Высота (px):", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Entry(row1, textvariable=self.out_height_var, width=6, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(4, 10))
        tk.Label(row1, text="Кадров в строке:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Entry(row1, textvariable=self.out_cols_var, width=5, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(4, 10))
        tk.Checkbutton(
            row1, text="Фикс. строк:", variable=self.use_custom_rows_var,
            command=self.toggle_custom_rows, font=("Segoe UI", 9),
        ).pack(side=tk.LEFT)
        self.entry_out_rows = tk.Entry(
            row1, textvariable=self.out_rows_var, width=5, font=("Segoe UI", 9), state=tk.DISABLED
        )
        self.entry_out_rows.pack(side=tk.LEFT, padx=(4, 6))

        # Row 2: Anchor, floor margin, padding, resample
        row2 = tk.Frame(param_frame)
        row2.pack(anchor=tk.W, pady=3)

        self.anchor_var = tk.StringVar(value="Низ-Центр (Пол)")
        self.bottom_margin_var = tk.IntVar(value=20)
        self.padding_var = tk.IntVar(value=40)
        self.resample_var = tk.StringVar(value="LANCZOS (HD)")

        tk.Label(row2, text="Выравнивание:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        ttk.Combobox(
            row2, textvariable=self.anchor_var, values=list(ANCHOR_LABELS.keys()), state="readonly", width=15
        ).pack(side=tk.LEFT, padx=(4, 10))

        tk.Label(row2, text="Пол (px):", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Entry(row2, textvariable=self.bottom_margin_var, width=4, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(4, 10))

        tk.Label(row2, text="Запас (px):", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Entry(row2, textvariable=self.padding_var, width=4, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(4, 10))

        tk.Label(row2, text="Фильтр:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        ttk.Combobox(
            row2, textvariable=self.resample_var, values=list(RESAMPLE_LABELS.keys()), state="readonly", width=18
        ).pack(side=tk.LEFT, padx=(4, 6))

        # Row 3: Alpha threshold, skip empty, POT
        row3 = tk.Frame(param_frame)
        row3.pack(anchor=tk.W, pady=3)

        self.alpha_threshold_var = tk.IntVar(value=10)
        self.clean_alpha_var = tk.BooleanVar(value=False)
        self.skip_empty_var = tk.BooleanVar(value=False)
        self.pot_var = tk.BooleanVar(value=False)

        tk.Label(row3, text="Порог альфы:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Entry(row3, textvariable=self.alpha_threshold_var, width=4, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(4, 8))
        tk.Checkbutton(row3, text="Чистить шум альфы", variable=self.clean_alpha_var, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(0, 8))
        tk.Checkbutton(row3, text="Пропускать пустые", variable=self.skip_empty_var, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(0, 8))
        tk.Checkbutton(row3, text="Размер POT (2^n)", variable=self.pot_var, font=("Segoe UI", 9)).pack(side=tk.LEFT)

        # Row 4: Engine Export (Godot 4 + Unity + Universal JSON)
        row4 = tk.Frame(param_frame)
        row4.pack(anchor=tk.W, pady=(4, 2))

        self.exp_godot_var = tk.BooleanVar(value=True)
        self.godot_res_dir_var = tk.StringVar(value="res://assets/sprites/")
        self.exp_unity_var = tk.BooleanVar(value=True)
        self.unity_ppu_var = tk.IntVar(value=100)
        self.exp_unity_cs_var = tk.BooleanVar(value=False)
        self.exp_json_var = tk.BooleanVar(value=False)

        tk.Checkbutton(row4, text="Godot 4 (.tres)", variable=self.exp_godot_var, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        tk.Entry(row4, textvariable=self.godot_res_dir_var, width=20, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(3, 10))

        tk.Checkbutton(row4, text="Unity (.unity.json)", variable=self.exp_unity_var, font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        tk.Label(row4, text="PPU:", font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(3, 2))
        tk.Entry(row4, textvariable=self.unity_ppu_var, width=4, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(0, 6))
        tk.Checkbutton(row4, text="+ C# Importer", variable=self.exp_unity_cs_var, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(0, 10))

        tk.Checkbutton(row4, text="Universal (.atlas.json)", variable=self.exp_json_var, font=("Segoe UI", 8)).pack(side=tk.LEFT)

        self.canvas_size_label = tk.Label(
            param_frame, text="Итоговый размер холста: 0x0 px", font=("Segoe UI", 9, "bold")
        )
        self.canvas_size_label._preserve_fg = True  # type: ignore[attr-defined]
        self.canvas_size_label.pack(anchor=tk.W, pady=(5, 0))

        for var in (
            self.out_width_var,
            self.out_height_var,
            self.out_cols_var,
            self.out_rows_var,
            self.use_custom_rows_var,
            self.pot_var,
        ):
            var.trace_add("write", self.update_canvas_size_label)

        # Right Action Buttons
        actions_frame = tk.Frame(bottom_frame)
        actions_frame.pack(side=tk.RIGHT, padx=(10, 0))

        tk.Button(
            actions_frame, text="Вычислить", command=self.calc_output_params,
            bg=p["accent_teal"], fg="white", font=("Segoe UI", 10, "bold"), padx=12, pady=10,
        ).pack(side=tk.LEFT, padx=4)

        tk.Button(
            actions_frame, text="👁 Превью атласа", command=self.preview_atlas,
            bg=p["accent_purple"], fg="white", font=("Segoe UI", 10, "bold"), padx=12, pady=10,
        ).pack(side=tk.LEFT, padx=4)

        tk.Button(
            actions_frame, text="💾 Экспорт", command=self.save_sprite,
            bg=p["accent_blue"], fg="white", font=("Segoe UI", 10, "bold"), padx=16, pady=10,
        ).pack(side=tk.LEFT, padx=4)

    # ---- Inspector live thumbnail preview ----

    def _get_selected_entry(self) -> Optional[SpriteEntry]:
        sel = self.tree.selection()
        if len(sel) != 1:
            return None
        idx = self.tree.index(sel[0])
        if 0 <= idx < len(self.sprites):
            return self.sprites[idx]
        return None

    def toggle_inspector_play(self) -> None:
        if self.insp_playing:
            self._stop_inspector_play()
        else:
            if self._get_selected_entry() is None:
                return
            self.insp_playing = True
            self.btn_insp_play.config(text="⏸ Pause", bg=self.palette["accent_orange"])
            self._tick_inspector()

    def _stop_inspector_play(self) -> None:
        self.insp_playing = False
        if self.insp_job is not None:
            try:
                self.root.after_cancel(self.insp_job)
            except tk.TclError:
                pass
            self.insp_job = None
        if hasattr(self, "btn_insp_play") and self.root.winfo_exists():
            self.btn_insp_play.config(text="▶ Play", bg=self.palette["accent_green"])

    def _tick_inspector(self) -> None:
        if not self.insp_playing or not self.root.winfo_exists():
            return
        entry = self._get_selected_entry()
        if entry is None:
            self._stop_inspector_play()
            return
        indices = entry.effective_frame_indices()
        if not indices:
            self._stop_inspector_play()
            return
        self.insp_frame_pos = (self.insp_frame_pos + 1) % len(indices)
        self._update_inspector(reset_frame=False)
        delay_ms = max(25, int(round(1000.0 / max(1.0, entry.fps))))
        self.insp_job = self.root.after(delay_ms, self._tick_inspector)

    def _update_inspector(self, reset_frame: bool = True) -> None:
        if reset_frame:
            self._stop_inspector_play()
            self.insp_frame_pos = 0

        entry = self._get_selected_entry()
        self.insp_canvas.delete("all")
        if entry is None:
            self.insp_photo = None
            self.insp_frame_lbl.config(text="Кадр: —")
            self.insp_info_lbl.config(
                text="Выберите спрайт в таблице,\nчтобы увидеть превью и\nпроиграть анимацию."
            )
            return

        indices = entry.effective_frame_indices()
        if not indices:
            return
        pos = self.insp_frame_pos % len(indices)
        src_idx = indices[pos]
        self.insp_frame_lbl.config(text=f"Кадр: {src_idx + 1}/{entry.total_grid_frames}")

        try:
            img = self.cache.get(entry.path)
            frame = extract_frame(img, entry, src_idx, scale_override=1.0)
            cw, ch = 240, 240
            ratio = min((cw - 12) / max(1, frame.width), (ch - 12) / max(1, frame.height))
            tw = max(1, round(frame.width * ratio))
            th = max(1, round(frame.height * ratio))
            thumb = frame.resize((tw, th), _THUMB_RESAMPLE)

            layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            layer.paste(thumb, ((cw - tw) // 2, (ch - th) // 2), thumb)
            composed = composite_on_backdrop(layer, bg_mode="Шахматка", dark=self.dark_mode)
            photo = ImageTk.PhotoImage(composed)
            self.insp_photo = photo
            self.insp_canvas.create_image(0, 0, image=photo, anchor=tk.NW)

            self.insp_info_lbl.config(
                text=(
                    f"Имя: {entry.display_name}\n"
                    f"Исходник: {img.width}x{img.height} px\n"
                    f"Сетка: {entry.rows}x{entry.cols} ({len(indices)} кадр.)\n"
                    f"Scale: {entry.scale:.3f} | FPS: {entry.fps:g}\n"
                    f"FlipH: {'Да' if entry.flip_h else 'Нет'} | Off: ({entry.offset_x}, {entry.offset_y})"
                )
            )
        except Exception as exc:
            self.insp_info_lbl.config(text=f"Ошибка предпросмотра:\n{exc}")

    # ---- Core UI actions ----

    def toggle_custom_rows(self) -> None:
        self.entry_out_rows.config(
            state=tk.NORMAL if self.use_custom_rows_var.get() else tk.DISABLED
        )

    def update_canvas_size_label(self, *_args) -> None:
        try:
            w = self.out_width_var.get()
            h = self.out_height_var.get()
            cols = self.out_cols_var.get()
            rows = self.out_rows_var.get() if self.use_custom_rows_var.get() else len(self.sprites)
            if w < 0 or h < 0 or cols < 0 or rows < 0:
                raise ValueError("Negative")
            raw_w = w * cols
            raw_h = h * rows
            total_w = next_power_of_two(raw_w) if (self.pot_var.get() and raw_w > 0) else raw_w
            total_h = next_power_of_two(raw_h) if (self.pot_var.get() and raw_h > 0) else raw_h
            ram_mb = (total_w * total_h * 4) / (1024 * 1024)

            is_big = total_w > MAX_SAFE_SIDE_PX or total_h > MAX_SAFE_SIDE_PX or ram_mb > MAX_SAFE_RAM_MB
            color = self.palette["warn"] if is_big else self.palette["muted"]
            warn = "  ⚠ Очень большой атлас!" if is_big else ""
            pot_note = (
                f" (POT из {raw_w}x{raw_h})"
                if (self.pot_var.get() and (total_w != raw_w or total_h != raw_h))
                else ""
            )
            self.canvas_size_label.config(
                text=f"Итоговый холст: {total_w}x{total_h} px{pot_note} (~{ram_mb:.1f} МБ RAM){warn}",
                fg=color,
            )
        except (tk.TclError, ValueError):
            self.canvas_size_label.config(
                text="Итоговый холст: Некорректные значения", fg=self.palette["warn"]
            )

    def move_selected(self, delta: int) -> None:
        selected = self.tree.selection()
        if len(selected) != 1:
            return
        idx = self.tree.index(selected[0])
        new_idx = idx + delta
        if 0 <= new_idx < len(self.sprites):
            self._record_undo()
            self.sprites[idx], self.sprites[new_idx] = self.sprites[new_idx], self.sprites[idx]
            self._refresh_tree(select_index=new_idx)

    def save_project(self) -> None:
        if not self.sprites:
            messagebox.showwarning("Внимание", "Список спрайтов пуст.")
            return

        file_path = filedialog.asksaveasfilename(
            defaultextension=".json",
            filetypes=[
                ("Sprite Merger Project (*.json)", "*.json"),
                ("CSV таблица (*.csv)", "*.csv"),
                ("All files", "*.*"),
            ],
            title="Сохранить проект или список спрайтов",
        )
        if not file_path:
            return

        try:
            ext = os.path.splitext(file_path)[1].lower()
            if ext == ".csv":
                save_sprites_csv(file_path, self.sprites)
            else:
                cfg = self._read_export_config()
                save_project_json(file_path, ProjectData(sprites=self.sprites, export_config=cfg))
            messagebox.showinfo("Успех", f"Проект сохранён:\n{file_path}")
        except Exception as exc:
            messagebox.showerror("Ошибка", f"Не удалось сохранить файл:\n{exc}")

    def load_project(self) -> None:
        file_path = filedialog.askopenfilename(
            filetypes=[
                ("Проекты и списки (*.json, *.csv)", "*.json;*.smproj;*.csv"),
                ("Sprite Merger Project (*.json)", "*.json;*.smproj"),
                ("CSV files (*.csv)", "*.csv"),
                ("All files", "*.*"),
            ],
            title="Открыть проект или список спрайтов",
        )
        if not file_path:
            return

        try:
            project, warnings, has_config = load_any_project(file_path)
            if not project.sprites and warnings:
                messagebox.showerror(
                    "Ошибка",
                    "Не удалось загрузить ни одного корректного спрайта:\n"
                    + "\n".join(warnings[:10]),
                )
                return

            self._record_undo()
            self.sprites = project.sprites
            if has_config:
                self._apply_export_config(project.export_config)
            self._refresh_tree()

            msg = f"Загружено спрайтов: {len(self.sprites)}"
            if warnings:
                msg += "\n\nПредупреждения:\n" + "\n".join(warnings[:8])
                messagebox.showwarning("Загружено с предупреждениями", msg)
            else:
                messagebox.showinfo("Успех", msg)
        except Exception as exc:
            messagebox.showerror("Ошибка", f"Не удалось открыть файл:\n{exc}")

    def add_sprite(self) -> None:
        file_paths = filedialog.askopenfilenames(
            title="Выберите один или несколько спрайтшитов PNG",
            filetypes=[("PNG Images", "*.png"), ("All Files", "*.*")],
        )
        if not file_paths:
            return

        try:
            cfg = self._read_export_config()
        except (tk.TclError, ValueError):
            cfg = ExportConfig()

        # Single file -> interactive editor dialog
        if len(file_paths) == 1:
            def on_added(entry: SpriteEntry) -> None:
                self._record_undo()
                self.sprites.append(entry)
                self._refresh_tree(select_index=len(self.sprites) - 1)

            SpriteEditorDialog(
                self.root, file_paths[0], self.cache, cfg, on_confirm=on_added, palette=self.palette
            )
            return

        # Multiple files -> batch add with automatic grid detection!
        paths_list = list(file_paths)

        def worker(progress_cb, cancel_event):
            new_entries: List[SpriteEntry] = []
            errors: List[str] = []
            total = len(paths_list)
            for i, fpath in enumerate(paths_list):
                if cancel_event.is_set():
                    raise InterruptedError()
                progress_cb(i + 1, total, f"Авто-анализ: {os.path.basename(fpath)}...")
                try:
                    img = self.cache.get(fpath)
                    r, c = detect_grid_heuristic(img, alpha_threshold=cfg.alpha_threshold)
                    new_entries.append(SpriteEntry(path=fpath, rows=r, cols=c, scale=1.0))
                except Exception as exc:
                    errors.append(f"{os.path.basename(fpath)}: {exc}")
            return new_entries, errors

        def on_batch_done(result) -> None:
            new_entries, errors = result
            if new_entries:
                self._record_undo()
                self.sprites.extend(new_entries)
                self._refresh_tree(select_index=len(self.sprites) - 1)
            msg = f"Пакетно добавлено спрайтов: {len(new_entries)} (сетка определена автоматически)."
            if errors:
                msg += "\n\nОшибки:\n" + "\n".join(errors[:6])
                messagebox.showwarning("Пакетное добавление", msg)
            else:
                messagebox.showinfo("Пакетное добавление", msg)

        run_with_progress(
            self.root, "Пакетное добавление PNG", worker, on_batch_done, cancellable=True, palette=self.palette
        )

    def edit_sprite(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите элемент для редактирования")
            return
        if len(selected) > 1:
            messagebox.showwarning("Внимание", "Выберите только один элемент")
            return

        index = self.tree.index(selected[0])
        entry = self.sprites[index]
        try:
            cfg = self._read_export_config()
        except (tk.TclError, ValueError):
            cfg = ExportConfig()

        def on_edited(updated: SpriteEntry) -> None:
            self._record_undo()
            self.sprites[index] = updated
            self._refresh_tree(select_index=index)

        SpriteEditorDialog(
            self.root,
            entry.path,
            self.cache,
            cfg,
            on_confirm=on_edited,
            existing_entry=entry,
            palette=self.palette,
        )

    def open_manual_scale_dialog(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите элемент для подгонки")
            return
        if len(selected) > 1:
            messagebox.showwarning("Внимание", "Выберите только один элемент для подгонки")
            return
        if len(self.sprites) < 2:
            messagebox.showwarning(
                "Внимание", "Для подгонки нужно как минимум два спрайтшита в списке."
            )
            return

        index = self.tree.index(selected[0])
        try:
            cfg = self._read_export_config()
        except (tk.TclError, ValueError):
            cfg = ExportConfig()

        def on_saved(tgt_idx: int, new_scale: float) -> None:
            self._record_undo()
            self.sprites[tgt_idx].scale = new_scale
            self._refresh_tree(select_index=tgt_idx)

        ScaleMatcherDialog(
            self.root,
            self.sprites,
            index,
            self.cache,
            cfg,
            on_save_scale=on_saved,
            palette=self.palette,
        )

    def delete_sprite(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите элемент для удаления")
            return

        self._record_undo()
        indices = sorted((self.tree.index(item) for item in selected), reverse=True)
        for index in indices:
            if 0 <= index < len(self.sprites):
                self.sprites.pop(index)
        self._refresh_tree()

    def calc_output_params(self) -> None:
        if not self.sprites:
            messagebox.showwarning("Внимание", "Список спрайтов пуст!")
            return
        try:
            cfg = self._read_export_config()
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("Ошибка", f"Некорректные параметры: {exc}")
            return

        sprites_snapshot = list(self.sprites)

        def worker(progress_cb, _cancel_event):
            return calculate_output_params(sprites_snapshot, cfg, self.cache, progress_cb=progress_cb)

        def on_done(res: dict) -> None:
            self.out_width_var.set(res["frame_width"])
            self.out_height_var.set(res["frame_height"])
            self.out_cols_var.set(res["cols"])
            if cfg.use_custom_rows:
                self.out_rows_var.set(res["rows"])
                messagebox.showinfo(
                    "Готово",
                    f"Параметры для 2D-сетки вычислены:\n"
                    f"Ширина кадра: {res['frame_width']} px\n"
                    f"Высота кадра: {res['frame_height']} px\n"
                    f"Столбцов: {res['cols']}\n"
                    f"Строк (на {res['total_frames']} кадров): {res['rows']}",
                )
            else:
                messagebox.showinfo(
                    "Готово",
                    f"Параметры успешно вычислены:\n"
                    f"Ширина кадра: {res['frame_width']} px\n"
                    f"Высота кадра: {res['frame_height']} px\n"
                    f"Макс. столбцов: {res['cols']}",
                )

        run_with_progress(
            self.root, "Вычисление размеров", worker, on_done, cancellable=False, palette=self.palette
        )

    def sync_scales(self) -> None:
        if len(self.sprites) < 2:
            messagebox.showwarning(
                "Внимание", "Для синхронизации нужно добавить как минимум 2 спрайтшита!"
            )
            return
        try:
            cfg = self._read_export_config()
        except (tk.TclError, ValueError):
            cfg = ExportConfig()

        sprites_snapshot = list(self.sprites)

        def worker(progress_cb, _cancel_event):
            return sync_sprite_scales(
                sprites_snapshot, self.cache, alpha_threshold=cfg.alpha_threshold, progress_cb=progress_cb
            )

        def on_done(updates) -> None:
            self._record_undo()
            for idx, new_scale in updates:
                if 0 <= idx < len(self.sprites):
                    self.sprites[idx].scale = new_scale
            self._refresh_tree()
            messagebox.showinfo(
                "Успех", f"Масштабы успешно синхронизированы для {len(updates)} спрайтшитов!"
            )

        run_with_progress(
            self.root, "Синхронизация масштабов", worker, on_done, cancellable=False, palette=self.palette
        )

    def _validate_and_check_size(self) -> Optional[ExportConfig]:
        if not self.sprites:
            messagebox.showwarning("Внимание", "Список спрайтов пуст!")
            return None
        try:
            cfg = self._read_export_config()
            num_rows = cfg.custom_rows if cfg.use_custom_rows else len(self.sprites)
            if cfg.frame_width <= 0 or cfg.frame_height <= 0 or cfg.cols <= 0 or num_rows <= 0:
                raise ValueError("Размеры, количество столбцов и строк должны быть больше 0")
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("Ошибка", f"Некорректные параметры вывода: {exc}")
            return None

        raw_w = cfg.frame_width * cfg.cols
        raw_h = cfg.frame_height * num_rows
        total_w = next_power_of_two(raw_w) if cfg.power_of_two else raw_w
        total_h = next_power_of_two(raw_h) if cfg.power_of_two else raw_h
        ram_mb = (total_w * total_h * 4) / (1024 * 1024)

        if total_w > MAX_SAFE_SIDE_PX or total_h > MAX_SAFE_SIDE_PX or ram_mb > MAX_SAFE_RAM_MB:
            if not messagebox.askyesno(
                "Предупреждение о размере",
                f"Итоговый спрайтшит очень большой: {total_w}x{total_h} px (~{ram_mb:.1f} МБ RAM).\n"
                f"Некоторые движки ограничивают текстуры до 4096 или 8192 px.\n\n"
                f"Продолжить?",
            ):
                return None
        return cfg

    def preview_atlas(self) -> None:
        cfg = self._validate_and_check_size()
        if cfg is None:
            return
        sprites_snapshot = list(self.sprites)

        def worker(progress_cb, cancel_event):
            return pack_atlas(
                sprites_snapshot, cfg, self.cache, progress_cb=progress_cb, cancel_event=cancel_event
            )

        def on_packed(res: PackResult) -> None:
            AtlasPreviewDialog(
                self.root,
                res,
                palette=self.palette,
                on_save_click=lambda packed: self._save_packed_result(packed, cfg),
            )

        run_with_progress(
            self.root, "Генерация превью атласа", worker, on_packed, cancellable=True, palette=self.palette
        )

    def _write_sidecar_exports(
        self, pack_res: PackResult, save_path: str, cfg: ExportConfig
    ) -> List[str]:
        generated: List[str] = []
        if self.exp_godot_var.get():
            generated.append(export_godot_tres(pack_res, save_path, cfg))
        if self.exp_unity_var.get():
            generated.append(export_unity_json(pack_res, save_path, cfg))
            if self.exp_unity_cs_var.get():
                generated.append(export_unity_importer_cs(os.path.dirname(save_path)))
        if self.exp_json_var.get():
            generated.append(export_universal_atlas_json(pack_res, save_path, cfg))
        return generated

    def _show_export_summary(
        self, res: PackResult, save_path: str, sidecars: List[str], size_tuple: tuple
    ) -> None:
        w, h = size_tuple
        summary = (
            f"Спрайтшит успешно экспортирован!\n\n"
            f"Размер PNG: {w}x{h} px | Кадров: {len(res.placements)}\n"
            f"PNG: {save_path}"
        )
        if sidecars:
            summary += "\n\nСозданы файлы метаданных:\n" + "\n".join(
                f"• {os.path.basename(p)}" for p in sidecars
            )

        notes = []
        if res.skipped_empty_count > 0:
            notes.append(f"• Пропущено пустых кадров: {res.skipped_empty_count}")
        if res.clipped_count > 0:
            notes.append(
                f"• {res.clipped_count} кадр(ов) вышли за границы ячейки {res.frame_width}x{res.frame_height} и были обрезаны."
            )
        if res.dropped_count > 0:
            notes.append(
                f"• {res.dropped_count} кадр(ов) не поместились в сетку {res.grid_cols}x{res.grid_rows}."
            )

        if res.clipped_count > 0 or res.dropped_count > 0:
            messagebox.showwarning(
                "Экспортировано с предупреждениями",
                summary + "\n\nВнимание:\n" + "\n".join(notes),
            )
        else:
            if notes:
                summary += "\n\n" + "\n".join(notes)
            messagebox.showinfo("Успех", summary)

    def _save_packed_result(self, res: PackResult, cfg: ExportConfig) -> None:
        save_path = filedialog.asksaveasfilename(
            title="Сохранить итоговый спрайтшит",
            defaultextension=".png",
            filetypes=[("PNG Images", "*.png")],
        )
        if not save_path:
            res.image.close()
            return
        try:
            size_tuple = res.image.size
            res.image.save(save_path, "PNG")
            sidecars = self._write_sidecar_exports(res, save_path, cfg)
            res.image.close()
            self._show_export_summary(res, save_path, sidecars, size_tuple)
        except Exception as exc:
            try:
                res.image.close()
            except Exception:
                pass
            messagebox.showerror("Ошибка", f"Ошибка при сохранении:\n{exc}")

    def save_sprite(self) -> None:
        cfg = self._validate_and_check_size()
        if cfg is None:
            return

        save_path = filedialog.asksaveasfilename(
            title="Сохранить итоговый спрайтшит",
            defaultextension=".png",
            filetypes=[("PNG Images", "*.png")],
        )
        if not save_path:
            return

        sprites_snapshot = list(self.sprites)

        def worker(progress_cb, cancel_event):
            pack_res = pack_atlas(
                sprites_snapshot, cfg, self.cache, progress_cb=progress_cb, cancel_event=cancel_event
            )
            progress_cb(1, 1, "Запись PNG и метаданных на диск...")
            size_tuple = pack_res.image.size
            pack_res.image.save(save_path, "PNG")
            sidecars = self._write_sidecar_exports(pack_res, save_path, cfg)
            pack_res.image.close()
            return pack_res, sidecars, size_tuple

        def on_done(payload) -> None:
            res, sidecars, size_tuple = payload
            self._show_export_summary(res, save_path, sidecars, size_tuple)

        run_with_progress(
            self.root, "Экспорт спрайтшита", worker, on_done, cancellable=True, palette=self.palette
        )


def run_app() -> None:
    root = tk.Tk()
    SpriteMergerApp(root)
    root.mainloop()
