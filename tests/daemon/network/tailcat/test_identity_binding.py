"""F6: a Tailcat identity is stable on one machine and heals copied homes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import mobe.core.edge.adapters.transport.network.tailcat.keys as keys_module
from mobe.core.edge.adapters.transport.network.tailcat import (
    BINARY_ENV,
    ensure_device_key,
    reissue_device_key,
)
from mobe.core.edge.adapters.transport.network.tailcat.binary import (
    SIDECAR_PROTOCOL_VERSION,
    TailcatSidecarError,
)
from mobe.kernel import MachineIdentity
from mobe.core.domain.cells.kinds.user.device import MachineBinding
from mobe.identity import machine_binding_path, read_device_record
from mobe.kernel.impl.manysys.fs import account
from mobe.kernel.impl.manysys.fs.account import MachineIdentifier, MachineIdentityStatus


def _rotating_genkey(tmp_path: Path) -> Path:
    """Fake genkey: ``--force`` returns distinct public halves, never secrets."""

    script = tmp_path / "mobe-tailcat"
    script.write_text(
        "#!/bin/sh\n"
        "FORCE=0\n"
        "while [ $# -gt 0 ]; do\n"
        '  case "$1" in\n'
        '    --out) OUT="$2"; shift 2;;\n'
        "    --force) FORCE=1; shift;;\n"
        "    *) shift;;\n"
        "  esac\n"
        "done\n"
        'if [ "$FORCE" = 1 ]; then N=rotated; CODE=0; '
        'else N=original; [ -f "$OUT" ] && CODE=3 || CODE=0; fi\n'
        'printf \'{"v":3}\' > "$OUT"\n'
        'chmod 600 "$OUT"\n'
        f'printf \'{{"v":{SIDECAR_PROTOCOL_VERSION},"serverPublic":"nodekey:server-%s",'
        '"clientPublic":"nodekey:client-%s"}\\n\' "$N" "$N"\n'
        "exit $CODE\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _provision(
    home: Path,
    binary: Path,
    monkeypatch,
    fingerprint: str,
    source: str = "linux-machine-id",
):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(
        keys_module, "machine_identity", lambda: MachineIdentity("known", source, fingerprint)
    )
    return ensure_device_key(
        home,
        owner="tester",
        device_id="node-a",
        environ={BINARY_ENV: str(binary)},
    )


def test_copied_home_on_another_machine_reissues(
    tmp_path: Path, monkeypatch, caplog
) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    source = tmp_path / "source"
    original = _provision(
        source, binary, monkeypatch, "a" * 64, source="fallback-host-node"
    )
    clone = tmp_path / "clone"
    shutil.copytree(source, clone)

    rotated = _provision(
        clone, binary, monkeypatch, "b" * 64, source="linux-machine-id"
    )

    assert rotated.server_public != original.server_public
    assert rotated.client_public != original.client_public
    assert rotated.key_generation == original.key_generation + 1
    binding = json.loads(machine_binding_path(clone).read_text("utf-8"))
    assert binding["machineFingerprint"] == "b" * 64
    assert binding["machineSource"] == "linux-machine-id"
    assert binding["lastReason"] == "copied-home"
    assert binding["pendingEvent"]["reason"] == "copied-home"
    assert "fallback-host-node" in caplog.text
    assert "linux-machine-id" in caplog.text
    assert "a" * 64 not in caplog.text
    assert "b" * 64 not in caplog.text
    assert "tester" not in caplog.text
    assert "node-a" not in caplog.text
    assert len(binding["pendingEvent"]["oldIdentityHash"]) == 12
    assert len(binding["pendingEvent"]["newIdentityHash"]) == 12


def test_same_machine_keeps_a_stable_identity(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    first = _provision(home, binary, monkeypatch, "a" * 64)
    second = _provision(home, binary, monkeypatch, "a" * 64)

    assert second == first
    assert second.key_generation == 1


def test_unreadable_identity_keeps_existing_device_key_and_binding(
    tmp_path: Path, monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    first = _provision(home, binary, monkeypatch, "a" * 64)
    key_path = home / "state" / "tailcat" / "device.json"
    binding_path = machine_binding_path(home)
    original_key = key_path.read_bytes()
    original_binding = binding_path.read_bytes()
    monkeypatch.setattr(
        keys_module, "machine_identity", lambda: MachineIdentity("unreadable", "test", None)
    )

    current = ensure_device_key(
        home,
        owner="tester",
        device_id="node-a",
        environ={BINARY_ENV: str(binary)},
    )

    assert current == first
    assert key_path.read_bytes() == original_key
    assert binding_path.read_bytes() == original_binding


def test_unreadable_identity_does_not_create_device_key(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setattr(
        keys_module, "machine_identity", lambda: MachineIdentity("unreadable", "test", None)
    )

    with pytest.raises(TailcatSidecarError, match="machine identity unavailable"):
        ensure_device_key(
            home,
            owner="tester",
            device_id="node-a",
            environ={BINARY_ENV: str(binary)},
        )

    assert not (home / "state" / "tailcat" / "device.json").exists()
    assert not machine_binding_path(home).exists()


def test_directory_conflict_reissue_waits_for_readable_identity(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    original = _provision(home, binary, monkeypatch, "a" * 64)
    key_path = home / "state" / "tailcat" / "device.json"
    binding_path = machine_binding_path(home)
    key_before = key_path.read_bytes()
    binding_before = binding_path.read_bytes()
    monkeypatch.setattr(
        keys_module, "machine_identity", lambda: MachineIdentity("unreadable", "test", None)
    )

    assert reissue_device_key(
        home,
        reason="directory-conflict",
        conflict_token="c" * 64,
        environ={BINARY_ENV: str(binary)},
    ) is None
    assert key_path.read_bytes() == key_before
    assert binding_path.read_bytes() == binding_before

    monkeypatch.setattr(
        keys_module, "machine_identity", lambda: MachineIdentity("known", "test", "a" * 64)
    )
    rotated = reissue_device_key(
        home,
        reason="directory-conflict",
        conflict_token="c" * 64,
        environ={BINARY_ENV: str(binary)},
    )
    assert rotated is not None
    assert rotated.key_generation == original.key_generation + 1


def test_legacy_identity_is_adopted_not_reissued(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    first = _provision(home, binary, monkeypatch, "a" * 64)
    machine_binding_path(home).unlink()

    adopted = _provision(home, binary, monkeypatch, "b" * 64)

    assert adopted == first
    assert (
        json.loads(machine_binding_path(home).read_text("utf-8"))["machineFingerprint"]
        == "b" * 64
    )


def test_old_machine_binding_record_parses_without_machine_source() -> None:
    binding = MachineBinding.from_record(
        {
            "version": 1,
            "machineFingerprint": "a" * 64,
            "firstPublishedAt": None,
        }
    )

    assert binding.machine_source is None
    assert "machineSource" not in binding.as_record()


def test_directory_signal_reissues_once_and_only_once(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    first = _provision(home, binary, monkeypatch, "a" * 64)

    rotated = reissue_device_key(
        home,
        reason="directory-conflict",
        conflict_token="c" * 64,
        environ={BINARY_ENV: str(binary)},
    )
    duplicate = reissue_device_key(
        home,
        reason="directory-conflict",
        conflict_token="c" * 64,
        environ={BINARY_ENV: str(binary)},
    )

    assert rotated is not None
    assert rotated.key_generation == first.key_generation + 1
    assert duplicate is None
    assert read_device_record(home) == rotated
    event = json.loads(machine_binding_path(home).read_text("utf-8"))["pendingEvent"]
    assert event["reason"] == "directory-conflict"
    assert len(event["oldIdentityHash"]) == 12
    assert len(event["newIdentityHash"]) == 12


def test_a_released_binding_keeps_its_device_key(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    released = "bb5c70eb48cf51e7cdae7cc4df9f0ba6936aa1559546314add9e256ac8b2989b"
    monkeypatch.setattr(
        account,
        "host_machine_identifier",
        lambda: MachineIdentifier(MachineIdentityStatus.KNOWN, "linux-machine-id", "0" * 32),
    )
    home = tmp_path / "home"
    path = machine_binding_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"version": 1, "machineFingerprint": released, "firstPublishedAt": None}),
        encoding="utf-8",
    )
    first = ensure_device_key(
        home, owner="tester", device_id="node-a", environ={BINARY_ENV: str(_rotating_genkey(tmp_path))}
    )
    assert first.server_public == "nodekey:server-original"
    assert json.loads(path.read_text(encoding="utf-8")).get("lastReason") != "copied-home"


@pytest.mark.parametrize("changed", [{"owner": "mallory"}, {"device_id": "node-b"}])
def test_unreadable_identity_refuses_another_owner_or_device(
    tmp_path: Path, monkeypatch, changed
) -> None:  # type: ignore[no-untyped-def]
    binary = _rotating_genkey(tmp_path)
    home = tmp_path / "home"
    _provision(home, binary, monkeypatch, "a" * 64)
    before = read_device_record(home)
    monkeypatch.setattr(
        keys_module, "machine_identity", lambda: MachineIdentity("unreadable", "linux-machine-id", None)
    )
    request = {"owner": "tester", "device_id": "node-a", **changed}
    with pytest.raises(TailcatSidecarError):
        ensure_device_key(home, environ={BINARY_ENV: str(binary)}, **request)
    assert read_device_record(home) == before
