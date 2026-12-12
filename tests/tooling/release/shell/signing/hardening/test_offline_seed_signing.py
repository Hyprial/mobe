"""Formal offline-seed signing, re-sealing, precheck, and post-sign verification tests.

Decision record (KP-433; macOS arm64 offline-seed signing):
- Verifies preflight seed precheck refusals (exit 2) before any copy, signature,
  or notarization: missing offline-seed, symlinks, special paths, runtime
  coexistence, missing required entries, unexpanded .whl files, non-arm64
  Mach-O binaries, non-arm64 wheel platform tags, invalid 5-field bootstrap
  manifest (and old 3-field rejection), mismatched seedSha256, inputs.json
  drift, tampered seed files, and missing or bundled inventory module.
- Verifies inside-out signing of all nested seed Mach-Os (including universal
  arm64+x86_64 binaries), re-sealing between sign-inner and sign-app via the
  repository inventory module (never importing or executing bundled seed code
  or binaries), unchanged inputs.json provenance, updated bootstrap-manifest
  seedSha256, and preserved archive veto.
- Verifies final inventory checks after outer app signing, inside the read-only
  mounted final DMG, in --verify-only, and on both the mounted and extracted
  quarantined copies of --verify-only --extract-to.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from tests.tooling.release.shell.signing.bundle.bundle_fakes import (
    COMMIT,
    FAT_ARM64_X86_64,
    FAT_X86_64_ONLY,
    MACHO,
    MACHO_X86_64,
    SEED_MACHOS,
    SEED_WHEEL,
    SHA1,
    TARGET,
    VERSION,
    Bench,
    seal_seed_dir,
    write,
    write_bootstrap_manifest,
    write_zip,
)
from tests.tooling.release.shell.support import ROOT, load

sign_bundle = load("sign_bundle")
DMG = f"mobe_{VERSION}_aarch64-signed.dmg"


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path).install(monkeypatch, sign_bundle)


def _assert_refused(bench: Bench, code: int, needle: str) -> None:
    assert code == 2
    assert "codesign-sign" not in bench.names()
    assert not any(name.startswith("notarytool") for name in bench.names())
    assert not bench.out.exists() and not bench.unfinished.exists()
    evidence = bench.evidence_json()
    assert evidence["verdict"] == "REFUSED"
    assert any(needle in problem for problem in evidence["problems"]), evidence["problems"]


def _verify(bench: Bench, *extra: str, **knobs: str) -> int:
    bench.knob(**knobs)
    return sign_bundle.main(
        [
            "--verify-only",
            "--out",
            str(bench.out),
            "--evidence",
            str(bench.evidence),
            "--root-parent",
            str(bench.tmp),
            *extra,
        ]
    )


def _signed(bench: Bench) -> dict:
    assert sign_bundle.main(bench.argv()) == 0, bench.evidence_json()
    evidence = bench.evidence_json()
    for name in ("calls.jsonl", "notary-count"):
        (bench.state / name).unlink(missing_ok=True)
    bench.evidence.unlink()
    return evidence


def test_default_inventory_module_points_to_repository_offline_seed_module() -> None:
    expected = (ROOT / "packaging" / "clients" / "offline_seed" / "inventory.py").resolve()
    assert sign_bundle.seed_module.REPO_INVENTORY_PATH.resolve() == expected


def test_preflight_refuses_missing_offline_seed_directory(bench: Bench) -> None:
    shutil.rmtree(bench.seed_dir)
    _assert_refused(bench, sign_bundle.main(bench.argv()), "offline-seed")


def test_preflight_refuses_runtime_directory_alongside_offline_seed(bench: Bench) -> None:
    write(bench.app / "Contents" / "Resources" / "runtime" / "marker.txt", b"old")
    _assert_refused(bench, sign_bundle.main(bench.argv()), "runtime")


def test_preflight_refuses_symlink_inside_offline_seed(bench: Bench) -> None:
    (bench.seed_dir / "link.txt").symlink_to("inputs.json")
    _assert_refused(bench, sign_bundle.main(bench.argv()), "regular files and directories")


def test_preflight_refuses_backslash_path_inside_offline_seed(bench: Bench) -> None:
    write(bench.seed_dir / "bad\\name.txt", b"x")
    digest = seal_seed_dir(bench.seed_dir, COMMIT)
    write_bootstrap_manifest(bench.app.parent, digest)
    _assert_refused(bench, sign_bundle.main(bench.argv()), "forbidden")


@pytest.mark.parametrize(
    "missing",
    ["uv", "python/bin/python3.12", "inputs.json", "wheels.py", "inventory.py", "manifest.json", "SHA256SUMS"],
)
def test_preflight_refuses_missing_required_seed_entry(bench: Bench, missing: str) -> None:
    (bench.seed_dir / missing).unlink()
    _assert_refused(bench, sign_bundle.main(bench.argv()), "offline-seed")


def test_preflight_refuses_unexpanded_pure_python_wheel_file_inside_offline_seed(bench: Bench) -> None:
    write_zip(bench.seed_dir / "wheels" / "pure-1.0.0-py3-none-any.whl", {"pure/__init__.py": b""})
    digest = seal_seed_dir(bench.seed_dir, COMMIT)
    write_bootstrap_manifest(bench.app.parent, digest)
    _assert_refused(bench, sign_bundle.main(bench.argv()), ".whl")


@pytest.mark.parametrize("binary", [MACHO_X86_64, FAT_X86_64_ONLY])
def test_preflight_refuses_non_arm64_macho_inside_offline_seed(bench: Bench, binary: bytes) -> None:
    ext = bench.seed_dir / "wheels" / SEED_WHEEL / "mobe" / "_native.cpython-312-darwin.so"
    ext.write_bytes(binary + b"wrong-arch")
    digest = seal_seed_dir(bench.seed_dir, COMMIT)
    write_bootstrap_manifest(bench.app.parent, digest)
    _assert_refused(bench, sign_bundle.main(bench.argv()), "arm64")


def test_universal_arm64_and_x86_64_macho_inside_offline_seed_is_accepted_and_signed(bench: Bench) -> None:
    ext = bench.seed_dir / "wheels" / SEED_WHEEL / "mobe" / "_native.cpython-312-darwin.so"
    ext.write_bytes(FAT_ARM64_X86_64 + b"universal-payload")
    digest = seal_seed_dir(bench.seed_dir, COMMIT)
    write_bootstrap_manifest(bench.app.parent, digest)
    assert sign_bundle.main(bench.argv()) == 0, bench.evidence_json()


def test_preflight_refuses_non_arm64_wheel_platform_tag(bench: Bench) -> None:
    wrong_wheel = "extra-1.0.0-cp312-cp312-macosx_13_0_x86_64.whl"
    write(bench.seed_dir / "wheels" / wrong_wheel / "extra" / "__init__.py", b"")
    digest = seal_seed_dir(bench.seed_dir, COMMIT)
    write_bootstrap_manifest(bench.app.parent, digest)
    _assert_refused(bench, sign_bundle.main(bench.argv()), "platform tag")


@pytest.mark.parametrize("case", ["old-3-fields", "extra-field", "wrong-target", "bad-seed-sha", "seed-sha-mismatch"])
def test_preflight_refuses_invalid_five_field_bootstrap_manifest(bench: Bench, case: str) -> None:
    data = json.loads(bench.bootstrap.read_text(encoding="utf-8"))
    if case == "old-3-fields":
        data.pop("seedSha256")
        data.pop("target")
    elif case == "extra-field":
        data["extra"] = "nope"
    elif case == "wrong-target":
        data["target"] = "x86_64-apple-darwin"
    elif case == "bad-seed-sha":
        data["seedSha256"] = "not-a-sha256"
    else:
        data["seedSha256"] = "f" * 64
    bench.bootstrap.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    needle = "seed" if case == "seed-sha-mismatch" else "bootstrap"
    _assert_refused(bench, sign_bundle.main(bench.argv()), needle)


@pytest.mark.parametrize(
    ("relpath", "needle"),
    [
        (f"wheels/{SEED_WHEEL}/mobe/__init__.py", "digest mismatch"),
        ("python/lib/python3.12/os.py", "SHA256SUMS"),
    ],
)
def test_preflight_refuses_tampered_staged_seed_file_before_signing(bench: Bench, relpath: str, needle: str) -> None:
    write(bench.seed_dir / relpath, b"tampered = True\n")
    _assert_refused(bench, sign_bundle.main(bench.argv()), needle)


def test_preflight_refuses_missing_or_bundled_repository_inventory_module(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sign_bundle.seed_module, "REPO_INVENTORY_PATH", bench.tmp / "missing" / "inventory.py")
    _assert_refused(bench, sign_bundle.main(bench.argv()), "inventory.py")

    bench.reset()
    monkeypatch.setattr(sign_bundle.seed_module, "REPO_INVENTORY_PATH", bench.seed_dir / "inventory.py")
    _assert_refused(bench, sign_bundle.main(bench.argv()), "bundled")


def test_signing_reseals_seed_between_nested_and_outer_app_using_repo_module_without_executing_payload(bench: Bench) -> None:
    staged_bootstrap = json.loads(bench.bootstrap.read_text(encoding="utf-8"))
    staged_seed_sha = staged_bootstrap["seedSha256"]
    staged_inputs_bytes = (bench.seed_dir / "inputs.json").read_bytes()

    assert sign_bundle.main(bench.argv()) == 0, bench.evidence_json()

    evidence = bench.evidence_json()
    steps = [entry["step"] for entry in evidence["steps"]]
    assert steps.index("sign-inner") < steps.index("seal-seed") < steps.index("sign-app") < steps.index("verify-signatures")

    app_in_work = bench.unfinished / "app" / "mobe.app"
    signs = bench.signs()
    inner_targets = [Path(argv[-1]).relative_to(app_in_work).as_posix() for argv in signs[:-2]]
    assert SEED_MACHOS <= set(inner_targets)
    assert Path(signs[-2][-1]) == app_in_work

    signed_app = bench.out / "app" / "mobe.app"
    signed_seed = signed_app / "Contents" / "Resources" / "offline-seed"
    final_seed_sha = hashlib.sha256((signed_seed / "SHA256SUMS").read_bytes()).hexdigest()
    assert final_seed_sha != staged_seed_sha
    assert (signed_seed / "inputs.json").read_bytes() == staged_inputs_bytes

    final_bootstrap = json.loads((bench.out / "bootstrap-manifest.json").read_text(encoding="utf-8"))
    assert set(final_bootstrap) == {"sourceCommit", "track", "installerSha256", "seedSha256", "target"}
    assert final_bootstrap["sourceCommit"] == staged_bootstrap["sourceCommit"]
    assert final_bootstrap["track"] == "stable"
    assert final_bootstrap["installerSha256"] == staged_bootstrap["installerSha256"]
    assert final_bootstrap["target"] == TARGET
    assert final_bootstrap["seedSha256"] == final_seed_sha

    info = (bench.out / "BUILD-INFO.txt").read_text(encoding="utf-8")
    assert f"target: {TARGET}\n" in info
    assert f"staged seed sha256: {staged_seed_sha}\n" in info
    assert f"seed sha256: {final_seed_sha}\n" in info

    assert evidence["seed"]["stagedSeedSha256"] == staged_seed_sha
    assert evidence["seed"]["finalSeedSha256"] == final_seed_sha
    assert evidence["seed"]["target"] == TARGET
    assert evidence["seed"]["wheel"] == SEED_WHEEL
    assert evidence["seed"]["signedMachos"] == len(SEED_MACHOS)
    assert evidence["dmgApp"]["seedSha256"] == final_seed_sha

    inv_calls = bench.inventory_calls()
    ops = [call["op"] for call in inv_calls]
    assert ops[0] == "verify"
    assert "seal" in ops
    assert ops.count("verify") >= 4
    assert all(call["module"] == str(bench.repo_inventory) for call in inv_calls)


def test_archive_veto_blocks_static_library_and_macho_zip_inside_offline_seed(bench: Bench) -> None:
    write(bench.seed_dir / "python" / "lib" / "libpython3.12.a", b"!<arch>\nmember")
    digest = seal_seed_dir(bench.seed_dir, COMMIT)
    write_bootstrap_manifest(bench.app.parent, digest)
    assert sign_bundle.main(bench.argv()) == 1
    assert "codesign-sign" not in bench.names()
    assert any(entry["kind"] == "ar" for entry in bench.evidence_json()["archives"]["otherArchives"])


def test_seal_seed_fails_closed_if_inputs_json_changes_after_staging(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    original_sign = sign_bundle.sign

    def mutating_sign(tools, identity, path, *, runtime=True):
        original_sign(tools, identity, path, runtime=runtime)
        if Path(path).name == "uv":
            inputs = Path(path).parent / "inputs.json"
            inputs.write_bytes(inputs.read_bytes() + b" ")

    monkeypatch.setattr(sign_bundle, "sign", mutating_sign)
    assert sign_bundle.main(bench.argv()) == 1
    evidence = bench.evidence_json()
    assert [entry["step"] for entry in evidence["steps"] if entry["status"] == "FAIL"] == ["seal-seed"]
    assert any("inputs.json" in problem for problem in evidence["problems"])
    assert not bench.out.exists() and not bench.unfinished.exists()


def test_mounted_dmg_seed_tamper_fails_verify_dmg_app_and_detaches(bench: Bench) -> None:
    bench.knob(FAKE_TAMPER="image-seed-sealed")
    assert sign_bundle.main(bench.argv()) == 1
    evidence = bench.evidence_json()
    assert [entry["step"] for entry in evidence["steps"] if entry["status"] == "FAIL"] == ["verify-dmg-app"]
    assert any("SHA256SUMS" in problem or "offline-seed" in problem for problem in evidence["problems"])
    assert len(bench.of("hdiutil-detach")) == 1
    assert not bench.out.exists() and not bench.unfinished.exists()


def test_verify_only_checks_signed_app_seed_and_records_seed_digest(bench: Bench) -> None:
    sign_ev = _signed(bench)
    final_seed_sha = sign_ev["seed"]["finalSeedSha256"]
    target = bench.tmp / "final"
    assert _verify(bench, "--extract-to", str(target)) == 0, bench.evidence_json()
    ev = bench.evidence_json()
    assert ev["verified"]["seedSha256"] == final_seed_sha
    assert ev["verified"]["target"] == TARGET
    assert ev["finalCopy"]["seedSha256"] == final_seed_sha


@pytest.mark.parametrize("damage", ["signed-app-seed", "build-info-seed", "mounted-dmg-seed", "extracted-copy-seed"])
def test_verify_only_fails_when_seed_is_tampered_in_output_mount_or_extract(bench: Bench, damage: str) -> None:
    _signed(bench)
    target = bench.tmp / "final"
    if damage == "signed-app-seed":
        uv_path = bench.out / "app" / "mobe.app" / "Contents" / "Resources" / "offline-seed" / "uv"
        uv_path.write_bytes(uv_path.read_bytes() + b"x")
        seal = bench.out / "app" / "mobe.app" / "Contents" / "_CodeSignature" / "CodeResources"
        assert _verify(bench) == 1
        assert seal.is_file()
        assert [entry["step"] for entry in bench.evidence_json()["steps"] if entry["status"] == "FAIL"] in (["verify-signatures"], ["checksums"])
    elif damage == "build-info-seed":
        info = bench.out / "BUILD-INFO.txt"
        info.write_text(info.read_text(encoding="utf-8").replace("seed sha256: ", "seed sha256: 0"), encoding="utf-8")
        assert _verify(bench) == 1
        assert [entry["step"] for entry in bench.evidence_json()["steps"] if entry["status"] == "FAIL"] == ["checksums"]
    elif damage == "mounted-dmg-seed":
        assert _verify(bench, "--extract-to", str(target), FAKE_TAMPER="image-seed-sealed") == 1
        assert len(bench.of("hdiutil-attach")) == len(bench.of("hdiutil-detach")) == 1
        assert [entry["step"] for entry in bench.evidence_json()["steps"] if entry["status"] == "FAIL"] == ["final-copy"]
    else:
        assert _verify(bench, "--extract-to", str(target), FAKE_TAMPER="copy-seed-sealed") == 1
        assert len(bench.of("hdiutil-attach")) == len(bench.of("hdiutil-detach")) == 1
        assert [entry["step"] for entry in bench.evidence_json()["steps"] if entry["status"] == "FAIL"] == ["final-copy"]


def test_verify_only_fails_closed_even_if_codesign_passes_on_tampered_signed_app_seed(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    _signed(bench)
    uv_path = bench.out / "app" / "mobe.app" / "Contents" / "Resources" / "offline-seed" / "uv"
    uv_path.write_bytes(uv_path.read_bytes() + b"tamper")
    app = bench.out / "app" / "mobe.app"
    digest = hashlib.sha256()
    for item in sorted(app.rglob("*")):
        rel = item.relative_to(app).as_posix()
        if "_CodeSignature" in item.parts or rel == "Contents/CodeResources" or (item.is_dir() and not item.is_symlink()):
            continue
        digest.update(rel.encode() + b"\0")
        digest.update(("link:" + os.readlink(item)).encode() if item.is_symlink() else item.read_bytes())
    (app / "Contents" / "_CodeSignature" / "CodeResources").write_text(f"sealed by {SHA1} {digest.hexdigest()}", encoding="utf-8")

    assert _verify(bench) == 1
    evidence = bench.evidence_json()
    assert [entry["step"] for entry in evidence["steps"] if entry["status"] == "FAIL"] == ["checksums"]
    assert any("SHA256SUMS" in problem or "offline-seed" in problem for problem in evidence["problems"])


def test_macho_in_non_seed_zip_still_blocked_by_archive_veto(bench: Bench) -> None:
    write_zip(bench.app / "Contents" / "Resources" / "pkg" / "bad.zip", {"a.so": MACHO + b"bad"})
    assert sign_bundle.main(bench.argv()) == 1
    assert "codesign-sign" not in bench.names()
    assert bench.evidence_json()["archives"]["withMacho"] == ["Contents/Resources/pkg/bad.zip"]


def test_seed_precheck_allows_uv_licenses_and_pruned_tcltk_static_lib_provenance_but_rejects_license_symlink(bench: Bench) -> None:
    assert (bench.seed_dir / "uv-licenses" / "LICENSE-APACHE").is_file()
    inputs = json.loads((bench.seed_dir / "inputs.json").read_text(encoding="utf-8"))
    assert any(entry["path"].endswith(".a") for entry in inputs["pruned"])
    assert any("tcl" in entry["path"] for entry in inputs["pruned"])
    assert sign_bundle.main(bench.argv()) == 0, bench.evidence_json()
    signed_seed = bench.out / "app" / "mobe.app" / "Contents" / "Resources" / "offline-seed"
    assert (signed_seed / "uv-licenses" / "LICENSE-APACHE").read_bytes() == b"Apache License 2.0\n"
    assert json.loads((signed_seed / "inputs.json").read_text(encoding="utf-8")) == inputs

    bench.reset()
    (bench.seed_dir / "uv-licenses" / "bad-link").symlink_to("LICENSE-APACHE")
    _assert_refused(bench, sign_bundle.main(bench.argv()), "regular files and directories")
