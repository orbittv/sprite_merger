from __future__ import annotations

import math
from typing import Callable, Optional, Tuple
from PIL import Image

from core.image_cache import SpriteImageCache
from core.models import SpriteEntry


_RESAMPLE_MAP = {
    "lanczos": Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS,
    "nearest": Image.Resampling.NEAREST if hasattr(Image, "Resampling") else Image.NEAREST,
    "bicubic": Image.Resampling.BICUBIC if hasattr(Image, "Resampling") else Image.BICUBIC,
    "bilinear": Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR,
}
_FLIP_LR = (
    Image.Transpose.FLIP_LEFT_RIGHT
    if hasattr(Image, "Transpose")
    else Image.FLIP_LEFT_RIGHT
)


def get_resample_filter(name: str):
    return _RESAMPLE_MAP.get(name.lower(), _RESAMPLE_MAP["lanczos"])


def load_rgba_image(path: str) -> Image.Image:
    """Safely open an image as RGBA and close its underlying file handle immediately."""
    with Image.open(path) as raw:
        return raw.convert("RGBA")


def get_alpha_bbox(
    img: Image.Image, alpha_threshold: int = 0
) -> Optional[Tuple[int, int, int, int]]:
    """Return bounding box of pixels whose alpha >= max(1, alpha_threshold)."""
    alpha = img.getchannel("A")
    threshold = max(0, min(255, int(alpha_threshold)))
    if threshold > 1:
        lut = [0 if i < threshold else 255 for i in range(256)]
        alpha = alpha.point(lut)
    return alpha.getbbox()


def strip_alpha_noise(img: Image.Image, alpha_threshold: int) -> Image.Image:
    """Zero out pixels whose alpha < alpha_threshold so dirty halo noise is removed."""
    threshold = max(0, min(255, int(alpha_threshold)))
    if threshold <= 1:
        return img
    alpha = img.getchannel("A")
    lut = [0 if i < threshold else i for i in range(256)]
    cleaned_alpha = alpha.point(lut)
    out = img.copy()
    out.putalpha(cleaned_alpha)
    return out


def slice_frame(img: Image.Image, rows: int, cols: int, frame_idx: int) -> Image.Image:
    """Crop a single frame using exact proportional bounds (no cumulative rounding drift)."""
    if rows <= 0 or cols <= 0:
        raise ValueError("Количество строк и столбцов должно быть больше 0")
    if cols > img.width or rows > img.height:
        raise ValueError(
            f"Сетка {cols}x{rows} превышает размер изображения {img.width}x{img.height}"
        )
    s_col = frame_idx % cols
    s_row = frame_idx // cols
    x0 = round(s_col * img.width / cols)
    y0 = round(s_row * img.height / rows)
    x1 = round((s_col + 1) * img.width / cols)
    y1 = round((s_row + 1) * img.height / rows)
    x1 = max(x0 + 1, min(img.width, x1))
    y1 = max(y0 + 1, min(img.height, y1))
    return img.crop((x0, y0, x1, y1))


def scale_frame(
    frame_img: Image.Image, scale: float, resample: str = "lanczos"
) -> Image.Image:
    """Safely resize a frame guaranteeing at least 1x1 dimensions."""
    if scale <= 0 or math.isnan(scale) or math.isinf(scale):
        raise ValueError("Коэффициент масштаба должен быть положительным числом")
    if math.isclose(scale, 1.0, rel_tol=1e-9, abs_tol=1e-9):
        return frame_img
    new_w = max(1, round(frame_img.width * scale))
    new_h = max(1, round(frame_img.height * scale))
    return frame_img.resize((new_w, new_h), get_resample_filter(resample))


def extract_frame(
    img: Image.Image,
    entry: SpriteEntry,
    frame_idx: int,
    scale_override: Optional[float] = None,
    resample: str = "lanczos",
    alpha_threshold: int = 0,
    clean_alpha_noise: bool = False,
) -> Image.Image:
    """Unified single-frame pipeline: slice -> optional flip -> scale -> optional denoise."""
    frame = slice_frame(img, entry.rows, entry.cols, frame_idx)
    if entry.flip_h:
        frame = frame.transpose(_FLIP_LR)
    target_scale = entry.scale if scale_override is None else scale_override
    frame = scale_frame(frame, target_scale, resample=resample)
    if clean_alpha_noise and alpha_threshold > 1:
        frame = strip_alpha_noise(frame, alpha_threshold)
    return frame


def compute_safe_margin(cell_height: int, bottom_margin: int) -> int:
    """Ensure bottom margin never exceeds cell height."""
    margin = max(0, int(bottom_margin))
    if cell_height <= margin * 2 and cell_height > 0:
        return min(margin, max(0, cell_height // 10))
    return min(margin, max(0, cell_height - 1))


def compose_cell(
    frame_img: Image.Image,
    out_w: int,
    out_h: int,
    anchor: str = "bottom_center",
    bottom_margin: int = 20,
    offset_x: int = 0,
    offset_y: int = 0,
    alpha_threshold: int = 0,
) -> Tuple[Image.Image, bool, Optional[Tuple[int, int, int, int]]]:
    """Render a frame into an isolated (out_w x out_h) cell with anchor, offset, and clipping check."""
    cell = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    bbox = get_alpha_bbox(frame_img, alpha_threshold=alpha_threshold)
    clipped = False

    if bbox:
        bbox_w = bbox[2] - bbox[0]
        bbox_h = bbox[3] - bbox[1]
        if anchor == "bottom_center":
            margin = compute_safe_margin(out_h, bottom_margin)
            pos_x = (out_w - bbox_w) // 2 - bbox[0]
            pos_y = out_h - margin - bbox[3]
        elif anchor == "center":
            pos_x = (out_w - bbox_w) // 2 - bbox[0]
            pos_y = (out_h - bbox_h) // 2 - bbox[1]
        elif anchor == "top_center":
            margin = compute_safe_margin(out_h, bottom_margin)
            pos_x = (out_w - bbox_w) // 2 - bbox[0]
            pos_y = margin - bbox[1]
        else:  # "none"
            pos_x = (out_w - frame_img.width) // 2
            pos_y = (out_h - frame_img.height) // 2

        pos_x += int(offset_x)
        pos_y += int(offset_y)

        left = pos_x + bbox[0]
        top = pos_y + bbox[1]
        right = pos_x + bbox[2]
        bottom = pos_y + bbox[3]
        if left < 0 or top < 0 or right > out_w or bottom > out_h:
            clipped = True
    else:
        pos_x = (out_w - frame_img.width) // 2 + int(offset_x)
        pos_y = (out_h - frame_img.height) // 2 + int(offset_y)

    cell.paste(frame_img, (pos_x, pos_y), frame_img)
    return cell, clipped, bbox


def measure_sprite_bounds(
    entry: SpriteEntry,
    cache: SpriteImageCache,
    alpha_threshold: int = 0,
    scale_override: Optional[float] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Tuple[float, float, int]:
    """Return (max_useful_w, max_useful_h, non_empty_count) across entry's effective frames."""
    try:
        img = cache.get(entry.path)
    except Exception:
        return 0.0, 0.0, 0

    scale = entry.scale if scale_override is None else scale_override
    indices = entry.effective_frame_indices()
    max_w = 0
    max_h = 0
    non_empty = 0
    total = len(indices)

    for idx_pos, frame_idx in enumerate(indices):
        frame = slice_frame(img, entry.rows, entry.cols, frame_idx)
        bbox = get_alpha_bbox(frame, alpha_threshold=alpha_threshold)
        if bbox:
            non_empty += 1
            w = bbox[2] - bbox[0]
            h = bbox[3] - bbox[1]
            if w > max_w:
                max_w = w
            if h > max_h:
                max_h = h
        if progress_cb:
            progress_cb(idx_pos + 1, total)

    return max_w * scale, max_h * scale, non_empty


def detect_grid_heuristic(
    img: Image.Image, alpha_threshold: int = 10, max_div: int = 12
) -> Tuple[int, int]:
    """Estimate (rows, cols) by scoring empty alpha seams along uniform grid divisions."""
    w, h = img.size
    if w < 16 or h < 16:
        return 1, 1

    # Downscale very large sheets for fast seam scanning
    max_scan = 512
    scale = min(1.0, max_scan / max(w, h))
    scan_w = max(1, round(w * scale))
    scan_h = max(1, round(h * scale))
    alpha = img.getchannel("A")
    if scale < 1.0:
        alpha = alpha.resize((scan_w, scan_h), _RESAMPLE_MAP["bilinear"])

    raw = alpha.tobytes()
    thr = max(1, int(alpha_threshold))

    # Build column and row occupancy counts
    col_occ = [0] * scan_w
    row_occ = [0] * scan_h
    for y in range(scan_h):
        row_start = y * scan_w
        r_count = 0
        for x in range(scan_w):
            if raw[row_start + x] >= thr:
                col_occ[x] += 1
                r_count += 1
        row_occ[y] = r_count

    def best_divisions(occ: list[int], total_len: int, orig_len: int) -> int:
        best_n = 1
        best_score = 0.0
        for n in range(2, min(max_div, total_len // 4) + 1):
            seam_emptiness = 0.0
            non_empty_cells = 0
            for k in range(1, n):
                pos = round(k * total_len / n)
                band = occ[max(0, pos - 1) : min(total_len, pos + 2)]
                min_band = min(band) if band else 0
                if min_band == 0:
                    seam_emptiness += 1.0
                else:
                    # Penalize cutting straight through solid opaque pixels
                    seam_emptiness -= 0.5
            for k in range(n):
                c0 = round(k * total_len / n)
                c1 = round((k + 1) * total_len / n)
                if any(occ[c0:c1]):
                    non_empty_cells += 1

            # Require at least 2 occupied cells and clean seams
            if non_empty_cells < 2:
                continue
            avg_seam = seam_emptiness / (n - 1)
            divisible_bonus = 0.15 if (orig_len % n == 0) else 0.0
            # Slight preference for higher division if seams are perfectly empty
            score = avg_seam + divisible_bonus + (0.02 * n if avg_seam >= 0.99 else 0.0)
            if avg_seam >= 0.75 and score > best_score:
                best_score = score
                best_n = n
        return best_n

    est_cols = best_divisions(col_occ, scan_w, w)
    est_rows = best_divisions(row_occ, scan_h, h)
    return est_rows, est_cols
