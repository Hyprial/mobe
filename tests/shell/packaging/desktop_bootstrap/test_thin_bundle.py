"""Pin the Tauri resource overlay to DMG legal notices only.

Decision record (2026-12-11): the signed app is a thin native shell with a
static page and compile-time embedded installer. No Python runtime tree or
runtime resource mapping may enter the bundle. The only overlay maps the
locally staged licenses directory into Contents/Resources/licenses.
"""

from __future__ import annotations

import json

from tests.shell.packaging.desktop_bootstrap.support import ROOT


def test_tauri_overlay_maps_only_licenses_and_removes_runtime() -> None:
    overlay_path = ROOT / "packaging" / "clients" / "tauri.macos.bundle.json"
    overlay = json.loads(overlay_path.read_text(encoding="utf-8"))

    assert overlay == {"bundle": {"resources": {"licenses/": "licenses/"}}}
    assert "runtime/" not in overlay["bundle"]["resources"]


def test_macos_packaging_selects_the_thin_overlay() -> None:
    script = (ROOT / "scripts" / "build" / "package-macos-shell.sh").read_text(encoding="utf-8")

    assert "--config ../../../packaging/clients/tauri.macos.bundle.json" in script
    assert "--config ../../../packaging/clients/tauri.bundle.json" not in script


def test_base_tauri_config_does_not_reintroduce_runtime_resources() -> None:
    config_path = ROOT / "clients" / "native" / "src-tauri" / "tauri.conf.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))

    assert "resources" not in config["bundle"]
    assert config["bundle"]["macOS"]["signingIdentity"] == "-"
    assert config["bundle"]["macOS"]["minimumSystemVersion"] == "13.0"
