from __future__ import annotations

import math
import threading
from typing import Callable, Dict, List, Optional, Tuple
from PIL import Image

from core.image_cache import SpriteImageCache
from core.image_processor import compose_cell, extract_frame, get_alpha_bbox, measure_sprite_bounds
from core.models import ExportConfig, FramePlacement, PackResult, SpriteEntry


ProgressCb = Callable[[int, int, str], None]


def next_power_of_two(value: int) -> int:
    if value <= 1:
        return 1
    return 1 << (value - 1).bit_length()


def calculate_output_params(
    sprites: List[SpriteEntry],
    config: ExportConfig,
    cache: SpriteImageCache,
    progress_cb: Optional[ProgressCb] = None,
) -> Dict[str, int]:
    """Compute recommended frame width, height, cols, and rows for current sprite list."""
    global_max_w = 0.0
    global_max_h = 0.0
    max_cols = 0
    total_all_frames = 0
    total_sprites = len(sprites)

    for idx, entry in enumerate(sprites):
        if progress_cb:
            progress_cb(idx, total_sprites, f"Анализ: {entry.display_name}...")
        w, h, non_empty = measure_sprite_bounds(
            entry, cache, alpha_threshold=config.alpha_threshold
        )
        frame_count = (
            non_empty if config.skip_empty_frames else len(entry.effective_frame_indices())
        )
        max_cols = max(max_cols, frame_count)
        total_all_frames += frame_count
        global_max_w = max(global_max_w, w)
        global_max_h = max(global_max_h, h)

    if progress_cb:
        progress_cb(total_sprites, total_sprites, "Готово")

    if global_max_w <= 0 or global_max_h <= 0:
        raise ValueError("Не удалось вычислить размеры. Возможно, спрайты пустые.")

    # Use user padding (auto-adapt only if padding would exceed small sprites absurdly)
    pad = config.padding
    new_w = int(math.ceil(global_max_w + pad))
    new_h = int(math.ceil(global_max_h + pad))

    if config.use_custom_rows:
        cols = config.cols if config.cols > 0 else max(1, max_cols)
        rows = max(1, math.ceil(total_all_frames / cols))
    else:
        cols = max(1, max_cols)
        rows = max(1, len(sprites))

    return {
        "frame_width": new_w,
        "frame_height": new_h,
        "cols": cols,
        "rows": rows,
        "total_frames": total_all_frames,
    }


def sync_sprite_scales(
    sprites: List[SpriteEntry],
    cache: SpriteImageCache,
    alpha_threshold: int = 0,
    ref_index: int = 0,
    progress_cb: Optional[ProgressCb] = None,
) -> List[Tuple[int, float]]:
    """Compute scales for all sprites relative to sprites[ref_index] max useful height."""
    if len(sprites) < 2:
        raise ValueError("Для синхронизации нужно как минимум 2 спрайтшита")

    ref_entry = sprites[ref_index]
    _, ref_h, _ = measure_sprite_bounds(
        ref_entry, cache, alpha_threshold=alpha_threshold
    )
    if ref_h <= 0:
        raise ValueError("Эталонный спрайтшит пустой или некорректный")

    updates: List[Tuple[int, float]] = []
    total = len(sprites)
    for i, entry in enumerate(sprites):
        if i == ref_index:
            continue
        if progress_cb:
            progress_cb(i, total, f"Синхронизация: {entry.display_name}...")
        _, curr_h, _ = measure_sprite_bounds(
            entry, cache, alpha_threshold=alpha_threshold, scale_override=1.0
        )
        if curr_h > 0:
            new_scale = round(ref_h / curr_h, 3)
            updates.append((i, new_scale))

    if progress_cb:
        progress_cb(total, total, "Готово")

    return updates


def pack_atlas(
    sprites: List[SpriteEntry],
    config: ExportConfig,
    cache: SpriteImageCache,
    progress_cb: Optional[ProgressCb] = None,
    cancel_event: Optional[threading.Event] = None,
) -> PackResult:
    """Assemble the final RGBA sprite atlas and exact frame placement metadata."""
    if not sprites:
        raise ValueError("Список спрайтов пуст")

    out_w = int(config.frame_width)
    out_h = int(config.frame_height)
    out_cols = int(config.cols)
    use_grid_layout = bool(config.use_custom_rows)
    num_rows = int(config.custom_rows) if use_grid_layout else len(sprites)

    if out_w <= 0 or out_h <= 0 or out_cols <= 0 or num_rows <= 0:
        raise ValueError("Размеры, количество столбцов и строк должны быть больше 0")

    raw_w = out_w * out_cols
    raw_h = out_h * num_rows
    canvas_w = next_power_of_two(raw_w) if config.power_of_two else raw_w
    canvas_h = next_power_of_two(raw_h) if config.power_of_two else raw_h

    result_img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    placements: List[FramePlacement] = []
    clipped_cells: List[Tuple[int, int]] = []
    clipped_count = 0
    dropped_count = 0
    skipped_empty_count = 0

    global_frame_idx = 0
    max_grid_slots = out_cols * num_rows
    total_work = sum(len(s.effective_frame_indices()) for s in sprites)
    done_work = 0

    # Ensure unique animation names when exporting metadata
    used_names: Dict[str, int] = {}

    for sprite_idx, entry in enumerate(sprites):
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Операция отменена пользователем")

        base_name = entry.display_name
        count_seen = used_names.get(base_name, 0)
        used_names[base_name] = count_seen + 1
        anim_name = base_name if count_seen == 0 else f"{base_name}_{count_seen + 1}"

        frame_indices = entry.effective_frame_indices()

        if use_grid_layout and global_frame_idx >= max_grid_slots:
            dropped_count += len(frame_indices)
            done_work += len(frame_indices)
            continue

        img = cache.get(entry.path)
        placed_in_row = 0

        for src_idx in frame_indices:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Операция отменена пользователем")

            done_work += 1
            if progress_cb:
                progress_cb(done_work, max(1, total_work), f"Сборка: {anim_name} (кадр {src_idx + 1})")

            frame_img = extract_frame(
                img,
                entry,
                src_idx,
                resample=config.resample,
                alpha_threshold=config.alpha_threshold,
                clean_alpha_noise=config.clean_alpha_noise,
            )
            bbox = get_alpha_bbox(frame_img, alpha_threshold=config.alpha_threshold)
            is_empty = bbox is None

            if is_empty and config.skip_empty_frames:
                skipped_empty_count += 1
                continue

            if use_grid_layout:
                if global_frame_idx >= max_grid_slots:
                    dropped_count += 1
                    continue
                out_row_idx = global_frame_idx // out_cols
                out_col_idx = global_frame_idx % out_cols
                global_frame_idx += 1
            else:
                if placed_in_row >= out_cols:
                    dropped_count += 1
                    continue
                out_row_idx = sprite_idx
                out_col_idx = placed_in_row

            cell, was_clipped, _ = compose_cell(
                frame_img,
                out_w=out_w,
                out_h=out_h,
                anchor=config.anchor,
                bottom_margin=config.bottom_margin,
                offset_x=entry.offset_x,
                offset_y=entry.offset_y,
                alpha_threshold=config.alpha_threshold,
            )

            px = out_col_idx * out_w
            py = out_row_idx * out_h
            result_img.paste(cell, (px, py))

            if was_clipped:
                clipped_count += 1
                clipped_cells.append((out_row_idx, out_col_idx))

            placements.append(
                FramePlacement(
                    animation_name=anim_name,
                    sprite_index=sprite_idx,
                    frame_in_anim=placed_in_row,
                    source_frame_idx=src_idx,
                    grid_row=out_row_idx,
                    grid_col=out_col_idx,
                    x=px,
                    y=py,
                    width=out_w,
                    height=out_h,
                    fps=entry.fps,
                    loop=entry.loop,
                    clipped=was_clipped,
                    is_empty=is_empty,
                )
            )
            placed_in_row += 1

    return PackResult(
        image=result_img,
        placements=placements,
        frame_width=out_w,
        frame_height=out_h,
        grid_cols=out_cols,
        grid_rows=num_rows,
        clipped_count=clipped_count,
        dropped_count=dropped_count,
        skipped_empty_count=skipped_empty_count,
        clipped_cells=clipped_cells,
    )
