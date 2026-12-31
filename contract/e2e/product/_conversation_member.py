"""Use the installed Pi worker, private hc and the team scenario's isolated scripted provider."""

from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _daemon_runner import IsolatedDaemon, teardown_guard
from _group_conversation.cli import run_cli
from _local_members import Unavailable
from _model_gateway_fixture import ModelPrerequisite
from _service_grant_scenario import wait
from _terminal_agents import ScriptedModel, end_private_hc
from _workflow_agents import WorkingModel, create_worker, start_worker
from team import (
    _controlled_toolchain_path,
    _prepare_toolchain_bin,
    _resolve_isolated_hc,
    _resolve_isolated_magpie,
    _resolve_node_runtime,
    _resolve_staged_pi,
    _scoped_env_var,
    _stage_pinned_isolated_hc,
)


def worker_daemon(root: Path) -> IsolatedDaemon:
    if os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        raise ValueError("requires an isolated daemon")
    for key, suffix in (("MOBE_HOME", "home"), ("HOME", "user"), ("HARNESS_STATE_DIR", "state")):
        location = root / suffix
        if location.is_symlink() or Path(os.environ.get(key, "")).resolve() != location:
            raise ValueError("unexpected worker home")
    executable = Path(sys.executable).with_name("mobe")
    daemon = IsolatedDaemon(executable, root, "conversation-member", committed_test_identity=True)
    daemon.env.update(MOBE_DAEMON_AUTOSTART="0")
    return daemon


@contextmanager
def model_tools(daemon):
    pi = _resolve_staged_pi(os.environ)
    node = _resolve_node_runtime(os.environ, pi)
    magpie = _resolve_isolated_magpie(os.environ)
    hc = _resolve_isolated_hc(os.environ)
    tools = _prepare_toolchain_bin(daemon.root, pi, node)
    daemon.env["PATH"] = _controlled_toolchain_path(daemon.executable.parent, tools)
    _stage_pinned_isolated_hc(daemon.root, daemon.env, hc)

    def release_hc():
        daemon.wait_stopped(timeout=20)
        end_private_hc(daemon)

    with WorkingModel() as model:
        with _scoped_env_var("MOBE_E2E_MAGPIE", str(magpie)):
            gateway = ScriptedModel(daemon, model)
        with gateway, teardown_guard(release_hc):
            yield model


def reply(daemon, model, actor, session, task):
    mid = task["mid"]
    delivered = wait(
        "reading the original question",
        lambda: [row for row in model.received(actor) if row.get("messageId") == mid],
        bool,
        timeout=60,
    )
    assert len(delivered) == 1
    row = delivered[0]
    assert row.get("to") == actor and row.get("from") == task["inbox"]
    worker = SimpleNamespace(
        executable=daemon.executable,
        env={**daemon.env, "MOBE_WORKER_ACTOR": actor, "MOBE_WORKER_SESSION_REF": session},
    )
    if row.get("body") is None:
        code, _, _, body = run_cli(worker, "message", "read", mid, "--from", actor, "--json", timeout=20)
        assert code == 0 and body and body.get("ok") is True
        assert body.get("messageId") == mid and body.get("from") == task["inbox"] and body.get("to") == actor
        assert row.get("conversationId") and body.get("conversationId") == row["conversationId"]
        assert body.get("fetched") is True and body.get("pending") is True
        assert body.get("message") == task["question"]
        assert body.get("bodyBytes") == row.get("bodyBytes") == len(task["question"].encode())
    else:
        assert row["body"] == task["question"]
    answer = task["answer"]
    code, _, _, result = run_cli(
        worker, "message", "reply", mid, "--from", actor, "--summary", answer, answer, "--json", timeout=40
    )
    assert code == 0 and result and result.get("ok") is True
    assert result.get("acknowledged") is True and result.get("replied") is True
    assert result.get("messageId") == mid
    response = result.get("replyMessageId")
    assert isinstance(response, str) and response.strip() and response != mid
    return {"id": response, "original": mid, "ack": True}


def usage(model):
    return {"model": ScriptedModel.name, "requests": len(model.requests)}


def emit(**fields):
    print(json.dumps(fields), flush=True)


def serve(daemon, name, model):
    keys = (
        "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
        "MAGPIE_ADDR", "MAGPIE_NO_HANDOVER", "MAGPIE_NO_STATS", "MAGPIE_NO_ACCOUNTS",
    )
    emit(ready=True, env={key: daemon.env[key] for key in keys})
    actor = session = None
    for line in sys.stdin:
        task = json.loads(line)
        action = task["action"]
        try:
            if action == "start" and actor is None:
                actor = create_worker(daemon, name)
                model.left_alone.add(actor)
                started = start_worker(daemon, name, daemon.root / "workspace")
                binding = daemon.request("agent.model.status", {"name": name})["binding"]["configuration"]
                assert binding["harness"] == "pi" and binding["model"] == ScriptedModel.name
                session = started
                emit(actor=actor)
            elif action == "stop":
                if actor is not None:
                    daemon.command("agent", "stop", name, "--json")
                actor = session = None
                emit(stopped=True)
            elif action == "reply" and session:
                emit(reply=reply(daemon, model, actor, session, task), usage=usage(model))
            else:
                raise ValueError("unexpected worker request")
        except Exception as exc:
            print("conversation worker", action, type(exc).__name__, file=sys.stderr)
            emit(failed=True, action=action)


def main():
    phase = "prepare"
    try:
        daemon = worker_daemon(Path(sys.argv[1]).resolve())
        with model_tools(daemon) as model:
            phase = "session"
            serve(daemon, sys.argv[2], model)
    except (Unavailable, ModelPrerequisite):
        emit(unavailable=True)
    except Exception as exc:
        print("conversation fixture", phase, type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
