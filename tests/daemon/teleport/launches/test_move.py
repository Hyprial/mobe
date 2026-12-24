"""Every conversation and setting of ``model-launch`` arrives; logins do not (#2673)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness.claude.interface import gateway_environment
from mobe.core.edge.adapters.harness.codex.launch.gateway import gateway_home
from mobe.core.edge.adapters.harness.pi.interface.gateway import gateway_roots
from mobe.core.engine.transfer.archive import session_files
from mobe.core.runtime.ports.interface import claude_project_dir_name

from .support import CURRENT, HARNESSES, OLD_ADDRESS, OTHER, tree, write

LOGINS = (
    "auth.json", ".credentials.json", "antigravity-oauth-token", "models-store.json",
    "auth.json.1", ".auth.json.0f.tmp", ".credentials.json.bak", "antigravity-oauth-token.previous",
)


def _assert_landed(move, harness, model, files):
    old, new = (claude_project_dir_name(str(home / "workspace")) for home in (move.source, move.target))
    landed = tree(move.landed_folder(harness, model))
    assert landed.keys() == {name.replace(old, new) for name in files}
    for name, data in files.items():
        actual = landed[name.replace(old, new)]
        if harness == "pi" and name.endswith((f"{CURRENT}.jsonl", f"{OTHER}.jsonl")):
            header, rest = data.split(b"\n", 1)
            assert json.loads(actual.split(b"\n", 1)[0]) == json.loads(header) | {"cwd": str(move.target / "workspace")}
            assert actual.split(b"\n", 1)[1] == rest
        else:
            assert actual == data


@pytest.mark.parametrize("harness", HARNESSES)
def test_every_folder_arrives_where_the_next_start_looks(new_move, harness):
    move = new_move(harness)
    earlier = HARNESSES[(HARNESSES.index(harness) + 1) % 3]
    files = {(harness, "group/work"): move.fill(harness, "group/work"),
             (earlier, "group/earlier"): move.fill(earlier, "group/earlier")}
    unknown = move.source / "model-launch" / ("f" * 64)
    write(unknown / "sessions/kept.jsonl", b"kept\n")
    write(unknown / "claude/projects/empty.txt", b"")

    result = move.run()

    assert result["ok"] is True and result["commit"]["ok"] is True
    for (name, model), carried in files.items():
        _assert_landed(move, name, model, carried)
    assert tree(move.target / "model-launch" / unknown.name) == {
        "sessions/kept.jsonl": b"kept\n", "claude/projects/empty.txt": b"",
    }
    assert len(list((move.target / "model-launch").iterdir())) == 3
    root = move.landed_folder(harness, "group/work")
    found = {
        "claude": lambda: session_files.claude_session_file_in_session_root(
            root / "claude/projects", str(move.target / "workspace"), CURRENT),
        "codex": lambda: session_files.codex_rollout_file_in_session_root(root / "sessions", CURRENT),
        "pi": lambda: session_files.pi_session_file_in_dir(root / "sessions", CURRENT),
    }[harness]()
    assert b"current" in found.read_bytes() or harness == "pi"
    assert [spec.session_ref for spec in move.landing.persisted] == [CURRENT]
    assert not move.source.exists()


def test_no_login_file_is_in_the_stream(new_move):
    move = new_move()
    move.fill("claude", "group/work")
    folder = move.folder("claude", "group/work")
    planted = []
    for place in ("", "claude", "agent/deep/er"):
        for name in LOGINS:
            planted.append(write(folder / place / name, f"login-{len(planted)}-marker".encode()))
    write(folder / "claude/ordinary.json", b"ordinary-marker")
    move.run()
    (stream,) = move.link.streams
    assert b"ordinary-marker" in stream
    assert OLD_ADDRESS.encode() in stream
    assert b"-marker" not in stream.replace(b"ordinary-marker", b"")
    landed = tree(move.target)
    assert not [name for name in landed if name.rsplit("/", 1)[-1] in LOGINS]


def test_files_that_only_look_like_logins_travel(new_move):
    move = new_move()
    files = move.fill("claude", "group/work")
    folder = move.folder("claude", "group/work")
    results = f"claude/projects/-elsewhere/{CURRENT}/tool-results"
    kept = {f"{results}/{name}": f"result {name}".encode() for name in (*LOGINS, "auth.json.txt")}
    kept |= {f"claude/skills/s/{name}": b"user file" for name in ("oauth.json", "my-auth.json")}
    for name, data in kept.items():
        write(folder / name, data)
    move.run()
    _assert_landed(move, "claude", "group/work", files | kept)


@pytest.mark.parametrize("harness", HARNESSES)
def test_first_start_after_the_move_uses_the_new_address(new_move, harness):
    move = new_move(harness)
    move.fill(harness, "group/work")
    move.run()
    (spec,) = move.landing.persisted
    folder = move.landed_folder(harness, "group/work")
    assert any(OLD_ADDRESS.encode() in data for data in tree(folder).values())
    launch = SimpleNamespace(
        model_execution=SimpleNamespace(gateway_url="http://127.0.0.1:2222", model_id="group/work"),
        environment=SimpleNamespace(for_exec=lambda: {"MOBE_AGENT_DIR": str(move.target)}),
        runtime_context=None,
    )
    if harness == "claude":
        gateway_environment(spec, launch, {})
    else:
        {"codex": gateway_home, "pi": gateway_roots}[harness](spec, launch)
    after = tree(folder).values()
    assert any(b"http://127.0.0.1:2222" in data for data in after)
    assert not any(OLD_ADDRESS.encode() in data for data in after)


def test_agent_without_a_model_binding_moves_as_before(new_move):
    move = new_move(model=None)
    write(move.source / "state/sessions/claude/p/s.jsonl", b"native\n")
    assert move.run()["ok"] is True
    assert (move.target / "state/sessions/claude/p/s.jsonl").read_bytes() == b"native\n"
    assert not (move.target / "model-launch").exists()
    assert b"model-launch" not in move.link.streams[0]
    assert not move.source.exists()
