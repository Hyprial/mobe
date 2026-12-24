"""A member nobody has talked to can be moved, and a conversation that is only not found cannot (#2719)."""

import json
import os
import re
from dataclasses import replace

import pytest

from mobe.core.runtime.ports.interface import MoveError, claude_project_dir_name, entries, member_folder_name
from mobe.kernel import HarnessLaunchSpec

from .support import NEW_ADDRESS, OLD_ADDRESS, TALKS_FILE, WAITING, WAITING_FOLDER, cell, part, pi_talk, told, write

NONE = "has no saved conversation and starts a new one after the move"
PLACES = {"claude": "state/sessions/claude/-old/{}.jsonl", "codex": "state/sessions/codex/2026/12/24/rollout-{}.jsonl",
          "pi": "state/pi/1_{}.jsonl"}
unreadable = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder the user cannot read")


@pytest.fixture
def home(tmp_path):
    place = tmp_path.resolve() / "worker"
    place.mkdir(mode=0o700)
    return place


@pytest.fixture
def target(tmp_path):
    place = tmp_path.resolve() / "arrived"
    place.mkdir(mode=0o700)
    return cell(place, arriving=True)


def member(harness, **changes):
    return HarnessLaunchSpec(harness, "worker", True, **{"session_ref": "talk", "cwd": "/work/app", **changes})


def refused(moving, *words, **given):
    problem, = [item for item in part(**given).check(moving) if item.blocks]
    assert all(word in problem.message for word in ("worker", *words)), problem.message
    with pytest.raises(MoveError):
        list(part(**given).export(moving))


def named(home):
    return json.loads((home / TALKS_FILE).read_bytes())


@pytest.mark.parametrize("harness", sorted(PLACES))
@pytest.mark.parametrize("ref", ["talk", None])
def test_a_member_nobody_has_talked_to_moves(home, target, harness, ref):
    write(home, PLACES[harness].format("other"), pi_talk(name="other"))
    moving = cell(home, member(harness, session_ref=ref))
    assert [(item.message, item.blocks) for item in part().check(moving) if "worker" in item.message] == [
        (f"Member worker ({harness}): {NONE}", False)]
    here = replace(target, members=moving.members)
    part().land(here, part().export(moving))
    assert named(here.home) == {"worker": False}
    part().undo(here)
    assert not list(entries(here.home))


def test_a_member_with_a_bound_model_nobody_has_talked_to_moves(home, target):
    write(home, f"{WAITING_FOLDER}/agent/models.json")
    moving = cell(home, replace(WAITING, session_ref="talk"))
    problems = part().check(moving)
    assert not [item for item in problems if item.blocks] and [item for item in problems if NONE in item.message]
    part().land(replace(target, members=moving.members), part().export(moving))


def test_the_landed_file_names_the_members_as_they_are_here(home, target):
    write(home, PLACES["claude"].format("talk"))
    talked = member("claude", member=OLD_ADDRESS)
    waiting = member("pi", member="helper", session_ref="none")
    here = replace(target, members=(replace(talked, member=NEW_ADDRESS), waiting), addresses=((OLD_ADDRESS, NEW_ADDRESS),))
    part().land(here, part().export(cell(home, talked, waiting)))
    assert named(here.home) == {NEW_ADDRESS: True, "helper": False}


@pytest.mark.parametrize("sent", [(), (told(),), (told(other=False),)])
def test_a_member_the_old_device_said_nothing_about_fails_the_landing(target, sent):
    here = replace(target, members=(member("claude"),))
    with pytest.raises(MoveError, match="conversations.json"):
        part().land(here, sent)
    part().undo(here)
    assert not list(entries(here.home))


def test_a_name_that_is_no_member_fails_the_landing(target):
    here = replace(target, members=(member("claude"),))
    with pytest.raises(MoveError, match="conversations.json.*stranger"):
        part().land(here, [told(worker=False, stranger=False)])
    part().undo(here)
    assert not list(entries(here.home))


@unreadable
@pytest.mark.parametrize("harness", sorted(PLACES))
def test_a_folder_that_cannot_be_read_is_not_an_empty_one(home, target, harness):
    for place in (home, target.home):
        folder = place / PLACES[harness].split("/{}")[0].rsplit("/", 1)[0]
        folder.mkdir(parents=True)
        folder.chmod(0)
    try:
        problems = [item.message for item in part().check(cell(home, member(harness))) if item.blocks]
        assert any(message.startswith("Member worker") for message in problems)
        with pytest.raises((MoveError, OSError)):
            part().land(replace(target, members=(member(harness),)), [told(worker=False)])
    finally:
        for place in (home, target.home):
            (place / PLACES[harness].split("/{}")[0].rsplit("/", 1)[0]).chmod(0o700)


@pytest.mark.parametrize("harness", sorted(PLACES))
def test_a_conversation_in_the_folders_of_the_user_refuses_the_move(home, tmp_path, harness):
    user, work = tmp_path / "user", tmp_path.resolve() / "work"
    work.mkdir()
    write(user, {
        "claude": f".claude/projects/{claude_project_dir_name(str(work))}/talk.jsonl",
        "codex": ".codex/sessions/2026/12/24/rollout-talk.jsonl",
        "pi": f".pi/agent/sessions/--{re.sub('[/]', '-', str(work)[1:])}--/1_talk.jsonl",
    }[harness], pi_talk(work, "talk"))
    refused(cell(home, member(harness, cwd=str(work))), str(user), user_home=user)
    write(home, PLACES[harness].format("talk"), pi_talk(home, "talk"))
    assert not [item for item in part(user_home=user).check(cell(home, member(harness, cwd=str(work)))) if item.blocks]


def test_the_folders_of_the_user_say_nothing_about_a_bound_member(home, tmp_path):
    write(tmp_path / "user", ".claude/projects/-work-app/talk.jsonl")
    bound = replace(WAITING, harness="claude", session_ref="talk")
    assert not [item for item in part(user_home=tmp_path / "user").check(cell(home, bound)) if item.blocks]


def replaced(home, *pairs):
    rows = [{"missingSessionId": old, "sessionId": new, "cwd": "/work", "replacedAt": "now"} for old, new in pairs]
    write(home, "state/replaced-claude-sessions.jsonl", "".join(json.dumps(row) + "\n" for row in rows))


def test_a_conversation_that_replaced_the_saved_one_refuses_the_move(home):
    replaced(home, ("talk", "second"), ("second", "third"), ("unrelated", "fourth"))
    write(home, PLACES["claude"].format("fourth"))
    moving = cell(home, member("claude"))
    assert not [item for item in part().check(moving) if item.blocks]
    write(home, PLACES["claude"].format("third"))
    refused(moving, "third", "start")


def test_a_damaged_list_of_replaced_conversations_refuses_the_move(home):
    write(home, "state/replaced-claude-sessions.jsonl", "damaged\n")
    refused(cell(home, member("claude")), "replaced-claude-sessions.jsonl")


@pytest.mark.parametrize("spec", [*(member(name) for name in sorted(PLACES)), replace(WAITING, member="worker", session_ref="talk")])
def test_a_member_that_has_talked_but_has_no_conversation_refuses_the_move(home, spec):
    asked = []
    refused(cell(home, spec), "talked", talked=lambda member: asked.append(member) or True)
    assert asked and all(item == spec for item in asked)


def test_the_records_are_not_asked_about_a_conversation_that_is_there(home):
    write(home, PLACES["claude"].format("talk"))
    asked = []
    moving, records = cell(home, member("claude")), part(talked=asked.append)
    assert not [item for item in records.check(moving) if item.blocks]
    assert len(list(records.export(moving))) == 2
    assert asked == []


def test_a_member_no_record_can_tell_about_moves_and_the_notice_says_so(home):
    notice, = [item for item in part(talked=lambda spec: None).check(cell(home, member("pi"))) if "worker" in item.message]
    assert NONE in notice.message and "no record" in notice.message and not notice.blocks


def test_a_conversation_only_an_older_folder_holds_is_not_none(home):
    write(home, f"{WAITING_FOLDER}/sessions/1_talk.jsonl", pi_talk(name="talk"))
    (home / "harness" / member_folder_name("helper") / "pi").mkdir(parents=True)
    with pytest.raises(MoveError, match="older version"):
        list(part().export(cell(home, replace(WAITING, session_ref="talk"))))
