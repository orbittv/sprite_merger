from __future__ import annotations

import csv
import json
import os
from typing import List, Tuple

from core.models import ExportConfig, ProjectData, SpriteEntry


def save_project_json(file_path: str, project: ProjectData) -> None:
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(project.to_dict(), f, ensure_ascii=False, indent=2)


def load_project_json(file_path: str) -> Tuple[ProjectData, List[str]]:
    with open(file_path, "r", encoding="utf-8-sig") as f:
        raw = json.load(f)

    project = ProjectData.from_dict(raw)
    warnings: List[str] = []
    for s in project.sprites:
        if not os.path.exists(s.path):
            warnings.append(f"Файл не найден: {s.path}")
    return project, warnings


def save_sprites_csv(file_path: str, sprites: List[SpriteEntry]) -> None:
    with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["Путь", "Строки", "Столбцы", "Масштаб"])
        for s in sprites:
            writer.writerow([s.path, s.rows, s.cols, s.scale])


def load_sprites_csv(file_path: str) -> Tuple[List[SpriteEntry], List[str]]:
    """Parse sprite rows from CSV supporting UTF-8/UTF-8-SIG/CP1251 and ',' or ';'."""
    content = None
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            with open(file_path, "r", encoding=enc, newline="") as f:
                content = f.read()
            break
        except UnicodeDecodeError:
            continue
    if content is None:
        raise ValueError("Не удалось определить кодировку CSV файла")

    lines = [ln for ln in content.splitlines() if ln.strip()]
    if not lines:
        return [], []

    sample = "\n".join(lines[:10])
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        if lines[0].count(";") > lines[0].count(","):
            delimiter = ";"

    reader = csv.reader(lines, delimiter=delimiter)
    first_row = next(reader, None)

    rows_to_parse = []
    if first_row:
        is_header = False
        try:
            if len(first_row) >= 5:
                int(first_row[2])
                int(first_row[3])
                float(first_row[4].replace(",", "."))
            elif len(first_row) >= 4:
                int(first_row[1])
                int(first_row[2])
                float(first_row[3].replace(",", "."))
            else:
                is_header = True
        except ValueError:
            is_header = True

        if not is_header:
            rows_to_parse.append(first_row)

    rows_to_parse.extend(reader)

    loaded: List[SpriteEntry] = []
    warnings: List[str] = []
    for line_num, row in enumerate(rows_to_parse, start=2):
        if not row or all(not cell.strip() for cell in row):
            continue
        try:
            if len(row) >= 5:
                path = row[1].strip()
                rows = int(row[2].strip())
                cols = int(row[3].strip())
                scale = float(row[4].strip().replace(",", "."))
            elif len(row) >= 4:
                path = row[0].strip()
                rows = int(row[1].strip())
                cols = int(row[2].strip())
                scale = float(row[3].strip().replace(",", "."))
            else:
                warnings.append(f"Строка {line_num}: недостаточно колонок")
                continue
        except ValueError as e:
            warnings.append(f"Строка {line_num}: некорректные числа ({e})")
            continue

        if rows <= 0 or cols <= 0 or scale <= 0:
            warnings.append(
                f"Строка {line_num}: строки ({rows}), столбцы ({cols}) и масштаб ({scale}) должны быть > 0"
            )
            continue

        if not os.path.exists(path):
            warnings.append(f"Файл не найден: {path}")

        loaded.append(SpriteEntry(path=path, rows=rows, cols=cols, scale=scale))

    return loaded, warnings


def load_any_project(file_path: str) -> Tuple[ProjectData, List[str], bool]:
    """Load either a JSON project or a legacy CSV file. Returns (project, warnings, has_config)."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext in (".json", ".smproj"):
        project, warnings = load_project_json(file_path)
        return project, warnings, True
    sprites, warnings = load_sprites_csv(file_path)
    return ProjectData(sprites=sprites, export_config=ExportConfig()), warnings, False
