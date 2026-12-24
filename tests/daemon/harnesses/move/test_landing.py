"""Harness data arrives complete, with its own paths corrected, or the landing fails (#2719)."""

import json
import re
import sqlite3
import stat
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app.composition.harness_conversations import conversation_locators
from mobe.core.runtime.ports.interface import (
    ConversationPlaces, FileKind, MoveError, MoveFile, binding_directory, claude_project_dir_name, entries, made_entry,
    member_folder_name,
)
from mobe.kernel import HarnessLaunchSpec, link_directory

from .support import (
    EMPTIED, FILES, NEW_ADDRESS, OLD_ADDRESS, OTHER, OWN, TALKS_FILE, WAITING, WAITING_FOLDER,
    cell, database, full_home, part, pi_talk, told, write,
)

NATIVE = "secrets/native/codex"
ROLLOUT = "state/sessions/codex/2026/12/24/rollout-u.jsonl"


@pytest.fixture
def places(tmp_path):
    old = full_home(tmp_path)
    new = tmp_path.resolve() / "new" / "agents" / "worker"
    new.mkdir(parents=True, mode=0o700)
    moved = ((str(old), str(new)), (str(old / "workspace"), str(new / "workspace")), ("/work/app", "/moved/app"))
    return cell(old, WAITING), cell(new, WAITING, moved=moved, addresses=((OLD_ADDRESS, NEW_ADDRESS),), arriving=True)


def arrived(name):
    return name.replace(WAITING_FOLDER, f"harness/{member_folder_name('helper')}/pi").replace(
        OTHER, f"harness/{member_folder_name(NEW_ADDRESS)}")


def contents(home):
    return {name: (home / name).read_bytes() for name in FILES}


def fails(source, target, *words):
    before = contents(source.home)
    with pytest.raises(MoveError) as refused:
        part().land(target, part().export(source))
    assert all(word in str(refused.value) for word in words), refused.value
    assert contents(source.home) == before
    part().undo(target)
    assert not list(entries(target.home))


def test_everything_that_is_carried_arrives_and_nothing_else_does(places):
    source, target = places
    source.home.joinpath("secrets/native/pi/AGENTS.md").chmod(0o640)
    before = contents(source.home)
    part().land(target, part().export(source))
    rewritten = f"{WAITING_FOLDER}/agent/models.json"
    carried = [name for name, fate in FILES.items() if fate == "carried" and name != rewritten]
    assert {name for name, _ in entries(target.home)} == {TALKS_FILE, *(arrived(name) for name in carried)}
    for name in carried:
        assert (target.home / arrived(name)).read_bytes() == (b"" if name in EMPTIED else before[name])
    assert stat.S_IMODE((target.home / "secrets/native/pi/AGENTS.md").stat().st_mode) == 0o640
    assert contents(source.home) == before


def test_a_landed_home_can_move_on(places):
    source, target = places
    part().land(target, part().export(source))
    again = {item.path for item in part().export(cell(target.home))}
    assert again == {name for name, _ in entries(target.home)}


def test_a_member_not_started_since_the_old_version_is_found_with_its_new_binding(places):
    source, target = places
    empty = source.home / "harness" / member_folder_name("helper") / "pi"
    empty.mkdir(parents=True, mode=0o700)
    part().land(target, part().export(source))
    rebound = replace(WAITING, model_binding={"bindingRef": "second", "bindingRevision": 1})
    assert (binding_directory(rebound, target.home) / "agent/AGENTS.md").is_file()


def test_each_harness_finds_its_conversations_at_the_new_paths(places):
    source, target = places
    old, new = source.home, target.home
    locate = conversation_locators()
    for work, name in ((old / "workspace", "talk"), (old / "workspace/part", "part")):
        line = "{}\n" + json.dumps({"cwd": str(work)}) + "\n"
        write(old, f"state/sessions/claude/{claude_project_dir_name(str(work))}/{name}.jsonl", line)
        write(old, f"{OWN}/claude/claude/projects/{claude_project_dir_name(str(work))}/{name}.jsonl", line)
        write(old, f"state/home/.pi/agent/sessions/--{re.sub('[/]', '-', str(work)[1:])}--/1_{name}.jsonl", pi_talk(work, name))
    link_directory(old / "state/sessions/claude", old / "secrets/native/claude/projects")
    link_directory(old / "state/sessions/codex", old / NATIVE / "sessions")
    rest = '{"cwd": "' + str(old) + '"}\n'
    write(old, "state/pi/1_talk.jsonl", pi_talk(old / "workspace", "talk") + rest)
    database(old, ("u", str(old / ROLLOUT)), ("deleted", str(old / "state/sessions/codex/rollout-deleted.jsonl")))

    part().land(target, part().export(source))

    for work, name in ((new / "workspace", "talk"), (new / "workspace/part", "part")):
        project = f"{claude_project_dir_name(str(work))}/{name}.jsonl"
        for places_, root in (
            (ConversationPlaces(new, session_root=new / "state/sessions/claude"), new / "state/sessions/claude"),
            (ConversationPlaces(new, member_folder=new / OWN / "claude"), new / OWN / "claude/claude/projects"),
        ):
            assert locate["claude"](str(work), name, places_) == root / project
        found = locate["pi"](str(work), name, ConversationPlaces(new / "state/home"))
        assert json.loads(found.read_text())["cwd"] == str(work)
    assert (new / "secrets/native/claude/projects").resolve() == new / "state/sessions/claude"
    first, second = (new / "state/pi/1_talk.jsonl").read_text().split("\n", 1)
    assert json.loads(first)["cwd"] == str(new / "workspace") and second == rest
    with closing(sqlite3.connect(new / NATIVE / "state_5.sqlite")) as connection:
        assert dict(connection.execute("SELECT id, rollout_path FROM threads"))["u"] == str(new / ROLLOUT)


def test_a_claude_folder_is_renamed_only_if_its_transcript_names_the_moved_folder(places):
    source, target = places
    root = "state/sessions/claude"
    for name, cwd in (("-work-app", "/work/app"), ("-work-app-sub", "/work/app/sub"), ("-work-app-two", "/work/app-two"),
                      ("-work-app-three", None)):
        write(source.home, f"{root}/{name}/id{name}.jsonl", json.dumps({} if cwd is None else {"cwd": cwd}) + "\n")
    part().land(target, part().export(source))
    names = {path.name for path in (target.home / root).iterdir()}
    assert names == {"-old", "-moved-app", "-moved-app-sub", "-work-app-two", "-work-app-three"}


def test_a_locked_codex_database_fails_the_landing(places):
    source, target = places
    database(source.home, ("u", str(source.home / ROLLOUT)))
    files = list(part().export(source))
    connections = []

    def locked():
        yield from files
        connection = sqlite3.connect(target.home / NATIVE / "state_5.sqlite", isolation_level=None)
        connections.append(connection)
        connection.execute("BEGIN EXCLUSIVE")

    try:
        with pytest.raises(MoveError, match="state_5.sqlite.*locked"):
            part().land(target, locked())
    finally:
        connections[0].close()
    part().undo(target)
    assert not list(entries(target.home)) and (source.home / ROLLOUT).is_file()


def test_a_damaged_codex_database_fails_the_landing(places):
    write(places[0].home, f"{NATIVE}/state_5.sqlite", "not a database, but long enough to be read as one" * 40)
    fails(*places, "state_5.sqlite", "not a database")


def test_a_codex_row_that_misses_a_carried_conversation_fails_the_landing(places):
    source, _ = places
    link_directory(source.home / "state/sessions/codex", source.home / NATIVE / "sessions")
    database(source.home, ("u", "/gone/rollout-u.jsonl"))
    fails(*places, "state_5.sqlite", "/gone/rollout-u.jsonl")


@pytest.mark.parametrize("text", ["damaged", "", '{"type": "message"}\n', '{"type": "session", "id": "other"}\n'])
def test_a_damaged_pi_header_fails_the_landing(places, text):
    write(places[0].home, "state/pi/1_talk.jsonl", text)
    fails(*places, "state/pi")


def test_links_follow_a_renamed_folder(places):
    source, target = places
    for folder in (f"{WAITING_FOLDER}/agent/skills", f"{OTHER}/pi/agent/skills"):
        write(source.home, f"{folder}/real/SKILL.md")
        link_directory(source.home / folder / "real", source.home / folder / "absolute")
        link_directory("real", source.home / folder / "relative")
    link_directory("/outside", source.home / "secrets/native/pi/skills")
    link_directory("../../../../outside", source.home / "secrets/native/pi/prompts")
    part().land(target, part().export(source))
    for folder in (f"{WAITING_FOLDER}/agent/skills", f"{OTHER}/pi/agent/skills"):
        here = target.home / arrived(folder)
        assert (here / "absolute").readlink() == here / "real" and (here / "relative").resolve() == here / "real"
    for name in ("secrets/native/pi/skills", "secrets/native/pi/prompts"):
        assert not (target.home / name).is_symlink()
        assert [item.blocks for item in part().check(source) if item.message == f"Not carried: {name}"] == [False]


def test_a_link_that_a_renamed_folder_would_break_is_named(places):
    source, _ = places
    write(source.home, f"{WAITING_FOLDER}/agent/skills/real")
    link_directory("../../../../secrets/native/pi", source.home / WAITING_FOLDER / "agent/skills/shared")
    fails(*places, f"{WAITING_FOLDER}/agent/skills/shared")


@pytest.mark.parametrize("name", [
    "workspace/file", "secrets.sqlite", "state/config/x", "secrets/native/codex/auth.json", "harness/m/unknown/file",
    "model-launch/a/notes", "../outside", "/outside",
])
def test_a_name_that_is_not_harness_data_is_refused_before_it_is_written(places, name):
    _, target = places
    first = made_entry("state/pi/1_x.jsonl", pi_talk().encode())
    with pytest.raises(MoveError, match="Not harness data"):
        part().land(target, [first, made_entry(name, b"text")])
    assert [name for name, _ in entries(target.home)] == [first.path]
    part().undo(target)
    assert not list(target.home.iterdir())


def test_an_old_folder_without_its_mark_fails_the_landing_and_is_undone(places):
    _, target = places
    with pytest.raises(MoveError, match="Not harness data"):
        part().land(target, [made_entry("model-launch/a/sessions/1_x.jsonl", pi_talk().encode())])
    part().undo(target)
    assert not list(target.home.iterdir())


def test_a_changed_file_fails_the_landing(places):
    source, target = places
    files = [item for item in part().export(source) if item.size]
    files[-1] = replace(files[-1], blocks=lambda: iter([b"other"]))
    with pytest.raises(MoveError, match="did not arrive"):
        part().land(target, files)
    part().undo(target)
    assert not list(target.home.iterdir())


@pytest.mark.parametrize("count", [1, 7, None])
def test_undo_removes_what_landed_and_nothing_else(places, count):
    source, target = places
    kept = write(target.home, "workspace/notes")

    def interrupted():
        for number, item in enumerate(part().export(source)):
            if number == count:
                raise ConnectionError
            yield item

    if count is None:
        part().land(target, interrupted())
    else:
        with pytest.raises(ConnectionError):
            part().land(target, interrupted())
    part().undo(target)
    assert [name for name, _ in entries(target.home)] == ["workspace/notes"] and kept.is_file()


def test_the_old_home_can_be_neither_landed_on_nor_undone(places):
    source, _ = places
    for attempt in (lambda: part().undo(source), lambda: part().land(source, ())):
        with pytest.raises(MoveError):
            attempt()
    assert {name for name, _ in entries(source.home)} == set(FILES)


UNBOUND = {name: HarnessLaunchSpec(name, "worker", True, session_ref="talk", cwd="/work/app") for name in ("claude", "codex", "pi")}
TALKS = {"claude": "state/sessions/claude/-moved-app/talk.jsonl", "codex": "state/sessions/codex/2026/12/24/rollout-talk.jsonl",
         "pi": "state/pi/1_talk.jsonl"}


@pytest.mark.parametrize("harness", sorted(TALKS))
def test_the_landing_fails_if_the_conversation_in_use_did_not_arrive(places, harness):
    _, target = places
    here = replace(target, members=(UNBOUND[harness],))
    with pytest.raises(MoveError, match="talk"):
        part().land(here, [told(worker=True)])
    part().undo(here)
    part().land(replace(target, members=(replace(UNBOUND[harness], session_ref=None),)), [told(worker=False)])
    part().undo(here)
    body = pi_talk(target.home, "talk") if harness == "pi" else "{}\n"
    part().land(here, [told(worker=True), made_entry(TALKS[harness], body.encode())])


@pytest.mark.parametrize("harness", sorted(TALKS))
def test_the_landing_fails_if_a_conversation_arrived_that_the_old_device_did_not_have(places, harness):
    _, target = places
    here = replace(target, members=(UNBOUND[harness],))
    body = pi_talk(target.home, "talk") if harness == "pi" else "{}\n"
    with pytest.raises(MoveError, match="talk of worker arrived"):
        part().land(here, [told(worker=False), made_entry(TALKS[harness], body.encode())])
    part().undo(here)
    assert not list(entries(here.home))


def test_the_landing_finds_the_conversation_of_a_bound_member(places):
    _, target = places
    here = replace(target, members=(replace(WAITING, session_ref="talk"),))
    with pytest.raises(MoveError, match="talk"):
        part().land(here, [told(helper=True), made_entry("state/pi/1_talk.jsonl", pi_talk(target.home, "talk").encode())])
    part().undo(here)
    name = f"harness/{member_folder_name('helper')}/pi/sessions/1_talk.jsonl"
    part().land(here, [told(helper=True), made_entry(name, pi_talk(target.home, "talk").encode())])


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_conversation_that_is_a_link_to_nothing_fails_the_landing(places, harness):
    _, target = places
    name = TALKS[harness]
    lost = MoveFile(name, FileKind.LINK, target="missing.jsonl")
    with pytest.raises(MoveError, match="talk"):
        part().land(target, [made_entry(str(Path(name).with_name("first.jsonl")), b'{"cwd": "/moved/app"}\n'), lost])


def test_a_codex_row_is_checked_without_a_link_to_the_conversations(places):
    database(places[0].home, ("u", "/gone/rollout-u.jsonl"))
    fails(*places, "state_5.sqlite", "/gone/rollout-u.jsonl")


def test_a_codex_database_without_conversations_fails_the_landing(places):
    path = write(places[0].home, f"{NATIVE}/state_5.sqlite", "")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE other (id TEXT)")
    fails(*places, "state_5.sqlite", "no list of conversations")


def test_a_codex_database_that_is_a_link_is_not_opened(places):
    _, target = places
    database(target.home, ("u", str(places[0].home / ROLLOUT)), name="workspace/other.sqlite")
    before = (target.home / "workspace/other.sqlite").read_bytes()
    with pytest.raises(MoveError, match="not a regular file"):
        part().land(target, [made_entry(ROLLOUT, b"{}\n"),
                             MoveFile(f"{NATIVE}/state_5.sqlite", FileKind.LINK, target=str(target.home / "workspace/other.sqlite"))])
    assert (target.home / "workspace/other.sqlite").read_bytes() == before


@pytest.mark.parametrize(("folder", "words"), [("sessions/2026/12/25", "multiple rollouts"), ("sessions", "multiple rollouts")])
def test_two_codex_files_of_one_conversation_fail_the_landing(places, folder, words):
    for name in (f"sessions/2026/12/24/rollout-{'1' * 36}.jsonl", f"{folder}/rollout-x-{'1' * 36}.jsonl"):
        write(places[0].home, f"{OWN}/codex/{name}")
    fails(*places, words)


def test_two_claude_files_of_one_conversation_fail_the_landing(places):
    for folder in ("-a", "-b"):
        write(places[0].home, f"state/sessions/claude/{folder}/same.jsonl")
    fails(*places, "multiple project dirs")


def test_a_name_that_is_taken_fails_the_landing(places):
    source, _ = places
    write(source.home, "state/sessions/claude/-work-app/one.jsonl", json.dumps({"cwd": "/work/app"}) + "\n")
    write(source.home, "state/sessions/claude/-moved-app/two.jsonl")
    fails(*places, "-moved-app exists already")


def test_a_pi_name_that_is_taken_fails_the_landing(places):
    source, _ = places
    root = "state/home/.pi/agent/sessions"
    write(source.home, f"{root}/--work-app--/1_talk.jsonl", pi_talk("/work/app", "talk"))
    write(source.home, f"{root}/--moved-app--/1_talk.jsonl", pi_talk("/moved/app", "talk"))
    fails(*places, "1_talk.jsonl exists already")


@pytest.mark.parametrize("target_name", ["--moved-app--", ".1_talk.jsonl.tmp"])
def test_pi_writes_through_no_link(places, target_name):
    _, target = places
    root = "state/home/.pi/agent/sessions"
    kept = write(target.home, "workspace/kept", "kept")
    place = f"{root}/{target_name}" if target_name.startswith("--") else f"{root}/--moved-app--/{target_name}"
    sent = [told(helper=False), made_entry(f"{root}/--work-app--/1_talk.jsonl", pi_talk("/work/app", "talk").encode()),
            MoveFile(place, FileKind.LINK, target=str(kept.parent if target_name.startswith("--") else kept))]
    if target_name.startswith("--"):
        with pytest.raises(MoveError, match="--moved-app--"):
            part().land(target, sent)
    else:
        part().land(target, sent)
    assert [path.name for path in kept.parent.iterdir()] == ["kept"] and kept.read_text() == "kept"


@pytest.mark.parametrize(("cwd", "exists"), [("/work/app", False), ("{work}", True), ("{work}/gone", False)])
def test_the_folder_of_the_pi_conversation_in_use_must_exist(places, tmp_path, cwd, exists):
    source, target = places
    work = tmp_path.resolve() / "work"
    work.mkdir()
    write(source.home, "state/pi/1_talk.jsonl", pi_talk(cwd.format(work=work), "talk"))
    source, here = replace(source, members=(UNBOUND["pi"],)), replace(target, members=(UNBOUND["pi"],))
    if exists:
        part().land(here, part().export(source))
    else:
        with pytest.raises(MoveError, match="/moved/app|/gone"):
            part().land(here, part().export(source))


def test_two_devices_with_the_same_paths(places, tmp_path):
    source, _ = places
    sent = []
    for item in part().export(source):
        body = b"".join(item.blocks())
        sent.append(replace(item, blocks=lambda body=body: iter((body,))))
    source.home.rename(tmp_path / "other-device")
    source.home.mkdir(mode=0o700)
    here = cell(source.home, WAITING, arriving=True)
    part().land(here, sent)
    assert {name for name, _ in entries(here.home)} == {item.path for item in sent}
    part().undo(here)
    assert not list(entries(here.home))
