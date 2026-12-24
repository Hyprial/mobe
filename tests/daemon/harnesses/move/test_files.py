"""Files of an agent home are read and written one block at a time, and no link is followed (#2719)."""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.runtime.ports.interface import (
    FileKind, MoveError, MovingCell, entries, inner_folders, made_entry, read_entry, remove_entries, renamed, write_entries,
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
