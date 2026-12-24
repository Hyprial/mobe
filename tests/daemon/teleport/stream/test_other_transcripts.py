"""The conversations a move would delete with the source home without carrying them."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.engine.teleport.source import SourceRefusal
from mobe.core.engine.teleport.stream.sessions import other_transcripts
from mobe.core.engine.teleport.wiring.source_ops import refuse_other_conversations
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import HarnessLaunchSpec, write_private_file_atomic

RECORDED = "550e8400-e29b-41d4-a716-446655440000"
OTHER = "6f1c9b3e-52a4-4d0e-9d5c-0b7f6d2a8e11"
DAY = "sessions/2026/12/24/rollout-2026-12-24T10-00-00-"
PATHS = {
    "claude": "claude/projects/-w/{}.jsonl",
    "codex": DAY + "{}.jsonl",
    "pi": "sessions/2026-12-24_{}.jsonl",
}


def _spec(harness: str, **overrides) -> HarnessLaunchSpec:
    values = {
        "model": "group/work",
        "session_ref": RECORDED,
        "model_binding": {"bindingRef": "source", "bindingRevision": 2},
    }
    values.update(overrides)
    return HarnessLaunchSpec(harness, "w1", False, **values)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir(mode=0o700)
    return path


def _write(home: Path, spec: HarnessLaunchSpec, name: str, body=b"{}\n") -> Path:
    path = binding_directory(spec, home) / name
    write_private_file_atomic(path, body)
    return path


def _assert_refused(spec: HarnessLaunchSpec, home: Path, *others: Path) -> None:
    assert other_transcripts(spec, home) == sorted(others)
    with pytest.raises(SourceRefusal, match="Copy these files elsewhere first") as caught:
        refuse_other_conversations(spec, home)
    assert all(str(path) in caught.value.message for path in others)


@pytest.mark.parametrize("age", [-1_000, 1_000])
@pytest.mark.parametrize("harness", sorted(PATHS))
def test_another_conversation_in_the_same_directory_is_refused_at_any_age(
    home: Path, harness: str, age: int
) -> None:
    spec = _spec(harness)
    recorded = _write(home, spec, PATHS[harness].format(RECORDED))
    assert other_transcripts(spec, home) == []
    refuse_other_conversations(spec, home)
    other = _write(home, spec, PATHS[harness].format(OTHER))
    os.utime(recorded, (5_000, 5_000))
    os.utime(other, (5_000 + age, 5_000 + age))
    _assert_refused(spec, home, other)


@pytest.mark.parametrize("ref", [OTHER, RECORDED])
@pytest.mark.parametrize("harness", sorted(PATHS))
def test_a_conversation_in_a_sibling_directory_is_refused(
    home: Path, harness: str, ref: str
) -> None:
    spec = _spec("claude")
    _write(home, spec, PATHS["claude"].format(RECORDED))
    earlier = _spec(harness, model="group/earlier")
    _assert_refused(spec, home, _write(home, earlier, PATHS[harness].format(ref)))


@pytest.mark.parametrize("harness", sorted(PATHS))
def test_a_launch_without_a_binding_is_refused_for_bound_conversations(
    home: Path, harness: str
) -> None:
    unbound = HarnessLaunchSpec(harness, "w1", False, session_ref=RECORDED)
    refuse_other_conversations(unbound, home)
    bound = _write(home, _spec(harness), PATHS[harness].format(RECORDED))
    _assert_refused(unbound, home, bound)


@pytest.mark.parametrize("harness", sorted(PATHS))
def test_any_conversation_counts_when_none_is_recorded(home: Path, harness: str) -> None:
    other = _write(home, _spec(harness), PATHS[harness].format(OTHER))
    _assert_refused(_spec(harness, session_ref=None), home, other)
    _assert_refused(_spec(harness), home, other)


def test_an_archived_codex_conversation_counts(home: Path) -> None:
    spec = _spec("codex")
    name = f"archived_sessions/rollout-2026-12-24T10-00-00-{OTHER}.jsonl"
    _assert_refused(spec, home, _write(home, spec, name))


def test_subagent_transcripts_are_not_conversations(home: Path) -> None:
    claude, codex = _spec("claude"), _spec("codex")
    _write(home, claude, "claude/projects/-w/agent-1a2b.jsonl")
    child = {"type": "session_meta", "payload": {"source": {"subagent": "review"}}}
    path = _write(
        home, codex, PATHS["codex"].format(OTHER), json.dumps(child).encode() + b"\n"
    )
    assert other_transcripts(claude, home) == other_transcripts(codex, home) == []
    path.write_bytes(b"not json\n")
    assert other_transcripts(codex, home) == [path]


def test_a_headless_agent_is_not_checked(home: Path) -> None:
    spec = _spec("claude")
    _write(home, spec, PATHS["claude"].format(OTHER))
    refuse_other_conversations(replace(spec, headless=True), home)
