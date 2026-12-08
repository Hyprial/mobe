import json
from dataclasses import replace

import pytest

from mobe.core.engine.teleport.stream.sessions import (
    TRANSCRIPT,
    export_transcript,
    install_transcript,
)
from mobe.core.engine.transfer.archive.session_files import (
    claude_session_target_in_session_root,
)
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import HarnessLaunchSpec, write_private_file_atomic


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_selected_transcript_moves_to_new_binding(tmp_path, harness):
    source, target = tmp_path / "source", tmp_path / "target"
    for home in (source, target):
        home.mkdir(mode=0o700)
    session = "test/ref" if harness == "pi" else "selected"
    spec = HarnessLaunchSpec(
        harness,
        "worker",
        True,
        model="group/work",
        session_ref=session,
        cwd=str(source / "workspace"),
        model_binding={"bindingRef": "source", "bindingRevision": 2},
    )
    landed = replace(
        spec,
        cwd=str(target / "workspace"),
        model_binding={"bindingRef": "target", "bindingRevision": 1},
    )
    roots = [binding_directory(s, h) for s, h in ((spec, source), (landed, target))]
    if harness == "claude":
        paths = [
            claude_session_target_in_session_root(
                root / "claude/projects", s.cwd, session
            )
            for root, s in zip(roots, (spec, landed), strict=True)
        ]
    else:
        relative = (
            "sessions/2026/12/06/rollout-2026-12-06-selected.jsonl"
            if harness == "codex"
            else "sessions/2026-12-06_test.ref.jsonl"
        )
        paths = [root / relative for root in roots]
    body = b'{"turn":"selected"}\n'
    header = {"type": "session", "cwd": spec.cwd, "id": "test.ref"}
    content = json.dumps(header).encode() + b"\n" + body if harness == "pi" else body
    write_private_file_atomic(paths[0], content)
    write_private_file_atomic(paths[0].with_name("other.jsonl"), b"other transcript")
    location, extras = export_transcript(spec, source)
    assert extras == {TRANSCRIPT: (content, 0o600)}
    write_private_file_atomic(target / TRANSCRIPT, content)
    install_transcript(landed, target, location)
    assert paths[0].read_bytes() == content
    restored = paths[1].read_bytes()
    if harness == "pi":
        first, remaining = restored.split(b"\n", 1)
        assert json.loads(first) == header | {"cwd": landed.cwd}
        assert remaining == body
    else:
        assert restored == content
    assert not (target / TRANSCRIPT).exists()
    assert list(roots[1].rglob("*.jsonl")) == [paths[1]]
