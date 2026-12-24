"""The conversation a move would lose: a binding's newest one is not the recorded one."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mobe.core.engine.teleport.source import SourceRefusal
from mobe.core.engine.teleport.stream.sessions import newer_transcript
from mobe.core.engine.teleport.wiring.source_ops import refuse_newer_conversation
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


def _write(home: Path, spec: HarnessLaunchSpec, name: str, when: int, body=b"{}\n") -> Path:
    path = binding_directory(spec, home) / name
    write_private_file_atomic(path, body)
    os.utime(path, (when, when))
    return path


@pytest.mark.parametrize("harness", sorted(PATHS))
def test_newer_conversation_is_found_and_refused(home: Path, harness: str) -> None:
    spec = _spec(harness)
    _write(home, spec, PATHS[harness].format(RECORDED), 2_000)
    other = _write(home, spec, PATHS[harness].format(OTHER), 1_000)
    assert newer_transcript(spec, home) is None
    refuse_newer_conversation(spec, home)
    os.utime(other, (3_000, 3_000))
    assert newer_transcript(spec, home) == other
    with pytest.raises(SourceRefusal) as caught:
        refuse_newer_conversation(spec, home)
    assert other.name in caught.value.message and RECORDED in caught.value.message
    assert "open the recorded conversation again" in caught.value.message


@pytest.mark.parametrize("harness", sorted(PATHS))
def test_any_conversation_counts_when_none_is_recorded(home: Path, harness: str) -> None:
    other = _write(home, _spec(harness), PATHS[harness].format(OTHER), 1_000)
    assert newer_transcript(_spec(harness, session_ref=None), home) == other
    assert newer_transcript(_spec(harness), home) == other


def test_subagent_transcripts_are_not_conversations(home: Path) -> None:
    claude, codex = _spec("claude"), _spec("codex")
    _write(home, claude, PATHS["claude"].format(RECORDED), 1_000)
    _write(home, claude, "claude/projects/-w/agent-1a2b.jsonl", 2_000)
    assert newer_transcript(claude, home) is None
    _write(home, codex, PATHS["codex"].format(RECORDED), 1_000)
    child = {"type": "session_meta", "payload": {"source": {"subagent": "review"}}}
    path = _write(
        home, codex, PATHS["codex"].format(OTHER), 2_000, json.dumps(child).encode() + b"\n"
    )
    assert newer_transcript(codex, home) is None
    path.write_bytes(b"not json\n")
    assert newer_transcript(codex, home) == path


def test_only_a_terminal_agent_with_a_binding_is_checked(home: Path) -> None:
    spec = _spec("claude")
    _write(home, spec, PATHS["claude"].format(OTHER), 1_000)
    headless = HarnessLaunchSpec(
        "claude",
        "w1",
        True,
        model=spec.model,
        session_ref=RECORDED,
        model_binding=spec.model_binding,
    )
    refuse_newer_conversation(headless, home)
    refuse_newer_conversation(HarnessLaunchSpec("claude", "w1", False), home)
