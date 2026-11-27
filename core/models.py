from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from typing import Any, List, Optional, Tuple
from PIL import Image


VALID_ANCHORS = ("bottom_center", "center", "top_center", "none")
VALID_RESAMPLES = ("lanczos", "nearest", "bicubic", "bilinear")


def sanitize_anim_name(raw_name: str, fallback: str = "anim") -> str:
    """Return a clean animation identifier suitable for Godot/Unity."""
    cleaned = "".join(
        ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in raw_name.strip()
    )
    cleaned = cleaned.strip("_")
    return cleaned or fallback


@dataclass
class SpriteEntry:
    path: str
    rows: int = 1
    cols: int = 1
    scale: float = 1.0
    name: str = ""
    flip_h: bool = False
    offset_x: int = 0
    offset_y: int = 0
    frame_start: int = 1
    frame_end: Optional[int] = None
    fps: float = 12.0
    loop: bool = True

    def __post_init__(self) -> None:
        self.rows = max(1, int(self.rows))
        self.cols = max(1, int(self.cols))
        self.scale = float(self.scale)
        if self.scale <= 0:
            raise ValueError("Масштаб должен быть больше 0")
        self.offset_x = int(self.offset_x)
        self.offset_y = int(self.offset_y)
        self.flip_h = bool(self.flip_h)
        self.frame_start = max(1, int(self.frame_start))
        if self.frame_end is not None:
            self.frame_end = max(self.frame_start, int(self.frame_end))
        self.fps = max(0.1, float(self.fps))
        self.loop = bool(self.loop)
        if not self.name:
            stem = os.path.splitext(os.path.basename(self.path))[0]
            self.name = sanitize_anim_name(stem, "sprite")

    @property
    def total_grid_frames(self) -> int:
        return self.rows * self.cols

    @property
    def display_name(self) -> str:
        return self.name or os.path.splitext(os.path.basename(self.path))[0]

    def effective_frame_indices(self) -> List[int]:
        """Return 0-based frame indices selected by [frame_start, frame_end]."""
        total = self.total_grid_frames
        start_idx = max(0, min(total - 1, self.frame_start - 1))
        end_idx = (
            total - 1
            if self.frame_end is None
            else max(start_idx, min(total - 1, self.frame_end - 1))
        )
        return list(range(start_idx, end_idx + 1))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SpriteEntry":
        return cls(
            path=str(data["path"]),
            rows=int(data.get("rows", 1)),
            cols=int(data.get("cols", 1)),
            scale=float(data.get("scale", 1.0)),
            name=str(data.get("name", "")),
            flip_h=bool(data.get("flip_h", False)),
            offset_x=int(data.get("offset_x", 0)),
            offset_y=int(data.get("offset_y", 0)),
            frame_start=int(data.get("frame_start", 1)),
            frame_end=(
                int(data["frame_end"])
                if data.get("frame_end") not in (None, "", 0)
                else None
            ),
            fps=float(data.get("fps", 12.0)),
            loop=bool(data.get("loop", True)),
        )


@dataclass
class ExportConfig:
    frame_width: int = 560
    frame_height: int = 740
    cols: int = 16
    use_custom_rows: bool = False
    custom_rows: int = 1
    anchor: str = "bottom_center"
    bottom_margin: int = 20
    padding: int = 40
    alpha_threshold: int = 10
    clean_alpha_noise: bool = False
    resample: str = "lanczos"
    skip_empty_frames: bool = False
    power_of_two: bool = False
    unity_ppu: int = 100
    godot_res_dir: str = "res://assets/sprites/"

    def __post_init__(self) -> None:
        if self.anchor not in VALID_ANCHORS:
            self.anchor = "bottom_center"
        if self.resample not in VALID_RESAMPLES:
            self.resample = "lanczos"
        self.alpha_threshold = max(0, min(255, int(self.alpha_threshold)))
        self.bottom_margin = max(0, int(self.bottom_margin))
        self.padding = max(0, int(self.padding))
        self.unity_ppu = max(1, int(self.unity_ppu))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExportConfig":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class ProjectData:
    sprites: List[SpriteEntry] = field(default_factory=list)
    export_config: ExportConfig = field(default_factory=ExportConfig)
    version: int = 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "export_config": self.export_config.to_dict(),
            "sprites": [s.to_dict() for s in self.sprites],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectData":
        cfg = ExportConfig.from_dict(data.get("export_config", {}))
        sprites = [SpriteEntry.from_dict(item) for item in data.get("sprites", [])]
        return cls(
            sprites=sprites,
            export_config=cfg,
            version=int(data.get("version", 2)),
        )


@dataclass
class FramePlacement:
    animation_name: str
    sprite_index: int
    frame_in_anim: int
    source_frame_idx: int
    grid_row: int
    grid_col: int
    x: int
    y: int
    width: int
    height: int
    fps: float
    loop: bool
    clipped: bool
    is_empty: bool


@dataclass
class PackResult:
    image: Image.Image
    placements: List[FramePlacement]
    frame_width: int
    frame_height: int
    grid_cols: int
    grid_rows: int
    clipped_count: int
    dropped_count: int
    skipped_empty_count: int
    clipped_cells: List[Tuple[int, int]]  # (grid_row, grid_col)
