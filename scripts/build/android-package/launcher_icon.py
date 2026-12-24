"""Write the Android adaptive launcher icon resources from the vector mark.

Usage: ``python3 launcher_icon.py MARK_SVG RES_DIR``

Decision record (#2551, 2026-12-24):
- Android draws ``gui/src/assets/brand/mobe-mark.svg``; iOS and the desktop apps draw
  ``clients/native/src-tauri/icons/icon.png``. Both show the same character, so a new
  logo replaces both files together (#1166). ``icon.png`` is already cropped to its
  tile, so shrinking it into the safe zone would show its edges; the SVG paths are whole.
- The resources are generated in the build and no second copy of the artwork is stored.
  Paths and colours are copied unchanged: only scale and position differ.
- The canvas is 108 units and launchers may mask everything outside the central circle of
  66. ``CENTER`` and ``RADIUS`` are the smallest circle, in the units of the SVG paths,
  around the leaves, the face and the eyes; it fills that safe zone. The body runs on to the
  edge of the mask. A new logo needs both values measured again; the test samples the
  curves and fails when they no longer fit.
- The tile's fill becomes the background layer. Its rounded clip and thin outline are left
  out, because the launcher supplies the shape.
- Any other SVG structure stops the build instead of producing a partial icon.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SVG = "{http://www.w3.org/2000/svg}"
CENTER = (562.1, 289.3)
RADIUS = 391.8
CANVAS = 108
SAFE_RADIUS = 33

COLOR_XML = """<?xml version="1.0" encoding="utf-8"?>
<resources>
  <color name="ic_launcher_background">{color}</color>
</resources>
"""
ICON_XML = """<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
  <background android:drawable="@color/ic_launcher_background" />
  <foreground android:drawable="@drawable/ic_launcher_foreground" />
</adaptive-icon>
"""
FOREGROUND_XML = """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="{canvas}dp" android:height="{canvas}dp"
    android:viewportWidth="{canvas}" android:viewportHeight="{canvas}">
  <group android:scaleX="{scale:.6f}" android:scaleY="{scale:.6f}"
      android:translateX="{x:.4f}" android:translateY="{y:.4f}">
{paths}
  </group>
</vector>
"""


def read_mark(mark: Path) -> tuple[str, list[tuple[str, str]]]:
    """Return the tile colour and the (fill, path data) pairs in drawing order."""

    tile = ET.parse(mark).getroot().find(f"{SVG}g")
    if tile is None or [child.tag for child in tile] != [f"{SVG}rect", f"{SVG}g"]:
        raise SystemExit(f"unexpected structure in {mark}: want one tile rectangle and one artwork group")
    background, artwork = tile
    shapes = [(shape.get("fill", ""), shape.get("d", "")) for shape in artwork]
    plain = all(shape.tag == f"{SVG}path" and set(shape.attrib) == {"fill", "d"} for shape in artwork)
    colors = [background.get("fill", ""), *(fill for fill, _ in shapes)]
    if not shapes or not plain or not all(len(color) == 7 and color.startswith("#") for color in colors):
        raise SystemExit(f"unexpected artwork in {mark}: want only paths with a #RRGGBB fill")
    return colors[0], shapes


def write_resources(mark: Path, res: Path) -> None:
    """Write the background colour, the foreground drawable and the adaptive icon."""

    color, shapes = read_mark(mark)
    scale = SAFE_RADIUS / RADIUS
    paths = "\n".join(f'    <path android:fillColor="{fill}" android:pathData="{data}" />' for fill, data in shapes)
    files = {
        "values/ic_launcher.xml": COLOR_XML.format(color=color),
        "drawable/ic_launcher_foreground.xml": FOREGROUND_XML.format(
            canvas=CANVAS,
            scale=scale,
            x=CANVAS / 2 - CENTER[0] * scale,
            y=CANVAS / 2 - CENTER[1] * scale,
            paths=paths,
        ),
        "mipmap-anydpi-v26/ic_launcher.xml": ICON_XML,
    }
    for name, text in files.items():
        target = res / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: launcher_icon.py MARK_SVG RES_DIR")
    write_resources(Path(sys.argv[1]), Path(sys.argv[2]))
