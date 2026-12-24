"""The harness folder of a bound member, and the single move from the folder an older version used (#2673).

``old_folder`` repeats the older version's digest on purpose: an existing agent
is found only while that formula stays exactly the same.
"""

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.runtime.ports import ModelExecution
from mobe.core.runtime.ports.interface import adopted_directory, binding_directory, execution_directory
from mobe.kernel import HarnessLaunchSpec

SPEC = HarnessLaunchSpec(
    "codex", "worker", True, model="group/work", session_ref="talk",
    model_binding={"bindingRef": "first", "bindingRevision": 1},
)


def old_folder(spec, home):
    identity = [spec.member or spec.name, spec.harness, spec.model, spec.model_binding["bindingRef"]]
    return home / "model-launch" / hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def keep(folder, text="talk"):
    folder.mkdir(mode=0o700, parents=True)
    folder.parent.chmod(0o700)
    (folder / "talk.jsonl").write_text(text)
    return folder


def launching(spec, home, **options):
    return SimpleNamespace(
        model_execution=ModelExecution(spec.model, "http://127.0.0.1:9876", **options),
        environment=SimpleNamespace(for_exec=lambda: {"MOBE_AGENT_DIR": str(home)}),
    )


def start(spec, home, **options):
    return execution_directory(spec, launching(spec, home, **options))


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "agent"
    path.mkdir(mode=0o700)
    return path


def test_the_folder_does_not_change_with_model_or_binding(home):
    first = start(SPEC, home)
    other = replace(SPEC, model="group/other", model_binding={"bindingRef": "second", "bindingRevision": 7})
    assert start(other, home) == first
    assert first.parent.parent == home / "harness" and first.name == "codex"
    assert start(replace(SPEC, harness="pi"), home) == first.with_name("pi")


def test_members_of_one_agent_stay_apart(home):
    specs = [SPEC, *(replace(SPEC, member=name) for name in ("reviewer", "own", "editor"))]
    assert len({start(spec, home) for spec in specs}) == len(specs)


def test_the_folder_does_not_depend_on_the_agent_name_and_no_two_addresses_share_one(home):
    assert binding_directory(SPEC, home) == binding_directory(replace(SPEC, name="moved", member="moved"), home)
    members = ("agent:owner:here:worker", "agent:owner:there:worker", "agent:other:here:worker", "worker", "a.two")
    assert len({binding_directory(replace(SPEC, member=member), home) for member in members}) == len(members)


def test_an_empty_new_folder_does_not_hide_the_old_conversation(home):
    current = start(SPEC, home)
    old = keep(old_folder(SPEC, home))
    assert binding_directory(SPEC, home) == old
    assert start(SPEC, home) == current
    assert (current / "talk.jsonl").read_text() == "talk" and not old.exists()


def test_a_start_that_must_not_move_the_folder_uses_the_old_one(home):
    old = keep(old_folder(SPEC, home))
    assert start(SPEC, home, keep_folder=True) == old == binding_directory(SPEC, home)
    assert (old / "talk.jsonl").read_text() == "talk" and not (home / "harness").exists()


def test_a_running_program_is_adopted_in_the_folder_it_started_in(home):
    old, launch = keep(old_folder(SPEC, home)), launching(SPEC, home)
    current = start(SPEC, home)
    keep(old, "written by an older version")
    assert adopted_directory(SPEC, launch, None) == old
    assert adopted_directory(SPEC, launch, str(old)) == old
    assert adopted_directory(SPEC, launch, str(current)) == current
    with pytest.raises(RuntimeError, match="another harness folder"):
        adopted_directory(SPEC, launch, str(home))


def test_a_start_moves_the_folder_of_the_saved_launch_once_and_no_other(home):
    old = keep(old_folder(SPEC, home))
    others = [
        keep(old_folder(spec, home), text)
        for text, spec in (
            ("other model", replace(SPEC, model="group/other")),
            ("other binding", replace(SPEC, model_binding={"bindingRef": "gone", "bindingRevision": 1})),
            ("other member", replace(SPEC, member="reviewer")),
        )
    ]
    root = start(SPEC, home)
    assert root.is_relative_to(home / "harness")
    assert (root / "talk.jsonl").read_text() == "talk"
    assert not old.exists()
    assert [(path / "talk.jsonl").read_text() for path in others] == ["other model", "other binding", "other member"]
    keep(old, "written by an older version")
    assert start(SPEC, home) == root
    assert (root / "talk.jsonl").read_text() == "talk"
    assert (old / "talk.jsonl").read_text() == "written by an older version"


def test_another_model_never_picks_up_an_old_folder(home):
    old = keep(old_folder(SPEC, home))
    root = start(replace(SPEC, model="group/other", session_ref=None), home)
    assert root.is_relative_to(home / "harness") and not list(root.iterdir())
    assert (old / "talk.jsonl").read_text() == "talk"


def test_looking_up_the_folder_moves_and_creates_nothing(home):
    assert binding_directory(SPEC, home).is_relative_to(home / "harness")
    assert not list(home.iterdir())
    old = keep(old_folder(SPEC, home))
    assert binding_directory(SPEC, home) == old
    assert list(home.iterdir()) == [home / "model-launch"]


def test_a_failed_move_keeps_the_old_folder_usable_and_can_be_repeated(home, monkeypatch):
    old = keep(old_folder(SPEC, home))

    def refuse(*_):
        raise OSError("disk error")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", refuse)
        with pytest.raises(RuntimeError, match="disk error") as failed:
            start(SPEC, home)
    assert str(old) in str(failed.value)
    assert (old / "talk.jsonl").read_text() == "talk"
    assert binding_directory(SPEC, home) == old
    assert (start(SPEC, home) / "talk.jsonl").read_text() == "talk"
