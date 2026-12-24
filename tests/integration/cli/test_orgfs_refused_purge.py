"""Discover and explicitly purge refused spaces through the real CLI."""

import json
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from tests.daemon.orgfs.batch_commit.support import open_runtime
from tests.integration.cli.isolated_daemon import NODE, OWNER, environment, run_cli, start_daemon


_WITH_TEST_REGISTRY = """\
from mobe.cli import main
from mobe.core.domain.cells.kinds.org.network.create import handler
from tests.support.org_registry_claim.backend import FakeOrgRegistryBackend

registry = FakeOrgRegistryBackend()
execute = handler.execute_create_claim

def claim(_claim_fn, plan, *, network_isolated, **kwargs):
    assert network_isolated and not kwargs['allow_existing_default']
    return execute(registry.claim_org, plan, **kwargs)

handler.execute_create_claim = claim
main()
"""


@pytest.mark.parametrize(("remove", "reason"), [
    ("space.json", "unknown-space-json"),
    ("meta.delta", "owner-metadata-missing"),
])
@pytest.mark.parametrize("local_author", [False, True])
def test_cli_checks_refused_space_by_uuid_from_startup_log(tmp_path, remove, reason, local_author):
    root = tmp_path
    env = environment(root)
    env.update(
        MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_AUTOSTART="0",
        PYTHONPATH=str(Path(__file__).resolve().parents[3]),
    )
    state = Path(env["HARNESS_STATE_DIR"])
    sid = str(uuid4())
    author = f"user:{OWNER}" if local_author else "user:foreign"
    runtime = open_runtime(state, author=author)
    try:
        runtime.facade.create_space("private space name", space_id=sid)
        runtime.facade.mkdir(sid, "private directory name")
    finally:
        runtime.close()
    space = state / "orgfs" / "spaces" / sid
    (space / remove).unlink()

    def cli(*args, exit_code=0):
        result = run_cli(env, [*args, "--json"])
        assert result["exitCode"] == exit_code, result
        return json.loads(result["stdout"])

    for starts in (1, 2):
        process, log = start_daemon(root, env, cli_entrypoint=("-c", _WITH_TEST_REGISTRY))
        try:
            assert cli("org", "fs", "space", "list")["spaces"] == []
            if starts == 1:
                text = run_cli(env, ["log", "--event", "orgfs.space"])
                assert text["exitCode"] == 0, text
                assert sid in text["stdout"] and reason in text["stdout"]
            entries = cli("log", "--event", "orgfs.space")["entries"]
            diagnostics = [row for row in entries if row.get("reason") == reason]
            assert len(diagnostics) == starts
            for row in diagnostics:
                assert row["spaceId"] == sid
                assert row["name"] == NODE
                assert set(row) == {"ts", "level", "component", "name", "event", "spaceId", "reason"}
            assert space.exists()
            if starts == 2:
                found_id = diagnostics[-1]["spaceId"]
                assert cli("org", "fs", "purge", "run", found_id, exit_code=1)["ok"] is False
                assert space.exists()
                if local_author:
                    command = ["org", "fs", "purge", "run", found_id, "--yes"]
                    message = "This device holds changes you made in this space, so it cannot be purged."
                    if remove == "space.json":
                        message += " The file space.json is missing. Put it back and restart the daemon."
                    refused = cli(*command, exit_code=1)
                    assert refused == {
                        "ok": False,
                        "code": "space-purge-refused",
                        "error": message,
                        "data": {"spaceId": found_id, "reason": "local-tree-author"},
                    }
                    human = run_cli(env, command)
                    assert human["exitCode"] == 1 and human["stdout"] == "", human
                    assert human["stderr"].strip() == f"mobe: {message}"
                    assert space.exists()
                else:
                    purged = cli("org", "fs", "purge", "run", found_id, "--yes")
                    assert purged["purged"] is True and purged["spaceId"] == found_id
                    assert not space.exists()
                    created = cli("org", "create", "Recreated", "--space-id", found_id)
                    assert created["spaceId"] == found_id
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            finally:
                log.close()
