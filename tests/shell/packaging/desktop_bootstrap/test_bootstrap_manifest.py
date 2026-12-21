"""Pin the bootstrap manifest and unchanged macOS signing record contract.

Decision record (2026-12-11): these tests call ``cmd_emit_macos`` directly with
local DMG and evidence fixtures. The bootstrap record describes the actual
repository install.sh bytes and the packaging track (#1598: an internal build
used to say stable, so a first launch without the CLI joined stable). Formal
signing checks remain active, while runtime manifests no longer satisfy input
admission or appear in normalized output.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from scripts.build.client_packaging_manifest import cmd_emit_macos
from tests.shell.packaging.desktop_bootstrap.support import (
    INSTALL_SHA256,
    ROOT,
    SOURCE_COMMIT,
)

APP_NOTARY_ID = "11111111-2222-3333-4444-555555555555"
DMG_NOTARY_ID = "66666666-7777-8888-9999-000000000000"
TEAM_ID = "ABCDE12345"
FORMAL_SIGNING_KEYS = {
    "mode",
    "method",
    "teamId",
    "notarized",
    "stapled",
    "notaryProfile",
    "notarySubmissions",
    "notarySubmissionIds",
    "distributable",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_bootstrap(out_dir: Path, track: str = "internal") -> Path:
    path = out_dir / "bootstrap-manifest.json"
    path.write_text(
        json.dumps(
            {
                "sourceCommit": SOURCE_COMMIT,
                "track": track,
                "installerSha256": INSTALL_SHA256,
                "target": "aarch64-apple-darwin",
                "seedSha256": "a" * 64,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_formal_evidence(out_dir: Path, *, accepted: tuple[str, ...] = ("app", "dmg")) -> None:
    submissions = {
        "app": APP_NOTARY_ID,
        "dmg": DMG_NOTARY_ID,
    }
    info = ["team id: ABCDE12345"]
    info.extend(f"{label}: {identifier} Accepted" for label, identifier in submissions.items())
    (out_dir / "BUILD-INFO.txt").write_text("\n".join(info) + "\n", encoding="utf-8")
    (out_dir / "sign-bundle.json").write_text(
        json.dumps(
            {
                "verdict": "PASS",
                "team": TEAM_ID,
                "notary": [
                    {"label": label, "id": submissions[label], "status": "Accepted"}
                    for label in accepted
                ],
            }
        ),
        encoding="utf-8",
    )
    (out_dir / "verify-signed.json").write_text('{"verdict": "PASS"}\n', encoding="utf-8")


def _emit(out_dir: Path, mode: str) -> dict[str, Any]:
    args = argparse.Namespace(out_dir=str(out_dir), mode=mode)
    assert cmd_emit_macos(args) == 0
    return json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _manifest_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_SHA", SOURCE_COMMIT)
    monkeypatch.setenv("MOBE_RELEASE_TRACK", "internal")
    monkeypatch.setenv("EXPECTED_VERSION", "0.5.6+g1234567")
    monkeypatch.setenv("EXPECTED_TEAM_ID", TEAM_ID)
    monkeypatch.setenv("NOTARY_PROFILE", "mobe-notary")


def test_candidate_emits_bootstrap_instead_of_runtime_and_only_the_dmg(tmp_path: Path) -> None:
    dmg = tmp_path / "mobe_0.5.6_aarch64.dmg"
    dmg.write_bytes(b"candidate dmg\n")
    bootstrap = _write_bootstrap(tmp_path)

    manifest = _emit(tmp_path, "candidate")

    assert "runtimeManifest" not in manifest
    record = manifest["bootstrapManifest"]
    assert isinstance(record, dict)
    assert record["filename"] == bootstrap.name
    assert record["bytes"] == bootstrap.stat().st_size
    assert record["sha256"] == _sha256(bootstrap)
    assert record["track"] == "internal"
    assert record["seedSha256"] == "a" * 64
    assert record["target"] == "aarch64-apple-darwin"
    assert INSTALL_SHA256 in json.dumps(record, sort_keys=True)
    assert manifest["track"] == "internal"
    assert manifest["signing"] == {
        "mode": "candidate",
        "method": "ad-hoc",
        "distributable": False,
    }
    assert manifest["artifacts"] == [
        {
            "filename": dmg.name,
            "kind": "dmg",
            "bytes": dmg.stat().st_size,
            "sha256": _sha256(dmg),
        }
    ]


def test_legacy_runtime_manifest_does_not_replace_required_bootstrap(tmp_path: Path) -> None:
    (tmp_path / "mobe_0.5.6_aarch64.dmg").write_bytes(b"candidate dmg\n")
    (tmp_path / "runtime-manifest.json").write_text('{"files": []}\n', encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        _emit(tmp_path, "candidate")

    assert "bootstrap-manifest.json" in str(raised.value)


@pytest.mark.parametrize("field,value", [("track", "stable"), ("track", "nightly"), ("installerSha256", "0" * 64), ("target", "x86_64-apple-darwin"), ("seedSha256", "x" * 64)])
def test_bootstrap_must_name_the_packaging_track_and_actual_installer_bytes(
    tmp_path: Path, field: str, value: str
) -> None:
    (tmp_path / "mobe_0.5.6_aarch64.dmg").write_bytes(b"candidate dmg\n")
    bootstrap = _write_bootstrap(tmp_path)
    payload = json.loads(bootstrap.read_text(encoding="utf-8"))
    payload[field] = value
    bootstrap.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        _emit(tmp_path, "candidate")

    message = str(raised.value).lower()
    assert "runtime-manifest.json" not in message
    assert "bootstrap" in message or "install" in message or "track" in message


def test_formal_signing_shape_and_dmg_artifact_stay_release_compatible(tmp_path: Path) -> None:
    dmg = tmp_path / "mobe_0.5.6_aarch64-signed.dmg"
    dmg.write_bytes(b"formal signed dmg\n")
    _write_bootstrap(tmp_path)
    _write_formal_evidence(tmp_path)

    manifest = _emit(tmp_path, "formal")

    signing = manifest["signing"]
    assert isinstance(signing, dict)
    assert set(signing) == FORMAL_SIGNING_KEYS
    assert signing == {
        "mode": "formal",
        "method": "developer-id",
        "teamId": TEAM_ID,
        "notarized": True,
        "stapled": True,
        "notaryProfile": "mobe-notary",
        "notarySubmissions": [
            {"label": "app", "id": APP_NOTARY_ID, "status": "Accepted"},
            {"label": "dmg", "id": DMG_NOTARY_ID, "status": "Accepted"},
        ],
        "notarySubmissionIds": [APP_NOTARY_ID, DMG_NOTARY_ID],
        "distributable": "yes",
    }
    assert signing["notarySubmissions"] == [
        {"label": "app", "id": APP_NOTARY_ID, "status": "Accepted"},
        {"label": "dmg", "id": DMG_NOTARY_ID, "status": "Accepted"},
    ]
    assert "runtimeManifest" not in manifest
    assert manifest["bootstrapManifest"]["track"] == "internal"
    assert [item["filename"] for item in manifest["artifacts"]] == [dmg.name]
    assert [item["kind"] for item in manifest["artifacts"]] == ["dmg"]


def test_readme_lists_the_complete_formal_signing_key_set() -> None:
    readme = (ROOT / "packaging" / "clients" / "README.md").read_text(encoding="utf-8")
    record = readme.split("record remains ", 1)[1].split(";", 1)[0]

    assert set(re.findall(r"`([A-Za-z][A-Za-z0-9]*)`", record)) == FORMAL_SIGNING_KEYS


def test_formal_mode_still_rejects_an_unsigned_dmg_name(tmp_path: Path) -> None:
    (tmp_path / "mobe_0.5.6_aarch64.dmg").write_bytes(b"not signed\n")
    _write_bootstrap(tmp_path)
    _write_formal_evidence(tmp_path)

    with pytest.raises(SystemExit) as raised:
        _emit(tmp_path, "formal")

    assert "-signed.dmg" in str(raised.value)


def test_formal_mode_still_requires_accepted_app_and_dmg_notary_records(tmp_path: Path) -> None:
    (tmp_path / "mobe_0.5.6_aarch64-signed.dmg").write_bytes(b"formal signed dmg\n")
    _write_bootstrap(tmp_path)
    _write_formal_evidence(tmp_path, accepted=("app",))

    with pytest.raises(SystemExit) as raised:
        _emit(tmp_path, "formal")

    assert "app and dmg" in str(raised.value)
