"""The second start for a new Claude session (#2542) reuses the cache choice of the first and obeys a stop (#2237)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

import mobe.core.edge.adapters.harness.agent_sdk as agent_sdk
from mobe.core.edge.adapters.harness.agent_sdk import sdk_cache
from tests.daemon.harnesses.agent_sdk.cache_choice.support import Index, Rig, write_wheel

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(os.name == "nt", reason="the stand-in uv is a POSIX script"),
]
_WORKER = """
import json, os, sys
options = json.loads(os.environ["MOBE_AGENT_SDK_OPTIONS"])
if "resume" in options:
    print("No conversation found with session ID: " + options["resume"], file=sys.stderr)
    sys.exit(1)
print(json.dumps({"type": "ready", "sessionId": options["sessionId"]}), flush=True)
sys.stdin.readline()
"""


@pytest.fixture
def rig(tmp_path: Path):
    index = Index(write_wheel(tmp_path))
    try:
        yield Rig(tmp_path, index)
    finally:
        index.close()


def _client(rig: Rig, cached: str = "agent"):
    """A client whose saved session is gone, the kinds of processes it started, and the ids it replaced."""

    own_check = "exit 0" if cached == "agent" else 'case " $* " in *" --cache-dir "*) exit 0;; esac; exit 1'
    runs, script, worker = rig.root / "runs", rig.root / "uv", rig.root / "worker.py"
    worker.write_text(_WORKER, encoding="utf-8")
    script.write_text(
        f'#!/bin/sh\ncase " $* " in *" --version "*) echo check >> "{runs}"; {own_check};; esac\n'
        f'case " $* " in *" --offline "*) echo offline-worker >> "{runs}";; *) echo worker >> "{runs}";; esac\n'
        f'exec "{sys.executable}" "{worker}"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    (rig.root / "agents" / "a1" / ".claude" / "projects").mkdir(parents=True)
    replaced: list[str] = []

    def replace(environment, missing: str) -> tuple[str, str]:
        replaced.append(missing)
        return "sessionId", "new"

    return rig.client(uv=str(script), resume="old", on_missing_session=replace), runs, replaced


@pytest.mark.parametrize(("cached", "checks"), [("agent", 1), ("shared", 2)])
async def test_a_new_session_starts_from_the_cache_that_was_chosen_before(rig: Rig, cached: str, checks: int) -> None:
    client, runs, replaced = _client(rig, cached)

    async with client:
        assert client.last_ready == {"type": "ready", "sessionId": "new"}

    assert replaced == ["old"]
    assert runs.read_text().split() == ["check"] * checks + ["offline-worker"] * 2
    assert rig.log.sources == [cached]


@pytest.mark.parametrize(
    ("hindrance", "message"), [("stop_requested", "stopping"), ("busy", "has not ended yet")]
)
async def test_a_stop_before_the_new_session_starts_nothing_and_replaces_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, hindrance: str, message: str
) -> None:
    client, runs, replaced = _client(rig)
    absent = agent_sdk.transcript_is_absent

    def hinder(environment, missing: str) -> bool:
        if hindrance == "stop_requested":
            client._process_group.force_close()
        else:
            monkeypatch.setattr(client._process_group, "stopped", lambda: False)
        return absent(environment, missing)

    monkeypatch.setattr(agent_sdk, "transcript_is_absent", hinder)
    monkeypatch.setattr(sdk_cache, "_REAP_SECONDS", 0.2)

    with pytest.raises(ConnectionError, match=message):
        await client.__aenter__()

    assert replaced == []
    assert runs.read_text().split() == ["check", "offline-worker"]
