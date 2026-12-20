"""Managed Codex must distinguish a live, unused thread from a resume target."""
from mobe.core.app.application.wiring.delivery_hooks import recorded_codex_versions
from mobe.core.app.actor_custody import standalone_actor_host_registry

import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app import DesiredStateStore
from mobe.core.runtime.ports import HarnessResultStatus
from mobe.core.edge.adapters.harness.codex import (
    CodexAgentHomeError,
    CodexAppServerClient,
    CodexAppServerProcess,
)
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, CompleteChildEnvironment
from mobe.core.runtime.ports import ModelExecution

from ..support import FAKE_CODEX, delivery, read_log, spec, wait_for_results


def _gateway(home, bound, mode):
    home.mkdir(mode=0o700, exist_ok=True)
    env = {
        "MOBE_AGENT_DIR": str(home),
        "FAKE_CODEX_LOG": str(home / "wire.jsonl"),
        "FAKE_CODEX_MODE": mode,
    }
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    launch = ChildEnvironmentLaunch(
        CompleteChildEnvironment(tuple(env.items())), bound.name,
        model_execution=ModelExecution(bound.model, "http://127.0.0.1:9876"),
    )
    return {"command": (sys.executable, str(FAKE_CODEX)), "complete_launch": launch}


def _bound(tmp_path):
    return replace(
        spec(cwd=str(tmp_path)), model="group/work",
        model_binding={"bindingRef": "test", "bindingRevision": 1},
    )


def test_idle_restart_then_first_turn_and_resume(tmp_path):
    home = tmp_path / "agent"
    path = tmp_path / "desired-state.json"
    bound = _bound(tmp_path)
    store = DesiredStateStore(path)
    store.save(replace(store.load(), schema_version=4, harnesses=(bound,)))
    key = ("codex", bound.name, bound.name)
    for phase in ("idle", "first-turn", "restore"):
        store = DesiredStateStore(path)
        saved, = store.load().harnesses
        process = CodexAppServerProcess(saved, actor_host_fallback=standalone_actor_host_registry, recorded_codex_versions=recorded_codex_versions, **_gateway(home, saved, "complete"))
        try:
            assert process.wait_ready(timeout=10), process.last_error
            if phase == "first-turn":
                assert process.enqueue(delivery("d-1", "work"))
                result, = wait_for_results(process, 1)
                assert result.status is HarnessResultStatus.COMPLETED
            ref = process.session_ref
            store.sync_harness_session_refs({key: ref} if ref else {})
            assert store.load().harnesses[0].session_ref == (
                None if phase == "idle" else "codex-thread-1"
            )
        finally:
            process.stop()
    wire = read_log(home / "wire.jsonl")
    assert [m["method"] for m in wire if m["method"] in {"thread/start", "thread/resume", "turn/start"}] == [
        "thread/start", "thread/start", "turn/start", "thread/resume",
    ]
    assert next(m for m in wire if m["method"] == "thread/resume")["params"]["threadId"] == "codex-thread-1"


@pytest.mark.parametrize("history", [False, True])
def test_saved_ref_never_replaced_or_searched_in_a_different_home(tmp_path, history):
    bound = replace(_bound(tmp_path), session_ref="previous")
    home = tmp_path / "agent"
    foreign = tmp_path / "other"
    client = CodexAppServerClient(bound, session_ref="previous", recorded_codex_versions=recorded_codex_versions, **_gateway(home, bound, "resume-miss"))
    other = CodexAppServerClient(bound, session_ref="previous", recorded_codex_versions=recorded_codex_versions, **_gateway(foreign, bound, "complete"))
    root = Path(client._spawn_environment()["CODEX_HOME"])
    other_root = Path(other._spawn_environment()["CODEX_HOME"])
    assert root.is_relative_to(home) and other_root.is_relative_to(foreign)
    transcript = (root if history else other_root) / "sessions/rollout-previous.jsonl"
    transcript.parent.mkdir(exist_ok=True)
    transcript.write_text("retained")

    async def attempt():
        with pytest.raises(CodexAgentHomeError, match="resume target.*not found"):
            async with client:
                pytest.fail("missing resume was accepted")

    asyncio.run(attempt())
    assert client.session_ref == "previous"
    methods = [m["method"] for m in read_log(home / "wire.jsonl")]
    assert methods[-2:] == ["thread/resume", "thread/loaded/list"]
    assert "thread/start" not in methods
    assert transcript.read_text() == "retained"
    assert not (foreign / "wire.jsonl").exists()


def test_lost_first_turn_response_still_pins_the_thread(tmp_path, monkeypatch):
    bound = _bound(tmp_path)
    launch = _gateway(tmp_path / "agent", bound, "complete")
    first = CodexAppServerClient(bound, recorded_codex_versions=recorded_codex_versions, **launch)

    async def lose_response(method, params, **kwargs):
        assert method == "turn/start"
        assert first._session.thread_id == params["threadId"] == "codex-thread-1"
        raise ConnectionError("response lost")

    async def drive():
        async with first:
            assert first._session.thread_id is None
            monkeypatch.setattr(first, "request", lose_response)
            with pytest.raises(ConnectionError, match="response lost"):
                await first.query("work")
        async with CodexAppServerClient(bound, session=first._session, recorded_codex_versions=recorded_codex_versions, **launch) as resumed:
            assert resumed.session_ref == "codex-thread-1"

    asyncio.run(drive())
    assert read_log(tmp_path / "agent/wire.jsonl")[-1]["method"] == "thread/resume"
