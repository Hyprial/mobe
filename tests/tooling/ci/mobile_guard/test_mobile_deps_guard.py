"""Layer 1 mobile dependency guard self-tests and negative controls.

Decision record (2026-12-09, mobile regression guard CI):
- Verifies clients/native/src-tauri/Cargo.toml keeps desktop-only launcher
  dependencies scoped strictly under non-mobile targets and keeps
  mobe-mobile-bridge under mobile targets.
- Verifies scripts/ci/check_mobile_deps.py CLI end-to-end via an isolated
  stub cargo binary (avoiding pytest's HOME isolation conflicting with host
  rustup state while live cargo tree + cargo check run directly in CI).
- Verifies negative controls fail closed when mobe-shell-launcher or other
  desktop/process-spawning crates appear in a mobile cargo tree, when required
  mobile bridge crates vanish, when tree output is empty, or when gui/dist is
  absent before mobile cargo check.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "ci" / "check_mobile_deps.py"
TAURI_MANIFEST = ROOT / "clients" / "native" / "src-tauri" / "Cargo.toml"

sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import check_mobile_deps as guard  # noqa: E402


CLEAN_TREE = """\
mobe-desktop v0.2.0 (/repo/clients/native/src-tauri)
├── mobe-mobile-bridge v0.2.0 (/repo/clients/native/mobile-bridge)
│   ├── mobe-client-core v0.1.0 (/repo/crates/mobe-client-core)
│   └── mobe-tailcat-mobile v0.1.0 (/repo/crates/mobe-tailcat-mobile)
├── serde_json v1.0.154
└── tauri v2.12.3
"""


def _write_stub_cargo(path: Path, tree_text: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    script = path / "fake-cargo"
    body = (
        "#!/bin/sh\n"
        "if [ \"$1\" = \"tree\" ]; then\n"
        "  cat <<'EOF'\n"
        f"{tree_text}"
        "EOF\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_real_tauri_manifest_isolates_desktop_launcher_from_mobile() -> None:
    """Real Cargo.toml never puts forbidden desktop crates in shared or mobile dependencies."""

    manifest = tomllib.loads(TAURI_MANIFEST.read_text(encoding="utf-8"))
    shared_deps = set((manifest.get("dependencies") or {}).keys())
    assert shared_deps.isdisjoint(guard.FORBIDDEN_MOBILE_CRATES)

    targets = manifest.get("target") or {}
    mobile_cfg = 'cfg(any(target_os = "android", target_os = "ios"))'
    assert mobile_cfg in targets
    mobile_deps = set((targets[mobile_cfg].get("dependencies") or {}).keys())
    assert "mobe-mobile-bridge" in mobile_deps
    assert mobile_deps.isdisjoint(guard.FORBIDDEN_MOBILE_CRATES)


def test_cli_passes_on_clean_mobile_trees_and_fails_on_injected_launcher(tmp_path: Path) -> None:
    """CLI exits 0 on clean mobile trees and exits 1 when mobe-shell-launcher leaks in."""

    good_cargo = _write_stub_cargo(tmp_path / "good", CLEAN_TREE)
    ok_proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--cargo-bin", str(good_cargo), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr
    ok_payload = json.loads(ok_proc.stdout)
    assert ok_payload["status"] == "PASS"
    assert ok_payload["violations"] == []
    for target in guard.DEFAULT_TARGETS:
        assert ok_payload["resolvedCrateCounts"][target] == 6

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    bad_cargo = _write_stub_cargo(bad_dir, CLEAN_TREE + "└── mobe-shell-launcher v0.2.0\n")
    bad_proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--cargo-bin", str(bad_cargo), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_proc.returncode == 1
    bad_payload = json.loads(bad_proc.stdout)
    assert bad_payload["status"] == "FAIL"
    assert len(bad_payload["violations"]) == len(guard.DEFAULT_TARGETS)
    assert all(
        item["kind"] == "forbidden-crate" and item["crate"] == "mobe-shell-launcher"
        for item in bad_payload["violations"]
    )


@pytest.mark.parametrize(
    "forbidden_crate",
    [
        "mobe-shell-launcher",
        "open",
        "tauri-plugin-single-instance",
        "tauri-plugin-shell",
        "pyo3",
        "portable-pty",
    ],
)
def test_negative_control_forbidden_crate_turns_layer1_red(forbidden_crate: str) -> None:
    """Injecting any desktop launcher or process-spawning crate fails Layer 1."""

    mutated_tree = CLEAN_TREE + f"└── {forbidden_crate} v0.1.0\n"
    violations = guard.evaluate_dependency_tree("aarch64-linux-android", mutated_tree)
    assert any(
        item["kind"] == "forbidden-crate" and item["crate"] == forbidden_crate
        for item in violations
    ), violations


def test_negative_control_empty_or_incomplete_tree_fails_closed() -> None:
    """An empty tree or a tree missing mobe-mobile-bridge cannot false-pass."""

    empty = guard.evaluate_dependency_tree("aarch64-apple-ios", "")
    assert [item["kind"] for item in empty] == ["empty-tree"]

    missing_bridge = """\
mobe-desktop v0.2.0 (/repo/clients/native/src-tauri)
└── tauri v2.12.3
"""
    missing = guard.evaluate_dependency_tree("aarch64-apple-ios", missing_bridge)
    missing_crates = {item["crate"] for item in missing if item["kind"] == "missing-required-crate"}
    assert missing_crates == set(guard.REQUIRED_MOBILE_CRATES)


def test_negative_control_cargo_check_requires_gui_dist(tmp_path: Path) -> None:
    """Mobile cargo check fails explicitly when gui/dist/index.html is missing."""

    failure = guard.run_cargo_check(
        TAURI_MANIFEST,
        "aarch64-linux-android",
        root=tmp_path,
    )
    assert failure["kind"] == "missing-gui-dist"
