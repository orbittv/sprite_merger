import json
import os
import tempfile
import unittest
from PIL import Image, ImageDraw

from core.atlas_packer import pack_atlas
from core.exporters import (
    compute_normalized_pivot,
    export_godot_tres,
    export_unity_importer_cs,
    export_unity_json,
    export_universal_atlas_json,
)
from core.history import HistoryManager
from core.image_cache import SpriteImageCache
from core.models import ExportConfig, SpriteEntry


class TestExportersAndHistory(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache = SpriteImageCache(max_items=8)

    def tearDown(self):
        self.cache.clear()
        self.tmpdir.cleanup()

    def _make_sheet(self, name, rows, cols, cell_w=40, cell_h=60):
        img = Image.new("RGBA", (cols * cell_w, rows * cell_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        for i in range(rows * cols):
            c = i % cols
            r = i // cols
            draw.rectangle(
                (c * cell_w + 8, r * cell_h + 8, (c + 1) * cell_w - 8, (r + 1) * cell_h - 6),
                fill=(100, 180, 255, 255),
            )
        path = os.path.join(self.tmpdir.name, name)
        img.save(path, "PNG")
        return path

    def test_godot4_tres_export_structure(self):
        p_idle = self._make_sheet("idle.png", 1, 2)
        p_run = self._make_sheet("run.png", 1, 3)
        sprites = [
            SpriteEntry(path=p_idle, rows=1, cols=2, name="idle", fps=8.0, loop=True),
            SpriteEntry(path=p_run, rows=1, cols=3, name="run", fps=14.0, loop=False),
        ]
        cfg = ExportConfig(
            frame_width=64,
            frame_height=80,
            cols=3,
            godot_res_dir="res://sprites/hero",
        )
        res = pack_atlas(sprites, cfg, self.cache)
        png_path = os.path.join(self.tmpdir.name, "hero_atlas.png")
        res.image.save(png_path, "PNG")

        tres_path = export_godot_tres(res, png_path, cfg)
        res.image.close()

        self.assertTrue(os.path.exists(tres_path))
        with open(tres_path, "r", encoding="utf-8") as f:
            txt = f.read()

        # 1 ext + 5 sub_resources + 1 resource = 7 load_steps
        self.assertIn('[gd_resource type="SpriteFrames" load_steps=7 format=3]', txt)
        self.assertIn('path="res://sprites/hero/hero_atlas.png"', txt)
        self.assertIn('region = Rect2(0, 0, 64, 80)', txt)
        self.assertIn('region = Rect2(128, 80, 64, 80)', txt)
        self.assertIn('"name": &"idle"', txt)
        self.assertIn('"speed": 8.00', txt)
        self.assertIn('"loop": true', txt)
        self.assertIn('"name": &"run"', txt)
        self.assertIn('"speed": 14.00', txt)
        self.assertIn('"loop": false', txt)

    def test_unity_json_bottom_left_coords_and_cs_importer(self):
        p_idle = self._make_sheet("idle.png", 1, 2)
        p_atk = self._make_sheet("attack.png", 1, 2)
        sprites = [
            SpriteEntry(path=p_idle, rows=1, cols=2, name="idle", fps=10.0, loop=True),
            SpriteEntry(path=p_atk, rows=1, cols=2, name="attack", fps=16.0, loop=False),
        ]
        cfg = ExportConfig(
            frame_width=100,
            frame_height=100,
            cols=2,
            anchor="bottom_center",
            bottom_margin=20,
            resample="nearest",
            unity_ppu=64,
        )
        res = pack_atlas(sprites, cfg, self.cache)
        # Atlas is 200x200 (2 cols x 2 rows)
        png_path = os.path.join(self.tmpdir.name, "knight.png")
        res.image.save(png_path, "PNG")

        unity_json_path = export_unity_json(res, png_path, cfg)
        cs_path = export_unity_importer_cs(self.tmpdir.name)
        uni_path = export_universal_atlas_json(res, png_path, cfg)
        res.image.close()

        with open(unity_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.assertEqual(data["pixelsPerUnit"], 64)
        self.assertEqual(data["filterMode"], "Point")
        self.assertEqual(data["pivot"], {"x": 0.5, "y": 0.2})
        self.assertEqual(len(data["sprites"]), 4)
        # Row 0 (top in PNG: y=0, h=100) -> Unity bottom-left y = 200 - (0 + 100) = 100
        self.assertEqual(data["sprites"][0]["name"], "idle_000")
        self.assertEqual(data["sprites"][0]["rect"]["y"], 100)
        # Row 1 (bottom in PNG: y=100, h=100) -> Unity bottom-left y = 200 - (100 + 100) = 0
        self.assertEqual(data["sprites"][2]["name"], "attack_000")
        self.assertEqual(data["sprites"][2]["rect"]["y"], 0)
        self.assertEqual(len(data["animations"]), 2)
        self.assertEqual(data["animations"][1]["loop"], False)

        # C# importer script created and contains Unity API hook
        self.assertTrue(os.path.exists(cs_path))
        with open(cs_path, "r", encoding="utf-8") as f:
            cs = f.read()
        self.assertIn("ISpriteEditorDataProvider", cs)
        self.assertIn("GenerateAnimationClips", cs)

        # Universal JSON check
        with open(uni_path, "r", encoding="utf-8") as f:
            uni = json.load(f)
        self.assertEqual(uni["meta"]["size"], {"w": 200, "h": 200})
        self.assertIn("idle", uni["animations"])
        self.assertEqual(len(uni["frames"]), 4)

    def test_pivot_calculations(self):
        self.assertEqual(
            compute_normalized_pivot(ExportConfig(frame_height=100, anchor="bottom_center", bottom_margin=20)),
            (0.5, 0.2),
        )
        self.assertEqual(
            compute_normalized_pivot(ExportConfig(frame_height=100, anchor="center", bottom_margin=20)),
            (0.5, 0.5),
        )
        self.assertEqual(
            compute_normalized_pivot(ExportConfig(frame_height=100, anchor="top_center", bottom_margin=20)),
            (0.5, 0.8),
        )

    def test_history_manager_undo_redo(self):
        hist = HistoryManager(max_steps=3)
        state = ["a"]
        hist.push_state(state)
        state = ["a", "b"]
        hist.push_state(state)
        state = ["a", "b", "c"]

        self.assertTrue(hist.can_undo())
        self.assertFalse(hist.can_redo())

        state = hist.undo(state)
        self.assertEqual(state, ["a", "b"])
        self.assertTrue(hist.can_redo())

        state = hist.undo(state)
        self.assertEqual(state, ["a"])

        state = hist.redo(state)
        self.assertEqual(state, ["a", "b"])

        # New mutation clears redo stack
        hist.push_state(state)
        state = ["a", "b", "x"]
        self.assertFalse(hist.can_redo())


if __name__ == "__main__":
    unittest.main()
