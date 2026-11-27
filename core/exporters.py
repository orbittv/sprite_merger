from __future__ import annotations

from collections import OrderedDict
import json
import os
from typing import Dict, List, Tuple

from core.image_processor import compute_safe_margin
from core.models import ExportConfig, FramePlacement, PackResult


def compute_normalized_pivot(config: ExportConfig) -> Tuple[float, float]:
    """Return normalized (px, py) pivot in Unity bottom-left coordinates (0..1)."""
    fw = max(1, int(config.frame_width))
    fh = max(1, int(config.frame_height))
    margin = compute_safe_margin(fh, config.bottom_margin)

    if config.anchor == "bottom_center":
        return (0.5, round(margin / fh, 6))
    if config.anchor == "top_center":
        return (0.5, round(1.0 - (margin / fh), 6))
    return (0.5, 0.5)


def _group_animations(placements: List[FramePlacement]) -> "OrderedDict[str, List[FramePlacement]]":
    groups: "OrderedDict[str, List[FramePlacement]]" = OrderedDict()
    for p in placements:
        groups.setdefault(p.animation_name, []).append(p)
    return groups


def build_godot_spriteframes_tres(
    pack_result: PackResult,
    png_filename: str,
    res_dir: str = "res://assets/sprites/",
) -> str:
    """Generate a valid Godot 4 format=3 SpriteFrames .tres resource string."""
    prefix = (res_dir or "res://").strip().replace("\\", "/")
    if not prefix.startswith("res://"):
        prefix = "res://" + prefix.lstrip("/")
    if not prefix.endswith("/"):
        prefix += "/"
    tex_res_path = f"{prefix}{os.path.basename(png_filename)}"

    sub_lines: List[str] = []
    sub_ids_by_placement: List[str] = []

    for idx, p in enumerate(pack_result.placements, start=1):
        sub_id = f"AtlasTexture_{idx:04d}"
        sub_ids_by_placement.append(sub_id)
        sub_lines.append(
            f'[sub_resource type="AtlasTexture" id="{sub_id}"]\n'
            f'atlas = ExtResource("1_atlas")\n'
            f'region = Rect2({p.x}, {p.y}, {p.width}, {p.height})\n'
        )

    load_steps = 1 + len(pack_result.placements) + 1

    # Map each placement object id to its generated sub_resource id
    placement_to_sub: Dict[int, str] = {
        id(p): sub_id for p, sub_id in zip(pack_result.placements, sub_ids_by_placement)
    }

    groups = _group_animations(pack_result.placements)
    anim_blocks: List[str] = []
    for anim_name, frames in groups.items():
        fps = frames[0].fps if frames else 12.0
        loop_str = "true" if (frames[0].loop if frames else True) else "false"
        frame_entries = []
        for p in frames:
            sub_id = placement_to_sub[id(p)]
            frame_entries.append(
                '{\n'
                '"duration": 1.0,\n'
                f'"texture": SubResource("{sub_id}")\n'
                '}'
            )
        frames_joined = ", ".join(frame_entries)
        escaped_name = anim_name.replace('"', '\\"')
        anim_blocks.append(
            '{\n'
            f'"frames": [{frames_joined}],\n'
            f'"loop": {loop_str},\n'
            f'"name": &"{escaped_name}",\n'
            f'"speed": {fps:.2f}\n'
            '}'
        )

    header = (
        f'[gd_resource type="SpriteFrames" load_steps={load_steps} format=3]\n\n'
        f'[ext_resource type="Texture2D" path="{tex_res_path}" id="1_atlas"]\n\n'
    )
    subs = "\n".join(sub_lines)
    if subs:
        subs += "\n"
    resource_sec = f'[resource]\nanimations = [{", ".join(anim_blocks)}]\n'
    return header + subs + resource_sec


def export_godot_tres(
    pack_result: PackResult,
    png_path: str,
    config: ExportConfig,
) -> str:
    """Write a Godot 4 SpriteFrames .tres file next to the exported PNG."""
    base, _ = os.path.splitext(png_path)
    tres_path = base + ".tres"
    content = build_godot_spriteframes_tres(
        pack_result,
        png_filename=os.path.basename(png_path),
        res_dir=config.godot_res_dir,
    )
    with open(tres_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return tres_path


def build_unity_metadata_dict(
    pack_result: PackResult,
    png_filename: str,
    config: ExportConfig,
) -> dict:
    """Build Unity-ready sprite slice & animation clip metadata (bottom-left Y=0)."""
    atlas_w, atlas_h = pack_result.image.size
    pivot_x, pivot_y = compute_normalized_pivot(config)
    filter_mode = "Point" if config.resample == "nearest" else "Bilinear"

    sprites_meta = []
    groups = _group_animations(pack_result.placements)
    animations_meta = []

    for anim_name, frames in groups.items():
        frame_names: List[str] = []
        for idx, p in enumerate(frames):
            sprite_name = f"{anim_name}_{idx:03d}"
            frame_names.append(sprite_name)
            # Unity Rect uses bottom-left origin!
            unity_y = atlas_h - (p.y + p.height)
            sprites_meta.append(
                {
                    "name": sprite_name,
                    "rect": {
                        "x": p.x,
                        "y": unity_y,
                        "width": p.width,
                        "height": p.height,
                    },
                    "pivot": {"x": pivot_x, "y": pivot_y},
                    "border": {"x": 0, "y": 0, "z": 0, "w": 0},
                }
            )
        animations_meta.append(
            {
                "name": anim_name,
                "fps": frames[0].fps if frames else 12.0,
                "loop": frames[0].loop if frames else True,
                "frames": frame_names,
            }
        )

    return {
        "schemaVersion": 1,
        "generator": "Sprite Sheet Merger",
        "textureFile": os.path.basename(png_filename),
        "atlasWidth": atlas_w,
        "atlasHeight": atlas_h,
        "frameWidth": pack_result.frame_width,
        "frameHeight": pack_result.frame_height,
        "pixelsPerUnit": config.unity_ppu,
        "filterMode": filter_mode,
        "pivot": {"x": pivot_x, "y": pivot_y},
        "sprites": sprites_meta,
        "animations": animations_meta,
    }


def export_unity_json(
    pack_result: PackResult,
    png_path: str,
    config: ExportConfig,
) -> str:
    """Write a <name>.unity.json sprite slice & clip descriptor next to the PNG."""
    base, _ = os.path.splitext(png_path)
    out_path = base + ".unity.json"
    data = build_unity_metadata_dict(pack_result, os.path.basename(png_path), config)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return out_path


UNITY_IMPORTER_CS = r'''// Place this script once in Assets/Editor/SpriteMergerUnityImporter.cs
// Works with Unity 2021.3+, 2022.3+, and Unity 6 (requires the built-in 2D Sprite package).
// Automatically slices any PNG that has a sibling <name>.unity.json generated by Sprite Sheet Merger,
// and adds a menu item to generate .anim AnimationClips from the sliced sprites.

#if UNITY_EDITOR
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEditor.U2D.Sprites;
using UnityEngine;

public class SpriteMergerUnityImporter : AssetPostprocessor
{
    [Serializable]
    private class RectData { public float x, y, width, height; }

    [Serializable]
    private class Vec2Data { public float x, y; }

    [Serializable]
    private class Vec4Data { public float x, y, z, w; }

    [Serializable]
    private class SpriteSliceData
    {
        public string name;
        public RectData rect;
        public Vec2Data pivot;
        public Vec4Data border;
    }

    [Serializable]
    private class AnimClipData
    {
        public string name;
        public float fps;
        public bool loop;
        public string[] frames;
    }

    [Serializable]
    private class AtlasManifest
    {
        public int schemaVersion;
        public string textureFile;
        public int pixelsPerUnit;
        public string filterMode;
        public SpriteSliceData[] sprites;
        public AnimClipData[] animations;
    }

    private static string GetManifestPath(string textureAssetPath)
    {
        if (string.IsNullOrEmpty(textureAssetPath)) return null;
        string dir = Path.GetDirectoryName(textureAssetPath);
        string stem = Path.GetFileNameWithoutExtension(textureAssetPath);
        return Path.Combine(dir ?? "", stem + ".unity.json");
    }

    private void OnPreprocessTexture()
    {
        string manifestPath = GetManifestPath(assetPath);
        if (string.IsNullOrEmpty(manifestPath) || !File.Exists(manifestPath))
            return;

        AtlasManifest manifest = JsonUtility.FromJson<AtlasManifest>(File.ReadAllText(manifestPath));
        if (manifest == null || manifest.sprites == null || manifest.sprites.Length == 0)
            return;

        var importer = (TextureImporter)assetImporter;
        importer.textureType = TextureImporterType.Sprite;
        importer.spriteImportMode = SpriteImportMode.Multiple;
        importer.spritePixelsPerUnit = Mathf.Max(1, manifest.pixelsPerUnit);
        importer.filterMode = manifest.filterMode == "Point" ? FilterMode.Point : FilterMode.Bilinear;
        importer.alphaIsTransparency = true;
        importer.mipmapEnabled = false;

        var factory = new SpriteDataProviderFactories();
        factory.Init();
        ISpriteEditorDataProvider dataProvider = factory.GetSpriteEditorDataProviderFromObject(importer);
        if (dataProvider == null) return;

        dataProvider.InitSpriteEditorDataProvider();
        var spriteRects = new SpriteRect[manifest.sprites.Length];
        for (int i = 0; i < manifest.sprites.Length; i++)
        {
            var s = manifest.sprites[i];
            spriteRects[i] = new SpriteRect
            {
                name = s.name,
                spriteID = GUID.Generate(),
                rect = new Rect(s.rect.x, s.rect.y, s.rect.width, s.rect.height),
                alignment = SpriteAlignment.Custom,
                pivot = new Vector2(s.pivot.x, s.pivot.y),
                border = new Vector4(s.border.x, s.border.y, s.border.z, s.border.w),
            };
        }

        dataProvider.SetSpriteRects(spriteRects);
        dataProvider.Apply();
    }

    [MenuItem("Tools/Sprite Merger/Generate Unity AnimationClips From Selected Texture")]
    private static void GenerateAnimationClips()
    {
        var tex = Selection.activeObject as Texture2D;
        if (tex == null)
        {
            EditorUtility.DisplayDialog("Sprite Merger", "Select an imported PNG texture first.", "OK");
            return;
        }

        string assetPath = AssetDatabase.GetAssetPath(tex);
        string manifestPath = GetManifestPath(assetPath);
        if (string.IsNullOrEmpty(manifestPath) || !File.Exists(manifestPath))
        {
            EditorUtility.DisplayDialog("Sprite Merger", "Sibling .unity.json manifest not found.", "OK");
            return;
        }

        AtlasManifest manifest = JsonUtility.FromJson<AtlasManifest>(File.ReadAllText(manifestPath));
        var spritesByName = AssetDatabase.LoadAllAssetsAtPath(assetPath)
            .OfType<Sprite>()
            .ToDictionary(s => s.name, s => s);

        string outDir = Path.GetDirectoryName(assetPath) ?? "Assets";
        int created = 0;

        foreach (var anim in manifest.animations)
        {
            var clip = new AnimationClip { frameRate = Mathf.Max(1f, anim.fps) };
            var settings = AnimationUtility.GetAnimationClipSettings(clip);
            settings.loopTime = anim.loop;
            AnimationUtility.SetAnimationClipSettings(clip, settings);

            var binding = new EditorCurveBinding
            {
                type = typeof(SpriteRenderer),
                path = "",
                propertyName = "m_Sprite"
            };

            var keyframes = new List<ObjectReferenceKeyframe>();
            float frameStep = 1f / clip.frameRate;
            for (int i = 0; i < anim.frames.Length; i++)
            {
                if (spritesByName.TryGetValue(anim.frames[i], out Sprite sp))
                {
                    keyframes.Add(new ObjectReferenceKeyframe { time = i * frameStep, value = sp });
                }
            }

            if (keyframes.Count == 0) continue;
            AnimationUtility.SetObjectReferenceCurve(clip, binding, keyframes.ToArray());

            string clipPath = AssetDatabase.GenerateUniqueAssetPath(Path.Combine(outDir, anim.name + ".anim"));
            AssetDatabase.CreateAsset(clip, clipPath);
            created++;
        }

        AssetDatabase.SaveAssets();
        AssetDatabase.Refresh();
        EditorUtility.DisplayDialog("Sprite Merger", $"Created {created} AnimationClip asset(s).", "OK");
    }
}
#endif
'''


def export_unity_importer_cs(target_dir: str) -> str:
    """Write the ready-to-drop Unity Editor C# importer script into target_dir."""
    out_path = os.path.join(target_dir, "SpriteMergerUnityImporter.cs")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(UNITY_IMPORTER_CS)
    return out_path


def export_universal_atlas_json(
    pack_result: PackResult,
    png_path: str,
    config: ExportConfig,
) -> str:
    """Export a clean engine-agnostic atlas JSON (top-left origin) for Phaser/PixiJS/custom engines."""
    base, _ = os.path.splitext(png_path)
    out_path = base + ".atlas.json"
    atlas_w, atlas_h = pack_result.image.size
    groups = _group_animations(pack_result.placements)

    animations = {}
    frames_list = []
    for anim_name, frames in groups.items():
        frame_ids = []
        for idx, p in enumerate(frames):
            fid = f"{anim_name}_{idx:03d}"
            frame_ids.append(fid)
            frames_list.append(
                {
                    "id": fid,
                    "animation": anim_name,
                    "frame": idx,
                    "gridRow": p.grid_row,
                    "gridCol": p.grid_col,
                    "x": p.x,
                    "y": p.y,
                    "w": p.width,
                    "h": p.height,
                }
            )
        animations[anim_name] = {
            "fps": frames[0].fps if frames else 12.0,
            "loop": frames[0].loop if frames else True,
            "frames": frame_ids,
        }

    payload = {
        "meta": {
            "app": "Sprite Sheet Merger",
            "image": os.path.basename(png_path),
            "size": {"w": atlas_w, "h": atlas_h},
            "frameSize": {"w": pack_result.frame_width, "h": pack_result.frame_height},
            "grid": {"cols": pack_result.grid_cols, "rows": pack_result.grid_rows},
            "anchor": config.anchor,
            "bottomMargin": config.bottom_margin,
        },
        "animations": animations,
        "frames": frames_list,
    }
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return out_path
