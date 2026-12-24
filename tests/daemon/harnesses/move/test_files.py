"""Files of an agent home are read and written one block at a time, and no link is followed (#2719)."""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.runtime.ports.interface import (
    FileKind, MoveError, MoveFile, MovingCell, entries, inner_folders, leads_outside, made_entry, new_file, read_entry,
    read_inner, remove_entries, renamed, write_entries,
)
from mobe.kernel import link_directory

FOLDERS = (("old", "new/deeper"),)


@pytest.fixture
def homes(tmp_path):
    source, target = tmp_path.resolve() / "source", tmp_path.resolve() / "target"
    source.mkdir()
    target.mkdir()
    return source, target


def write(home, name, text="text"):
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def read(home):
    return [read_entry(home / name, name) for name, kind in entries(home) if kind is not None]


def test_files_links_and_empty_folders_arrive(homes):
    source, target = homes
    write(source, "folder/file").chmod(0o640)
    (source / "empty").mkdir()
    link_directory("folder", source / "link")
    assert write_entries(target, read(source)) == {"folder/file", "empty", "link"}
    assert dict(entries(target)) == {"folder/file": FileKind.FILE, "empty": FileKind.FOLDER, "link": FileKind.LINK}
    assert (target / "folder/file").read_text() == "text" and (target / "link").readlink() == Path("folder")


def test_a_large_file_is_read_in_blocks(homes):
    source, target = homes
    content = b"0123456789abcdef" * 160_000
    write(source, "large").write_bytes(content)
    item, = read(source)
    assert item.size == len(content) and max(len(block) for block in item.blocks()) <= 1024 * 1024
    write_entries(target, [item])
    assert (target / "large").read_bytes() == content


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_pipe_has_no_kind_and_cannot_be_read(homes):
    os.mkfifo(homes[0] / "pipe")
    assert list(entries(homes[0])) == [("pipe", None)]
    with pytest.raises(MoveError):
        read_entry(homes[0] / "pipe", "pipe")


@pytest.mark.parametrize("change", [
    {"blocks": lambda: iter([b"other"])}, {"blocks": lambda: iter(())}, {"path": "../outside"}, {"path": "/outside"},
    {"path": "a/../../outside"}, {"path": ""},
])
def test_a_changed_or_misplaced_file_is_refused(homes, change):
    with pytest.raises(MoveError):
        write_entries(homes[1], [replace(made_entry("a/file", b"text"), **change)])
    assert not (homes[1].parent / "outside").exists()


@pytest.mark.parametrize("failure", ["other content", "no answer"])
def test_a_file_that_did_not_arrive_leaves_nothing_and_can_be_sent_again(homes, failure):
    def blocks():
        yield b"te"
        if failure == "no answer":
            raise ConnectionError(failure)

    item = made_entry("a/file", b"text")
    with pytest.raises((MoveError, ConnectionError)):
        write_entries(homes[1], [replace(item, blocks=blocks)])
    assert list(entries(homes[1])) == [("a", FileKind.FOLDER)]
    assert write_entries(homes[1], [item]) == {"a/file"}
    assert list(entries(homes[1])) == [("a/file", FileKind.FILE)]


def test_a_name_is_written_once_and_never_through_a_link(homes):
    _, target = homes
    with pytest.raises(MoveError, match="twice"):
        write_entries(target, [made_entry("file", b""), made_entry("file", b"")])
    with pytest.raises(MoveError, match="exists already"):
        write_entries(target, [made_entry("file", b"")])
    link_directory(homes[0], target / "link")
    with pytest.raises(MoveError, match="does not lie"):
        write_entries(target, [made_entry("link/file", b"")])
    assert not list(homes[0].iterdir())


def test_removing_entries_leaves_the_others_and_what_a_link_leads_to(homes):
    source, target = homes
    write(source, "kept")
    write(target, "a/b/file")
    write(target, "a/kept")
    (target / "c/empty").mkdir(parents=True)
    link_directory(source, target / "link")
    remove_entries(target, ["a/b/file", "c/empty", "link"])
    assert [name for name, _ in entries(target)] == ["a/kept"] and (source / "kept").is_file()


@pytest.mark.parametrize(("path", "target", "expected"), [
    ("old/link", "file", ("new/deeper/link", "file")),
    ("old/link", "{home}/old/file", ("new/deeper/link", "{home}/new/deeper/file")),
    ("link", "{home}/old", ("link", "{home}/new/deeper")),
    ("older/link", "{home}/older/file", ("older/link", "{home}/older/file")),
    ("old/link", "/outside", ("new/deeper/link", "/outside")),
    ("old/link", "../file", None),
    ("link", "old/file", None),
])
def test_a_link_follows_a_renamed_folder_or_is_named(homes, path, target, expected):
    home = homes[0]
    item = replace(made_entry(path, b""), kind=FileKind.LINK, target=target.format(home=home))
    if expected is None:
        with pytest.raises(MoveError, match=path):
            renamed(item, home, FOLDERS)
    else:
        moved = renamed(item, home, FOLDERS)
        assert (moved.path, moved.target) == (expected[0], expected[1].format(home=home))


def test_the_renamed_folders_may_be_given_once(homes):
    home = homes[0]
    link = replace(made_entry("old/link", b""), kind=FileKind.LINK, target=f"{home}/old/file")
    moved = renamed(link, home, iter((("other", "another"), *FOLDERS)))
    assert (moved.path, moved.target) == ("new/deeper/link", f"{home}/new/deeper/file")


def test_inner_folders_names_each_real_folder_of_the_home_once(homes):
    source, target = homes
    (source / "a/x").mkdir(parents=True)
    write(source, "a/file")
    link_directory(source / "a/x", source / "a/y")
    link_directory(target, source / "a/z")
    assert inner_folders(source, ("a/*", "a/x", "missing")) == [source / "a/x"]


def test_the_longest_moved_folder_decides_the_new_path():
    cell = MovingCell(Path("/new"), (), moved=(("/old", "/new"), ("/old/work", "/work")))
    assert [cell.new_path(path) for path in ("/old/a", "/old/work/b", "/older", "relative")] == ["/new/a", "/work/b", None, None]


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes; Windows uses ACLs")
def test_every_folder_on_the_way_to_a_file_is_private(homes):
    source, target = homes
    write(source, "state/config/deeper/file")
    write_entries(target, [read_entry(source / "state/config/deeper/file", "state/config/deeper/file")])
    assert {path.name: path.stat().st_mode & 0o777 for path in target.rglob("*") if path.is_dir()} == {
        "state": 0o700, "config": 0o700, "deeper": 0o700}


def link(name, target):
    return MoveFile(name, FileKind.LINK, target=str(target))


@pytest.mark.parametrize("links", [
    [("a", "{outside}")], [("a", "../source")], [("a", "{home}/../source")], [("a", "b/../../source")],
    [("a", "b/../../source"), ("b", "folder")], [("a", "b/../source"), ("b", ".")], [("b", "."), ("a", "b/../source")],
    [("folder/a", "../b/../source"), ("b", "{home}")],
])
def test_no_link_that_leads_out_of_the_home_is_left(homes, links):
    outside, target = homes
    sent = [made_entry("folder/file", b"")] + [link(name, to.format(outside=outside, home=target)) for name, to in links]
    with pytest.raises(MoveError, match="out of the agent home"):
        write_entries(target, sent)
    assert list(entries(target)) == [("folder/file", FileKind.FILE)]


def test_a_second_part_cannot_turn_a_link_of_the_first_one_outside(homes):
    _, target = homes
    write_entries(target, [link("a", "b/../source")])
    with pytest.raises(MoveError, match="out of the agent home"):
        write_entries(target, [link("b", ".")])
    assert [name for name, _ in entries(target)] == ["a"]


def test_links_that_stay_inside_arrive_also_through_each_other(homes):
    _, target = homes
    write_entries(target, [link("a", "b/file"), link("b", "folder"), link("c", target / "folder"), made_entry("folder/file", b"text")])
    assert (target / "a").read_text() == "text" and (target / "c").resolve() == target / "folder"


def test_a_link_counts_by_where_it_really_leads(homes):
    source, target = homes
    write(source, "real/file")
    for name, to in (("in", "real"), ("out", target), ("via", "out/file"), ("up", "../target")):
        link_directory(to, source / name)
    assert {name: leads_outside(source, name) for name in ("in", "out", "via", "up")} == {
        "in": False, "out": True, "via": True, "up": True}


def test_an_absolute_link_is_sent_with_the_real_path_of_the_home(homes, tmp_path):
    source, _ = homes
    write(source, "real/file")
    link_directory(source, tmp_path / "other-name")
    link_directory(tmp_path / "other-name/real", source / "link")
    link_directory("real", source / "relative")
    assert read_inner(source, "link").target == str(source / "real")
    assert read_inner(source, "relative").target == "real"


def test_a_file_that_appears_during_the_transfer_is_kept(homes):
    _, target = homes

    def blocks():
        yield b"te"
        write(target, "a/file", "of somebody else")
        yield b"xt"

    with pytest.raises(MoveError, match="exists already"):
        write_entries(target, [replace(made_entry("a/file", b"text"), blocks=blocks)])
    assert list(entries(target)) == [("a/file", FileKind.FILE)] and (target / "a/file").read_text() == "of somebody else"


def test_without_hard_links_nothing_is_written(homes, monkeypatch):
    def refuse(*_, **__):
        raise PermissionError("not supported")

    monkeypatch.setattr(os, "link", refuse)
    with pytest.raises(OSError, match="not supported"):
        write_entries(homes[1], [made_entry("file", b"text")])
    assert not list(entries(homes[1]))


@pytest.mark.parametrize("replaces", [False, True])
def test_a_new_file_gets_its_name_at_the_end_and_replaces_only_if_asked(homes, replaces):
    path = write(homes[0], "file", "before")
    if replaces:
        with new_file(path, 0o640, replaces=True) as copy:
            copy.write_text("after")
            assert path.read_text() == "before"
        assert path.read_text() == "after"
    else:
        with pytest.raises(MoveError, match="exists already"), new_file(path, 0o640) as copy:
            copy.write_text("after")
        assert path.read_text() == "before"
    with pytest.raises(ValueError), new_file(path, 0o640, replaces=True) as copy:
        copy.write_text("half")
        raise ValueError
    assert [name for name, _ in entries(homes[0])] == ["file"] and path.read_text() != "half"


def test_an_absolute_name_is_refused_even_inside_the_home(homes):
    with pytest.raises(MoveError, match="does not lie"):
        write_entries(homes[1], [made_entry(str(homes[1] / "file"), b"")])


@pytest.mark.parametrize("name", ["", "../source/kept", "{home}/own", "{outside}/kept", "a/../own", "link/kept"])
def test_only_names_inside_the_home_are_removed(homes, name):
    source, target = homes
    write(source, "kept")
    write(target, "own")
    link_directory(source, target / "link")
    with pytest.raises(MoveError, match="does not lie"):
        remove_entries(target, ["own", name.format(home=target, outside=source)])
    assert (source / "kept").is_file() and (target / "own").is_file()
