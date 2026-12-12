"""Verify thin-shell staging and collection without building or signing.

Decision record (2026-12-11): package-macos-shell.sh remains the single entry
for candidate, build-only, from-staged signing, and post-lock signed smokes.
Its macOS staging path no longer builds or stages a wheel/PBS runtime. The
stage verifies install.sh and fixed stable bootstrap identity, and collection
emits the DMG plus bootstrap manifest only. The main script stays within the
repository's 1000-line structural limit.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tests.shell.packaging.desktop_bootstrap.support import (
    INSTALL_SHA256,
    SCRIPT,
    SIGNED_COLLECT,
    make_thin_repo,
    run_packaging_stage,
)


def _code(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )


def _checksums(path: Path) -> dict[str, str]:
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        records[name] = digest
    return records


def test_macos_stages_remove_wheel_and_runtime_but_preserve_signing_and_smoke_modes() -> None:
    script = _code(SCRIPT)
    signed = _code(SIGNED_COLLECT)
    combined = script + "\n" + signed

    for forbidden in (
        "build-wheel.sh",
        "stage_runtime.py",
        "verify_runtime.py",
        "runtime-manifest.json",
        "WHEEL_GLOB",
        "WHEEL_DIR",
        "build_stage wheel",
    ):
        assert forbidden not in combined, forbidden
    for required in (
        "--build-only",
        "--from-staged",
        "--smoke-signed",
        "--developer-id",
        "--notary-profile",
        "sign_bundle.py",
        "smoke_bundle.py",
        "smoke_sigterm",
        "smoke_kill9",
    ):
        assert required in script, required


def test_macos_packaging_selects_the_thin_overlay() -> None:
    script = SCRIPT.read_text(encoding="utf-8")

    assert "--config ../../../packaging/clients/tauri.macos.bundle.json" in script
    assert "--config ../../../packaging/clients/tauri.bundle.json" not in script


def test_collect_emits_dmg_and_bootstrap_manifest_with_installer_digest_and_stable_track(
    tmp_path: Path,
) -> None:
    repo = make_thin_repo(tmp_path)
    dmg_dir = repo / "clients" / "native" / "src-tauri" / "target" / "release" / "bundle" / "dmg"
    dmg_dir.mkdir(parents=True)
    dmg = dmg_dir / "mobe_0.0.0_aarch64.dmg"
    dmg.write_bytes(b"candidate dmg\n")

    result = run_packaging_stage(
        repo,
        "stage_stage\nset_status stage success\nset_status build_app success\nstage_collect",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    out = repo / "out"
    bootstrap = out / "bootstrap-manifest.json"
    assert bootstrap.is_file()
    assert not (out / "runtime-manifest.json").exists()
    payload = json.loads(bootstrap.read_text(encoding="utf-8"))
    assert payload["track"] == "stable"
    assert INSTALL_SHA256 in json.dumps(payload, sort_keys=True)
    sums = _checksums(out / "SHA256SUMS")
    assert set(sums) == {dmg.name, bootstrap.name}
    assert sums[dmg.name] == hashlib.sha256(dmg.read_bytes()).hexdigest()
    assert sums[bootstrap.name] == hashlib.sha256(bootstrap.read_bytes()).hexdigest()


def test_package_macos_shell_stays_within_the_structural_line_limit() -> None:
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 1000
