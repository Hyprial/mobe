"""The seed belongs to the macOS resource overlay only."""

from __future__ import annotations

import json

from tests.shell.packaging.desktop_bootstrap.support import ROOT


def test_tauri_overlay_maps_licenses_and_seed() -> None:
    overlay_path = ROOT / "packaging" / "clients" / "tauri.macos.bundle.json"
    overlay = json.loads(overlay_path.read_text(encoding="utf-8"))

    assert overlay == {"bundle": {"resources": {"licenses/": "licenses/", "offline-seed/": "offline-seed/"}}}
    assert "runtime/" not in overlay["bundle"]["resources"]


def test_base_tauri_config_does_not_reintroduce_runtime_resources() -> None:
    config_path = ROOT / "clients" / "native" / "src-tauri" / "tauri.conf.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))

    assert "resources" not in config["bundle"]
    assert config["bundle"]["macOS"]["signingIdentity"] == "-"
    assert config["bundle"]["macOS"]["minimumSystemVersion"] == "13.0"

def test_no_seed_in_mobile_or_other_desktop_resources() -> None:
    native = ROOT / "clients/native/src-tauri"
    for path in (native / "tauri.android.conf.json", native / "tauri.ios.conf.json",
                 native / "tauri.conf.json", native / "build.rs", ROOT / "packaging/clients/tauri.bundle.json"):
        assert "offline-seed" not in path.read_text()
