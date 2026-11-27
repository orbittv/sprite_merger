import os
import tempfile
import unittest
from PIL import Image, ImageDraw

from core.atlas_packer import calculate_output_params, next_power_of_two, pack_atlas, sync_sprite_scales
from core.image_cache import SpriteImageCache
from core.image_processor import (
    compose_cell,
    detect_grid_heuristic,
    extract_frame,
    get_alpha_bbox,
    load_rgba_image,
    scale_frame,
    slice_frame,
)
from core.models import ExportConfig, ProjectData, SpriteEntry
from core.project_io import load_any_project, load_sprites_csv, save_project_json, save_sprites_csv


class TestCoreV2(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache = SpriteImageCache(max_items=8)

    def tearDown(self):
        self.cache.clear()
        self.tmpdir.cleanup()

    def _save_img(self, name, img):
        path = os.path.join(self.tmpdir.name, name)
        img.save(path, "PNG")
        return path

    def _make_grid_sheet(self, name, rows, cols, cell_w=40, cell_h=40, empty_last=0, noise_alpha=0):
        img = Image.new("RGBA", (cols * cell_w, rows * cell_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        total = rows * cols
        for idx in range(total - empty_last):
            c = idx % cols
            r = idx // cols
            x0 = c * cell_w + 10
            y0 = r * cell_h + 10
            x1 = (c + 1) * cell_w - 11
            y1 = (r + 1) * cell_h - 6
            draw.rectangle((x0, y0, x1, y1), fill=(200, 50, 50, 255))
            if noise_alpha > 0:
                # Dirty pixel in top-left corner of cell
                img.putpixel((c * cell_w + 1, r * cell_h + 1), (255, 255, 255, noise_alpha))
        return self._save_img(name, img)

    def test_cache_loads_closes_and_invalidates_on_change(self):
        path = self._make_grid_sheet("a.png", 1, 2)
        img1 = self.cache.get(path)
        img2 = self.cache.get(path)
        self.assertIs(img1, img2)
        self.assertEqual(len(self.cache), 1)

        # File handle must not be locked on Windows
        img_new = Image.new("RGBA", (120, 60), (0, 255, 0, 255))
        img_new.save(path, "PNG")
        img3 = self.cache.get(path)
        self.assertEqual(img3.size, (120, 60))

    def test_alpha_threshold_ignores_dirty_pixels(self):
        path = self._make_grid_sheet("dirty.png", 1, 1, cell_w=60, cell_h=60, noise_alpha=4)
        img = load_rgba_image(path)
        bbox_raw = get_alpha_bbox(img, alpha_threshold=0)
        bbox_clean = get_alpha_bbox(img, alpha_threshold=10)
        self.assertEqual(bbox_raw[0], 1)  # Dirty pixel dragged bbox left to x=1
        self.assertEqual(bbox_clean[0], 10)  # Clean bbox starts at actual sprite x=10
        img.close()

    def test_flip_h_and_frame_range_and_skip_empty(self):
        path = self._make_grid_sheet("anim.png", 2, 2, cell_w=40, cell_h=40, empty_last=1)
        # Put an asymmetric blue dot on left side of frame 0 to verify Flip H
        img = load_rgba_image(path)
        img.putpixel((10, 20), (0, 0, 255, 255))
        img.save(path, "PNG")
        img.close()

        entry = SpriteEntry(
            path=path, rows=2, cols=2, scale=1.0, flip_h=True, frame_start=1, frame_end=4
        )
        cfg = ExportConfig(
            frame_width=40,
            frame_height=40,
            cols=2,
            use_custom_rows=True,
            custom_rows=2,
            skip_empty_frames=True,
            alpha_threshold=10,
        )
        res = pack_atlas([entry], cfg, self.cache)
        self.assertEqual(len(res.placements), 3)
        self.assertEqual(res.skipped_empty_count, 1)
        self.assertEqual(res.dropped_count, 0)
        # Check horizontal flip worked on extracted frame
        flipped_frame = extract_frame(self.cache.get(path), entry, 0)
        self.assertEqual(flipped_frame.getpixel((29, 20)), (0, 0, 255, 255))
        res.image.close()

    def test_compose_cell_anchors_and_offsets(self):
        frame = Image.new("RGBA", (20, 20), (255, 0, 0, 255))
        cell_c, clip_c, _ = compose_cell(frame, 60, 60, anchor="center", offset_x=5, offset_y=-3)
        self.assertFalse(clip_c)
        bbox = get_alpha_bbox(cell_c)
        self.assertEqual(bbox, (25, 17, 45, 37))

        cell_t, clip_t, _ = compose_cell(frame, 60, 60, anchor="top_center", bottom_margin=6)
        self.assertFalse(clip_t)
        self.assertEqual(get_alpha_bbox(cell_t)[1], 6)

    def test_pot_atlas_and_clipping_isolation(self):
        path = self._make_grid_sheet("big.png", 1, 2, cell_w=80, cell_h=80)
        entry = SpriteEntry(path=path, rows=1, cols=2, scale=1.5)
        cfg = ExportConfig(
            frame_width=50,
            frame_height=50,
            cols=2,
            power_of_two=True,
        )
        res = pack_atlas([entry], cfg, self.cache)
        self.assertEqual(res.image.size, (next_power_of_two(100), next_power_of_two(50)))
        self.assertEqual(res.image.size, (128, 64))
        self.assertEqual(res.clipped_count, 2)
        res.image.close()

    def test_sync_scales_and_calc_params_grid_mode(self):
        p1 = self._make_grid_sheet("idle.png", 1, 2, cell_w=50, cell_h=100)
        p2 = self._make_grid_sheet("run.png", 2, 2, cell_w=50, cell_h=50)
        sprites = [
            SpriteEntry(path=p1, rows=1, cols=2, scale=1.0),
            SpriteEntry(path=p2, rows=2, cols=2, scale=1.0),
        ]
        updates = sync_sprite_scales(sprites, self.cache, alpha_threshold=10)
        self.assertEqual(len(updates), 1)
        idx, new_scale = updates[0]
        self.assertEqual(idx, 1)
        self.assertGreater(new_scale, 2.0)

        cfg = ExportConfig(use_custom_rows=True, cols=3, padding=20)
        params = calculate_output_params(sprites, cfg, self.cache)
        self.assertEqual(params["total_frames"], 6)
        self.assertEqual(params["cols"], 3)
        self.assertEqual(params["rows"], 2)

    def test_auto_detect_grid_heuristic(self):
        path = self._make_grid_sheet("sheet3x4.png", rows=3, cols=4, cell_w=48, cell_h=48)
        img = load_rgba_image(path)
        est_r, est_c = detect_grid_heuristic(img, alpha_threshold=10)
        img.close()
        self.assertEqual((est_r, est_c), (3, 4))

    def test_json_and_csv_roundtrip(self):
        p1 = self._make_grid_sheet("hero.png", 2, 3)
        proj = ProjectData(
            sprites=[
                SpriteEntry(
                    path=p1,
                    rows=2,
                    cols=3,
                    scale=1.25,
                    name="hero_walk",
                    flip_h=True,
                    offset_x=-4,
                    offset_y=2,
                    frame_start=2,
                    frame_end=5,
                    fps=15.0,
                    loop=False,
                )
            ],
            export_config=ExportConfig(
                frame_width=128,
                frame_height=128,
                cols=4,
                use_custom_rows=True,
                custom_rows=2,
                anchor="center",
                bottom_margin=10,
                alpha_threshold=16,
                clean_alpha_noise=True,
                resample="nearest",
                skip_empty_frames=True,
                power_of_two=True,
            ),
        )
        json_path = os.path.join(self.tmpdir.name, "proj.json")
        save_project_json(json_path, proj)
        loaded_proj, warns, has_cfg = load_any_project(json_path)
        self.assertTrue(has_cfg)
        self.assertEqual(warns, [])
        self.assertEqual(len(loaded_proj.sprites), 1)
        s = loaded_proj.sprites[0]
        self.assertEqual(s.name, "hero_walk")
        self.assertTrue(s.flip_h)
        self.assertEqual((s.offset_x, s.offset_y), (-4, 2))
        self.assertEqual((s.frame_start, s.frame_end), (2, 5))
        self.assertEqual(loaded_proj.export_config.resample, "nearest")
        self.assertTrue(loaded_proj.export_config.power_of_two)

        # Legacy CSV compatibility
        csv_path = os.path.join(self.tmpdir.name, "legacy.csv")
        save_sprites_csv(csv_path, proj.sprites)
        csv_sprites, csv_warns = load_sprites_csv(csv_path)
        self.assertEqual(csv_warns, [])
        self.assertEqual(len(csv_sprites), 1)
        self.assertEqual(csv_sprites[0].scale, 1.25)

    def test_slice_and_scale_validation(self):
        img = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
        self.assertEqual(
            sum(slice_frame(img, 1, 3, i).width for i in range(3)),
            100,
        )
        with self.assertRaises(ValueError):
            scale_frame(img, 0)
        self.assertEqual(scale_frame(img, 0.0001).size, (1, 1))


if __name__ == "__main__":
    unittest.main()
