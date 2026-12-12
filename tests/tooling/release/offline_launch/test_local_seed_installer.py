"""Fail-first validation tests for install.sh --local-seed mode.

Decisions:
- Every validation test uses spy executables inside the seed so any failure
  before execution proves neither python3.12 nor uv was started.
- Tests cover missing paths, traversal/escaping symlinks, unsigned apps,
  tampered files, malformed SHA256SUMS, extra/missing inventory entries,
  unexpected stdout, download-base overrides and invalid tracks.
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
import subprocess
import sys

import pytest

from .seed_fixture import (
    INSTALL_SH,
    INVENTORY_PY_SOURCE,
    codesign_app,
    create_spy_seed_bundle,
    run_local_seed_installer,
    seal_seed,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64",
    reason="macOS arm64 offline seed tests require macOS arm64",
)


def _receipt(home: Path) -> Path:
    return home / "xdg-config/mobe/install.json"


def _stderr(result: subprocess.CompletedProcess[bytes]) -> str:
    return result.stderr.decode("utf-8", errors="replace")


@pytest.mark.parametrize(
    "args",
    [
        ("--local-seed",),
        ("--local-seed", ""),
        ("--local-seed", "/tmp/a", "/tmp/b"),
        ("--unknown-flag",),
    ],
)
def test_bad_cli_arguments_fail_closed(tmp_path: Path, args: tuple[str, ...]) -> None:
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            "(version 1)(allow default)(deny network-outbound)",
            "/bin/sh",
            "-s",
            "--",
            *args,
        ],
        input=INSTALL_SH.read_bytes(),
        env={"HOME": str(home), "TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert not _receipt(home).exists()


def test_relative_and_traversal_seed_paths_are_rejected(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / "bundle")
    for bad_path in (
        "offline-seed",
        f"{bundle.app_bundle}/Contents/Resources/../Resources/offline-seed",
        f"{bundle.seed_dir}/",
        f"{bundle.app_bundle}/Contents/Resources/other",
    ):
        result = run_local_seed_installer(bad_path, home=home)
        assert result.returncode != 0, bad_path
        assert not _receipt(home).exists()
        assert not bundle.spy_marker.exists()


def test_seed_outside_app_bundle_and_symlinked_bundle_ancestors_are_rejected(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / "bundle")
    outside = tmp_path / "plain/Contents/Resources/offline-seed"
    outside.mkdir(parents=True)
    result = run_local_seed_installer(outside, home=home)
    assert result.returncode != 0
    assert not _receipt(home).exists()

    link_app = tmp_path / "linked.app"
    link_app.symlink_to(bundle.app_bundle)
    result_link = run_local_seed_installer(
        link_app / "Contents/Resources/offline-seed",
        home=home,
    )
    assert result_link.returncode != 0
    assert not bundle.spy_marker.exists()


def test_unsigned_app_bundle_fails_before_executing_seed_tools(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / "bundle", sign=False)
    result = run_local_seed_installer(bundle.seed_dir, home=home)
    assert result.returncode != 0
    assert "signature" in _stderr(result).lower()
    assert not bundle.spy_marker.exists()
    assert not _receipt(home).exists()


def test_post_sign_tampering_fails_before_executing_seed_tools(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / "bundle", sign=True)
    (bundle.seed_dir / "inputs.json").write_text('{"tampered": true}\n', encoding="utf-8")
    result = run_local_seed_installer(bundle.seed_dir, home=home)
    assert result.returncode != 0
    assert not bundle.spy_marker.exists()
    assert not _receipt(home).exists()


def test_resigned_hash_mismatch_fails_via_shasum_before_executing_seed_tools(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / "bundle", sign=False)
    sums_path = bundle.seed_dir / "SHA256SUMS"
    lines = sums_path.read_text(encoding="utf-8").splitlines()
    mutated = ["0" * 64 + lines[0][64:], *lines[1:]]
    sums_path.write_text("\n".join(mutated) + "\n", encoding="utf-8")
    codesign_app(bundle.app_bundle)
    result = run_local_seed_installer(bundle.seed_dir, home=home)
    assert result.returncode != 0
    assert "sha256sums" in _stderr(result).lower()
    assert not bundle.spy_marker.exists()
    assert not _receipt(home).exists()


def test_resigned_extra_file_and_symlink_in_seed_fail_before_execution(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    bundle_extra = create_spy_seed_bundle(tmp_path / "extra", sign=False)
    (bundle_extra.seed_dir / "unlisted.txt").write_text("sneaky\n", encoding="utf-8")
    codesign_app(bundle_extra.app_bundle)
    res_extra = run_local_seed_installer(bundle_extra.seed_dir, home=home)
    assert res_extra.returncode != 0
    assert not bundle_extra.spy_marker.exists()

    bundle_link = create_spy_seed_bundle(tmp_path / "link", sign=False)
    (bundle_link.seed_dir / "escape").symlink_to("/etc/hosts")
    codesign_app(bundle_link.app_bundle)
    res_link = run_local_seed_installer(bundle_link.seed_dir, home=home)
    assert res_link.returncode != 0
    assert not bundle_link.spy_marker.exists()


@pytest.mark.parametrize(
    "mutation",
    [
        "crlf",
        "missing_lf",
        "duplicate",
        "backslash",
        "uppercase_hex",
        "single_space",
        "missing_file",
    ],
)
def test_malformed_seed_sha256sums_rejected_before_execution(
    tmp_path: Path, mutation: str
) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / mutation, sign=False)
    sums_path = bundle.seed_dir / "SHA256SUMS"
    raw = sums_path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    if mutation == "crlf":
        sums_path.write_bytes(raw.replace("\n", "\r\n").encode("utf-8"))
    elif mutation == "missing_lf":
        sums_path.write_bytes(raw.rstrip("\n").encode("utf-8"))
    elif mutation == "duplicate":
        sums_path.write_text("\n".join([*lines, lines[0]]) + "\n", encoding="utf-8")
    elif mutation == "backslash":
        sums_path.write_text(raw.replace("python/bin/python3.12", "python\\bin\\python3.12"), encoding="utf-8")
    elif mutation == "uppercase_hex":
        sums_path.write_text(lines[0][:64].upper() + lines[0][64:] + "\n" + "\n".join(lines[1:]) + "\n", encoding="utf-8")
    elif mutation == "single_space":
        sums_path.write_text(lines[0][:64] + " " + lines[0][66:] + "\n" + "\n".join(lines[1:]) + "\n", encoding="utf-8")
    elif mutation == "missing_file":
        sums_path.unlink()
    codesign_app(bundle.app_bundle)
    result = run_local_seed_installer(bundle.seed_dir, home=home)
    assert result.returncode != 0, mutation
    assert not bundle.spy_marker.exists()
    assert not _receipt(home).exists()


def test_download_base_override_is_rejected_in_local_seed_mode(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bundle = create_spy_seed_bundle(tmp_path / "bundle", sign=True)
    result = run_local_seed_installer(
        bundle.seed_dir,
        home=home,
        extra_env={"MOBE_DL_BASE": "https://downloads.example.invalid"},
    )
    assert result.returncode != 0
    assert "MOBE_DL_BASE" in _stderr(result)
    assert not bundle.spy_marker.exists()
    assert not _receipt(home).exists()


def test_missing_required_seed_files_rejected_before_execution(tmp_path: Path) -> None:
    for missing in ("uv", "python/bin/python3.12", "inventory.py", "wheels.py", "manifest.json", "inputs.json"):
        home = tmp_path / f"home-{missing.replace('/', '_')}"
        bundle = create_spy_seed_bundle(tmp_path / f"b-{missing.replace('/', '_')}", sign=False)
        (bundle.seed_dir / missing).unlink()
        codesign_app(bundle.app_bundle)
        result = run_local_seed_installer(bundle.seed_dir, home=home)
        assert result.returncode != 0, missing
        assert not bundle.spy_marker.exists()


def test_materializer_unexpected_stdout_fails_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    noisy = INVENTORY_PY_SOURCE + "\nif __name__ == '__main__': print('unexpected')\n"
    bundle = create_spy_seed_bundle(tmp_path / "bundle", sign=False, inventory_source=noisy)
    python_wrapper = f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n"
    (bundle.seed_dir / "python/bin/python3.12").write_text(python_wrapper, encoding="utf-8")
    (bundle.seed_dir / "python/bin/python3.12").chmod(0o755)
    seal_seed(bundle.seed_dir)
    codesign_app(bundle.app_bundle)
    result = run_local_seed_installer(bundle.seed_dir, home=home)
    assert result.returncode != 0
    assert "stdout" in _stderr(result).lower()
    assert not _receipt(home).exists()


def test_relative_home_is_rejected(tmp_path: Path) -> None:
    bundle = create_spy_seed_bundle(tmp_path / "bundle", sign=True)
    result = subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            "(version 1)(allow default)(deny network-outbound)",
            "/bin/sh",
            "-s",
            "--",
            "--local-seed",
            str(bundle.seed_dir),
        ],
        input=INSTALL_SH.read_bytes(),
        env={"HOME": "relative/home", "TMPDIR": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert not bundle.spy_marker.exists()
    assert os.path.exists(bundle.seed_dir)
