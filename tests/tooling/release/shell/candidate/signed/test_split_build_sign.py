"""Tests for S4b three-stage split in package-macos-shell.sh.

Decision record (t1rd / owner 2026-12-10, S4b):
- Verifies with hermetic fake tools (never real Apple signing tools) that:
  1) `--build-only` (keychain locked) runs build and bundle verification stages
     only, stages mobe.app, bootstrap metadata, and SHA-256 stage-manifest.txt,
     and never invokes sign_bundle.py or smoke_bundle.py.
  2) `--developer-id --from-staged <staged>` (keychain unlocked) runs ONLY
     sign_preflight, sign, and unverified handoff collection — invoking zero
     build/install tools, zero `--verify-only`, and zero smoke_bundle.py, never
     collecting a release DMG, and writing signed-handoff.txt (`verified=no`)
     plus NOT-SIGNED.txt.
  3) `--smoke-signed <signed-stage>` (after keychain lock) runs ONLY
     verify_signed (keychain-free `--verify-only --extract-to`), smoke_sigterm,
     smoke_kill9 (on the extracted quarantined app from the signed DMG), and
     fail-closed `collect_signed` — invoking zero build tools and zero signing
     or `--check-only` calls.
  4) Any verify_signed or smoke failure in `--smoke-signed`, or signing failure
     in `--from-staged`, fails closed (exit 1, removes signed work, collects no
     DMG/manifest/SHA256SUMS, writes NOT-SIGNED.txt with spent submission IDs).
  5) Any missing, tampered, failed, or source-sha-mismatched staged/handoff
     directory or conflicting option exits 2 before any stage runs.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.tooling.release.shell.candidate.script_support import fake_log, make_repo, node_dir, run_script, tools
from tests.tooling.release.shell.candidate.test_package_script_run import _summary

SHA1 = "0123456789ABCDEF0123456789ABCDEF01234567"
SIGNED_DMG = "mobe_0.0.0_aarch64-signed.dmg"
BUILD_ONLY_STAGES = [
    "source",
    "host",
    "node",
    "toolchain",
    "tauri_cli",
    "stage",
    "verify_staged",
    "build_app",
    "verify_bundle",
    "collect",
]
SIGN_ONLY_STAGES = [
    "source",
    "host",
    "sign_preflight",
    "sign",
    "collect",
]
SMOKE_SIGNED_STAGES = [
    "source",
    "host",
    "verify_signed",
    "smoke_sigterm",
    "smoke_kill9",
    "collect",
]


def _setup(tmp_path: Path):
    repo, head = make_repo(tmp_path)
    path = [node_dir(tmp_path / "keg", "v24.22.3"), tools(tmp_path)]
    return repo, head, path


def _sign_only_args(head: str, staged: Path, out: Path) -> list[str]:
    return [
        "--developer-id",
        "--from-staged",
        str(staged),
        "--skip-prenotarize-launch",
        "--identity",
        SHA1,
        "--notary-profile",
        "test-profile",
        "--source-sha",
        head,
        "--out",
        str(out),
    ]


def _smoke_signed_args(head: str, signed_stage: Path, out: Path) -> list[str]:
    return [
        "--smoke-signed",
        str(signed_stage),
        "--source-sha",
        head,
        "--out",
        str(out),
    ]


def test_three_stage_split_separates_build_signing_and_post_lock_verify_and_smokes(tmp_path: Path) -> None:
    repo, head, path = _setup(tmp_path)
    staged = tmp_path / "staged"
    signed_stage = tmp_path / "signed-stage"
    final_out = tmp_path / "signed-out"

    build_res = run_script(repo, ["--build-only", "--source-sha", head, "--out", str(staged)], path)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    build_rows = _summary(build_res.stdout)
    assert list(build_rows) == BUILD_ONLY_STAGES and set(build_rows.values()) == {"PASSED"}
    build_log = fake_log(repo)
    assert not any("sign_bundle.py" in line for line in build_log), build_log
    assert not any("smoke_bundle.py" in line for line in build_log), build_log
    assert (staged / "bootstrap-manifest.json").is_file()
    assert (staged / "mobe.app" / "Contents" / "Resources" / "licenses" / "mobe-native.txt").is_file()
    assert not (staged / "mobe.app" / "Contents" / "Resources" / "runtime").exists()
    assert (staged / "stage-manifest.txt").is_file()

    (repo.parent / "fake.log").write_text("", encoding="utf-8")

    sign_res = run_script(repo, _sign_only_args(head, staged, signed_stage), path)
    assert sign_res.returncode == 0, sign_res.stdout + sign_res.stderr
    sign_rows = _summary(sign_res.stdout)
    assert list(sign_rows) == SIGN_ONLY_STAGES and set(sign_rows.values()) == {"PASSED"}

    sign_log = fake_log(repo)
    for forbidden in (
        "node ",
        "npm ",
        "cargo ",
        "build-wheel.sh",
        "stage_runtime.py",
        "verify_runtime.py",
        "--verify-only",
        "smoke_bundle.py",
    ):
        assert not any(forbidden in line for line in sign_log), (forbidden, sign_log)
    sign_calls = [line for line in sign_log if "sign_bundle.py" in line]
    assert len(sign_calls) == 2, sign_calls
    assert "--check-only" in sign_calls[0]
    assert f"--app {staged / 'mobe.app'} " in sign_calls[1], sign_calls[1]
    assert "--skip-prenotarize-launch" in sign_calls[1], sign_calls[1]

    handoff_text = (signed_stage / "signed-handoff.txt").read_text(encoding="utf-8")
    assert "mode=signed-unverified-handoff\n" in handoff_text
    assert "verified=no\n" in handoff_text
    assert (signed_stage / "NOT-SIGNED.txt").is_file()
    assert not (signed_stage / "verify-signed.json").exists()
    assert not (signed_stage / SIGNED_DMG).exists()
    assert not (signed_stage / "SHA256SUMS").exists()
    assert not (repo / "dist" / "shell-macos-work" / "final").exists()

    (repo.parent / "fake.log").write_text("", encoding="utf-8")

    smoke_res = run_script(repo, _smoke_signed_args(head, signed_stage, final_out), path)
    assert smoke_res.returncode == 0, smoke_res.stdout + smoke_res.stderr
    smoke_rows = _summary(smoke_res.stdout)
    assert list(smoke_rows) == SMOKE_SIGNED_STAGES and set(smoke_rows.values()) == {"PASSED"}

    smoke_log = fake_log(repo)
    for forbidden in ("node ", "npm ", "cargo ", "build-wheel.sh", "stage_runtime.py", "verify_runtime.py", "--check-only", "--notary-profile"):
        assert not any(forbidden in line for line in smoke_log), (forbidden, smoke_log)
    verify_calls = [line for line in smoke_log if "sign_bundle.py" in line]
    assert len(verify_calls) == 1 and "--verify-only" in verify_calls[0], verify_calls
    assert "--identity" not in verify_calls[0] and "--discover-identity" not in verify_calls[0], verify_calls
    smoke_calls = [line for line in smoke_log if "smoke_bundle.py" in line]
    assert len(smoke_calls) == 2, smoke_calls
    verify_pos = smoke_log.index(verify_calls[0])
    assert all(smoke_log.index(call) > verify_pos for call in smoke_calls), smoke_log
    expected_extracted_app = repo / "dist" / "shell-macos-work" / "final" / "app" / "mobe.app"
    assert all(f"--app {expected_extracted_app} " in call for call in smoke_calls), smoke_calls

    out_names = sorted(item.name for item in final_out.iterdir())
    assert out_names == sorted([
        "BUILD-INFO.txt",
        SIGNED_DMG,
        "SHA256SUMS",
        "bootstrap-manifest.json",
        "sign-bundle.json",
        "sign-preflight.json",
        "smoke-kill9.json",
        "smoke-sigterm.json",
        "verify-bundle.json",
        "verify-signed.json",
        "verify-staged.json",
    ])
    assert not (final_out / "NOT-BUILT.txt").exists()
    assert not (final_out / "NOT-SIGNED.txt").exists()
    assert not (repo / "dist" / "shell-macos-work" / "signed" / "UNFINISHED.txt").exists()
    assert not (repo / "dist" / "shell-macos-work" / "final" / "UNFINISHED.txt").exists()
    info = (final_out / "BUILD-INFO.txt").read_text(encoding="utf-8")
    assert f"commit: {head}" in info and "signing: Developer ID (--developer-id)" in info


@pytest.mark.parametrize("failing_stage", ["verify_signed", "smoke_sigterm", "smoke_kill9"])
def test_post_lock_verify_or_smoke_failure_fails_closed_and_collects_no_dmg(tmp_path: Path, failing_stage: str) -> None:
    repo, head, path = _setup(tmp_path)
    staged = tmp_path / "staged"
    signed_stage = tmp_path / "signed-stage"
    final_out = tmp_path / "signed-out"

    assert run_script(repo, ["--build-only", "--source-sha", head, "--out", str(staged)], path).returncode == 0
    assert run_script(repo, _sign_only_args(head, staged, signed_stage), path).returncode == 0

    (repo.parent / "fake.log").write_text("", encoding="utf-8")
    smoke_res = run_script(
        repo,
        _smoke_signed_args(head, signed_stage, final_out),
        path,
        {"FAKE_FAIL": failing_stage},
    )
    assert smoke_res.returncode == 1
    rows = _summary(smoke_res.stdout)
    assert rows[failing_stage] == "FAILED"
    if failing_stage == "verify_signed":
        assert rows["smoke_sigterm"] == "NOT RUN" and rows["smoke_kill9"] == "NOT RUN"
        assert not any("smoke_bundle.py" in line for line in fake_log(repo))
    assert not (final_out / SIGNED_DMG).exists()
    assert not (final_out / "SHA256SUMS").exists()
    assert not (final_out / "bootstrap-manifest.json").exists()
    assert not (repo / "dist" / "shell-macos-work" / "signed").exists()
    assert not (repo / "dist" / "shell-macos-work" / "final").exists()
    not_signed = (final_out / "NOT-SIGNED.txt").read_text(encoding="utf-8")
    assert f"{failing_stage} (failure)" in not_signed
    assert "11111111-2222-3333-4444-555555555555" in not_signed
    assert "66666666-7777-8888-9999-000000000000" in not_signed

    retry_out = tmp_path / "retry-out"
    (repo.parent / "fake.log").write_text("", encoding="utf-8")
    retry_res = run_script(repo, _smoke_signed_args(head, signed_stage, retry_out), path)
    assert retry_res.returncode == 2
    assert fake_log(repo) == []


def test_failed_sign_only_leaves_no_handoff_and_smoke_signed_refuses_it(tmp_path: Path) -> None:
    repo, head, path = _setup(tmp_path)
    staged = tmp_path / "staged"
    signed_stage = tmp_path / "signed-stage-fail"
    final_out = tmp_path / "signed-out"

    assert run_script(repo, ["--build-only", "--source-sha", head, "--out", str(staged)], path).returncode == 0
    sign_res = run_script(repo, _sign_only_args(head, staged, signed_stage), path, {"FAKE_FAIL": "sign"})
    assert sign_res.returncode == 1
    assert not (signed_stage / "signed-handoff.txt").exists()
    assert (signed_stage / "NOT-SIGNED.txt").is_file()
    not_signed = (signed_stage / "NOT-SIGNED.txt").read_text(encoding="utf-8")
    assert "sign (failure)" in not_signed
    assert "11111111-2222-3333-4444-555555555555" in not_signed
    assert not (repo / "dist" / "shell-macos-work" / "signed").exists()

    (repo.parent / "fake.log").write_text("", encoding="utf-8")
    smoke_res = run_script(repo, _smoke_signed_args(head, signed_stage, final_out), path)
    assert smoke_res.returncode == 2
    assert fake_log(repo) == []


def test_failed_build_only_leaves_no_manifest_and_sign_only_refuses_it(tmp_path: Path) -> None:
    repo, head, path = _setup(tmp_path)
    staged = tmp_path / "staged-fail"
    out = tmp_path / "signed-out"

    build_res = run_script(
        repo,
        ["--build-only", "--source-sha", head, "--out", str(staged)],
        path,
        {"FAKE_FAIL": "verify_bundle"},
    )
    assert build_res.returncode == 1
    assert (staged / "NOT-BUILT.txt").is_file()
    assert not (staged / "stage-manifest.txt").exists()
    assert not (staged / "mobe.app").exists()

    (repo.parent / "fake.log").write_text("", encoding="utf-8")
    sign_res = run_script(repo, _sign_only_args(head, staged, out), path)
    assert sign_res.returncode == 2
    assert "NOT-BUILT.txt" in sign_res.stderr
    assert fake_log(repo) == []


@pytest.mark.parametrize(
    "tamper",
    [
        "missing_dir",
        "missing_manifest",
        "wrong_source_sha",
        "missing_app",
        "tamper_bootstrap_manifest",
        "missing_bootstrap_manifest",
        "missing_verify_bundle",
        "tamper_seed_inputs",
        "tamper_seed_sha",
        "missing_seed_uv",
    ],
)
def test_sign_only_fails_closed_on_missing_or_tampered_staged_artifacts(tmp_path: Path, tamper: str) -> None:
    repo, head, path = _setup(tmp_path)
    staged = tmp_path / "staged"
    out = tmp_path / "signed-out"

    if tamper == "missing_dir":
        res = run_script(repo, _sign_only_args(head, staged, out), path)
        assert res.returncode == 2
        assert fake_log(repo) == []
        return

    build_res = run_script(repo, ["--build-only", "--source-sha", head, "--out", str(staged)], path)
    assert build_res.returncode == 0, build_res.stdout + build_res.stderr
    (repo.parent / "fake.log").write_text("", encoding="utf-8")

    if tamper == "missing_manifest":
        (staged / "stage-manifest.txt").unlink()
    elif tamper == "wrong_source_sha":
        manifest = (staged / "stage-manifest.txt").read_text(encoding="utf-8")
        (staged / "stage-manifest.txt").write_text(manifest.replace(head, "0" * 40), encoding="utf-8")
    elif tamper == "missing_app":
        shutil.rmtree(staged / "mobe.app")
    elif tamper == "tamper_bootstrap_manifest":
        (staged / "bootstrap-manifest.json").write_text('{"tampered": true}\n', encoding="utf-8")
    elif tamper == "missing_bootstrap_manifest":
        (staged / "bootstrap-manifest.json").unlink()
    elif tamper == "tamper_seed_inputs":
        (staged / "mobe.app/Contents/Resources/offline-seed/inputs.json").write_text("different")
    elif tamper == "tamper_seed_sha":
        (staged / "mobe.app/Contents/Resources/offline-seed/SHA256SUMS").write_text("different")
    elif tamper == "missing_seed_uv":
        (staged / "mobe.app/Contents/Resources/offline-seed/uv").unlink()
    elif tamper == "missing_verify_bundle":
        (staged / "verify-bundle.json").unlink()

    res = run_script(repo, _sign_only_args(head, staged, out), path)
    assert res.returncode == 2, res.stdout + res.stderr
    assert fake_log(repo) == []
    assert not out.exists()


@pytest.mark.parametrize(
    "tamper",
    [
        "missing_dir",
        "missing_handoff",
        "bad_verified_flag",
        "wrong_source_sha",
        "missing_signed_app",
        "tamper_dmg",
        "tamper_build_info",
        "tamper_sign_bundle",
    ],
)
def test_smoke_signed_fails_closed_on_missing_or_tampered_handoff(tmp_path: Path, tamper: str) -> None:
    repo, head, path = _setup(tmp_path)
    staged = tmp_path / "staged"
    signed_stage = tmp_path / "signed-stage"
    final_out = tmp_path / "signed-out"

    if tamper == "missing_dir":
        res = run_script(repo, _smoke_signed_args(head, signed_stage, final_out), path)
        assert res.returncode == 2
        assert fake_log(repo) == []
        return

    assert run_script(repo, ["--build-only", "--source-sha", head, "--out", str(staged)], path).returncode == 0
    assert run_script(repo, _sign_only_args(head, staged, signed_stage), path).returncode == 0
    (repo.parent / "fake.log").write_text("", encoding="utf-8")

    if tamper == "missing_handoff":
        (signed_stage / "signed-handoff.txt").unlink()
    elif tamper == "bad_verified_flag":
        text = (signed_stage / "signed-handoff.txt").read_text(encoding="utf-8")
        (signed_stage / "signed-handoff.txt").write_text(text.replace("verified=no", "verified=yes"), encoding="utf-8")
    elif tamper == "wrong_source_sha":
        text = (signed_stage / "signed-handoff.txt").read_text(encoding="utf-8")
        (signed_stage / "signed-handoff.txt").write_text(text.replace(head, "0" * 40), encoding="utf-8")
    elif tamper == "missing_signed_app":
        shutil.rmtree(repo / "dist" / "shell-macos-work" / "signed" / "app" / "mobe.app")
    elif tamper == "tamper_dmg":
        (repo / "dist" / "shell-macos-work" / "signed" / SIGNED_DMG).write_bytes(b"tampered-dmg")
    elif tamper == "tamper_build_info":
        (repo / "dist" / "shell-macos-work" / "signed" / "BUILD-INFO.txt").write_text("tampered\n", encoding="utf-8")
    elif tamper == "tamper_sign_bundle":
        (signed_stage / "sign-bundle.json").write_text('{"tampered": true}\n', encoding="utf-8")

    res = run_script(repo, _smoke_signed_args(head, signed_stage, final_out), path)
    assert res.returncode == 2, res.stdout + res.stderr
    assert fake_log(repo) == []
    assert not final_out.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["--build-only", "--developer-id", "--identity", SHA1, "--notary-profile", "p", "--source-sha", "--sha"],
        ["--build-only", "--from-staged", "/tmp/x"],
        ["--build-only", "--smoke-signed", "/tmp/x", "--source-sha", "--sha"],
        ["--from-staged", "/tmp/x"],
        ["--smoke-signed", "/tmp/x"],
        ["--smoke-signed", "/tmp/x", "--source-sha", "--sha", "--skip-smoke"],
        ["--smoke-signed", "/tmp/x", "--developer-id", "--identity", SHA1, "--notary-profile", "p", "--source-sha", "--sha"],
        ["--skip-prenotarize-launch"],
        ["--build-only", "--skip-prenotarize-launch", "--source-sha", "--sha"],
        ["--developer-id", "--skip-prenotarize-launch", "--identity", SHA1, "--notary-profile", "p", "--source-sha", "--sha"],
        ["--smoke-signed", "/tmp/x", "--skip-prenotarize-launch", "--source-sha", "--sha"],
    ],
)
def test_split_mode_option_conflicts_exit_2_before_any_stage(tmp_path: Path, args: list[str]) -> None:
    repo, head, path = _setup(tmp_path)
    argv = [head if item == "--sha" else item for item in args]
    res = run_script(repo, argv, path)
    assert res.returncode == 2
    assert fake_log(repo) == []
