"""AT06: declared dependencies and the credential envelope are enforced.

Card 355 item 1 asks the manifest to declare what the bundle does *not* carry
(an external config or cwd the target must supply, a platform binary), and
item 4 asks the pre-receive gate to refuse a bundle whose declared file is
missing instead of degrading into "this bundle simply has no credentials".
"""

from __future__ import annotations


from dataclasses import replace
import hashlib
from pathlib import Path

import pytest

from mobe.core.engine.transfer.archive.bundle import (
    CREDENTIAL_PATHS,
    BundleDeclarationMissing,
    BundleError,
    BundleManifestError,
    export_bundle,
    load_manifest,
    validate_bundle,
    write_manifest)
from mobe.core.engine.transfer.landing.receive import receive_bundle

OWNER = "owner@example.com"
ACTOR = "codex-sw"
CREATED_AT = "2026-10-01T01:00:00+08:00"

#: A file that looks like an ELF binary: the export must not carry it.
_ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 24


def _source_home(tmp_path: Path) -> Path:
    home = tmp_path / "source"
    (home / "config").mkdir(parents=True)
    (home / "config" / "agent.json").write_text('{"model": "x"}\n')
    (home / "bin").mkdir()
    (home / "bin" / "tool").write_bytes(_ELF)
    return home


def test_a_platform_binary_is_declared_not_carried(tmp_path: Path) -> None:
    home = _source_home(tmp_path)
    bundle_dir = tmp_path / "bundle"

    manifest = export_bundle(
        home,
        bundle_dir,
        owner=OWNER,
        actor=ACTOR,
        source_machine="laptop",
        created_at=CREATED_AT,
    )

    assert "bin/tool" not in {entry.path for entry in manifest.entries}
    assert not (bundle_dir / "payload" / "bin" / "tool").exists()
    carried = {item["path"] for item in manifest.dependencies}
    assert carried == {"bin/tool"}
    binary = next(item for item in manifest.target_must_provide())
    assert binary["kind"] == "binary" and binary["present"] is False
    assert binary["path"] == "bin/tool"
    assert "not carried" in str(binary["note"])
    validate_bundle(bundle_dir)

    # The receive receipt repeats what the target has to provide itself.
    receipt = receive_bundle(
        bundle_dir,
        tmp_path / "landed",
        dry_run=True,
    ).as_dict()
    assert receipt["target_must_provide"] == [dict(binary)]


def test_a_declared_dependency_the_bundle_lacks_refuses_validation(
    tmp_path: Path,
) -> None:
    home = _source_home(tmp_path)
    bundle_dir = tmp_path / "bundle"
    export_bundle(
        home,
        bundle_dir,
        owner=OWNER,
        actor=ACTOR,
        source_machine="laptop",
        created_at=CREATED_AT,
        dependencies=(
            {"kind": "external-config", "present": True, "path": "config/agent.json"},
        ),
    )

    manifest = load_manifest(bundle_dir)
    assert manifest.dependencies[0]["kind"] == "external-config"

    # Present in the bundle: fine.  Swap it for a path nobody carries: refuse.
    validate_bundle(bundle_dir)
    write_manifest(
        bundle_dir,
        replace(
            manifest,
            dependencies=(
                {"kind": "external-config", "present": True, "path": "cwd/notes.md"},
            ),
        ),
    )

    with pytest.raises(BundleDeclarationMissing) as refused:
        validate_bundle(bundle_dir)

    assert refused.value.code == "bundle_declaration_missing"
    assert "cwd/notes.md" in str(refused.value)


def test_manifest_rejects_legacy_credential_envelope(tmp_path: Path) -> None:
    home = tmp_path / "source"
    home.mkdir()
    manifest = export_bundle(home, tmp_path / "bundle", owner=OWNER, actor=ACTOR,
                             source_machine="source", created_at=CREATED_AT)
    body = manifest.as_dict()
    body["credential_envelope"] = "secrets/transfer/envelope.json"
    with pytest.raises(BundleError, match="Credential envelopes"):
        type(manifest).from_dict(body)


def _register_payload_file(bundle_dir: Path, relative: str) -> None:
    data = b"SYNTHETIC-NOT-A-CREDENTIAL\n"
    target = bundle_dir / "payload" / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    target.chmod(0o600)
    manifest = load_manifest(bundle_dir)
    entry = replace(manifest.entries[0], path=relative, size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(), mode=0o600)
    write_manifest(bundle_dir, replace(manifest, entries=(*manifest.entries, entry)))


@pytest.mark.parametrize("path", [
    "secrets/entry",
    "secrets/native/codex/auth.json",
    "state/credential-backups/codex/auth.json",
    "workspace/notes.md",
])
def test_landing_refuses_resealed_credential_entries(tmp_path: Path, path: str) -> None:
    home = _source_home(tmp_path)
    bundle_dir = tmp_path / "bundle"
    export_bundle(home, bundle_dir, owner=OWNER, actor=ACTOR,
                  source_machine="source", created_at=CREATED_AT)
    _register_payload_file(bundle_dir, path)
    landed = tmp_path / "landed"
    if path.startswith(CREDENTIAL_PATHS):
        with pytest.raises(BundleManifestError, match="Credential files cannot be landed"):
            validate_bundle(bundle_dir)
        with pytest.raises(BundleManifestError, match="Credential files cannot be landed"):
            receive_bundle(bundle_dir, landed)
        assert not landed.exists()
    else:
        assert path in {entry.path for entry in validate_bundle(bundle_dir).entries}


@pytest.mark.parametrize("path", ["secrets/entry", "state/credential-backups/codex/auth.json", "config/agent.json"])
def test_extra_file_collision_refuses_the_export(tmp_path, path):
    home = tmp_path / "source"
    (home / "config").mkdir(parents=True)
    (home / "config/agent.json").write_text("{}")
    destination = tmp_path / "bundle"
    with pytest.raises(BundleError):
        export_bundle(home, destination, owner=OWNER, actor=ACTOR, source_machine="source",
                      created_at=CREATED_AT, extra_files={path: (b"fixture", 0o600)})
    assert not destination.exists()
