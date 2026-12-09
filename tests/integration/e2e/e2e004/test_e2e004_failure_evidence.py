import os
from pathlib import Path

import pytest

from mobe.kernel import listen_local_ipc
from tests.integration.e2e.e2e004.test_e2e004_outbound_daemon_owner import load_runner


def test_failure_preserves_gateway_evidence_with_live_daemon_state(
    tmp_path, monkeypatch, capsys
):
    runner = load_runner()
    monkeypatch.setenv("MOBE_E2E_ROOT", str(tmp_path))
    evidence = {
        "evidence.ndjson": '{"kind":"gateway.ready"}\n',
        "gateway-1.stdout": "first gateway output\n",
        "gateway-1.stderr": "first gateway error\n",
        "gateway-2.stdout": "second gateway output\n",
        "gateway-2.stderr": "second gateway error\n",
    }
    listener = None
    failure = runner.ContractFailure("original failure")
    try:
        with pytest.raises(runner.ContractFailure) as caught:
            with runner._FailurePreservingTempDir(
                prefix="a16-", dir=runner._flow.short_temp_root()
            ) as temporary:
                root = Path(temporary)
                for name, text in evidence.items():
                    (root / name).write_text(text)
                secrets = root / "outbound-daemon" / "home" / "secrets"
                secrets.mkdir(parents=True)
                (secrets / "credential.json").write_text("injected credential fixture")
                if os.name != "nt":
                    (secrets / "linked-credential.json").symlink_to(tmp_path / "missing-credential")
                listener = listen_local_ipc(root / "outbound-daemon" / "daemon.sock")
                raise failure
    finally:
        if listener is not None:
            listener.close()

    assert caught.value is failure
    assert not root.exists()
    assert "failure-state preserve failed" not in capsys.readouterr().err
    preserved = tmp_path / "artifacts" / "E2E-004"
    assert {file.name: file.read_text() for file in preserved.iterdir()} == evidence


@pytest.mark.skipif(os.name == "nt", reason="Windows may disallow symlink creation")
def test_preservation_does_not_follow_symlinks_named_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = load_runner()
    monkeypatch.setenv("MOBE_E2E_ROOT", str(tmp_path))
    fixture = tmp_path / "fixture"
    fixture.write_text("private fixture")
    with pytest.raises(runner.ContractFailure):
        with runner._FailurePreservingTempDir(dir=tmp_path) as temporary:
            root = Path(temporary)
            (root / "evidence.ndjson").write_text('{"kind":"gateway.ready"}\n')
            (root / "gateway-1.stderr").symlink_to(fixture)
            raise runner.ContractFailure("fixture failure")

    preserved = tmp_path / "artifacts" / "E2E-004"
    assert sorted(file.name for file in preserved.iterdir()) == ["evidence.ndjson"]
