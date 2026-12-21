# Decisions (slice #1667, design group-share-incremental §2.2):
# - The key log is complete only while every change of an authoritative content
#   document happens inside ``BlockJournal.recording``.  ``KNOWN`` names every
#   function of the document package that can reach such a change; a new one
#   must be put inside ``recording`` (or shown not to touch an authoritative
#   content document) and then added here.
# - A mention counts, not only a call: an alias or ``getattr`` changes a
#   document as well.  The blocks root counts too, because whoever has the map
#   can write it.  Code outside a function belongs to ``<module>``.
#   In ``space_state.py`` "blocks" is the name of a write option, not the root.
# - Naming the two recorded places is not enough: the change must be lexically
#   in the body of ``recording``, and ``recording`` must be entered before the
#   transaction, because the events come when the transaction ends.
# - The checks read a mapping of sources, so ``MUTANTS`` can prove for each way
#   around them that it is seen.  The first one is the reviewer's.
"""Every place that can change a content document is known, and is recorded."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import document

Sources = Mapping[str, str]
REMOTE, COMMIT, CONTENT = "coordinator/remote.py", "coordinator/commit.py", "operations/content.py"
KNOWN = {
    (REMOTE, "_accept_remote", "update"),
    (CONTENT, "initialize", "write"),
    (CONTENT, "content_operation", "write"),
    ("model.py", "set", "write"),
    ("coordinator/registry.py", "__init__", "update"),
    ("coordinator/registry.py", "load_directory", "update"),
    ("model.py", "__init__", "update"),
    ("model.py", "apply_update", "update"),
    ("model.py", "update", "update"),
    ("model.py", "is_block_map", "root"),
    ("blocks.py", "<module>", "root"),
    ("blocks.py", "inspect_doc", "root"),
    ("blocks.py", "materialize", "root"),
    ("blocks.py", "replace_atomic_json", "root"),
    ("blocks.py", "replace_blocks", "root"),
    ("journal.py", "_observe", "root"),
    ("journal.py", "_locked_blocks_since", "root"),
    ("space_state.py", "_make_space_operation", "root"),
    ("space_state.py", "_execute_space_operation", "root"),
}
_WRITERS = {"replace_blocks", "replace_atomic_json"}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _package() -> dict[str, str]:
    root = Path(document.__file__).parent
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in root.rglob("*.py")}


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kind(node: ast.AST) -> str | None:
    name = _name(node)
    if name == "apply_update":
        return "update"
    if name in _WRITERS or (
        isinstance(node, ast.Call) and _name(node.func) == "set" and any(word.arg == "blocks" for word in node.keywords)
    ):
        return "write"
    return "root" if name in ("ROOT", "blocks") and not (isinstance(node, ast.Name) and name == "blocks") else None


def _owned(node: ast.AST, owner: str = "<module>") -> Iterator[tuple[str, ast.AST]]:
    for child in ast.iter_child_nodes(node):
        inner = child.name if isinstance(child, _FUNCTIONS) else owner
        yield inner, child
        yield from _owned(child, inner)


def _sites(sources: Sources) -> set[tuple[str, str, str]]:
    return {
        (path, owner, kind)
        for path, text in sources.items() for owner, node in _owned(ast.parse(text)) if (kind := _kind(node))
    }


def _function(sources: Sources, path: str, name: str) -> ast.AST:
    [found] = [node for node in ast.walk(ast.parse(sources[path])) if isinstance(node, _FUNCTIONS) and node.name == name]
    return found


def _calls(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Call) and _name(node.func) == name


def _recorded(function: ast.AST) -> set[ast.AST]:
    """What runs in the body of a ``recording`` that is entered before anything else."""

    named = {
        target.id for node in ast.walk(function) if isinstance(node, ast.Assign) and _calls(node.value, "recording")
        for target in node.targets if isinstance(target, ast.Name)
    }
    inside: set[ast.AST] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.With):
            first = node.items[0].context_expr
            if _calls(first, "recording") or _name(first) in named:
                inside.update(step for line in node.body for step in _here(line))
    return inside


def _here(node: ast.AST) -> Iterator[ast.AST]:
    """*node* and what runs with it; a function it defines runs some other time."""

    yield node
    if not isinstance(node, (*_FUNCTIONS, ast.Lambda)):
        for child in ast.iter_child_nodes(node):
            yield from _here(child)


def _unrecorded(sources: Sources) -> list[str]:
    remote, local = _function(sources, REMOTE, "_accept_remote"), _function(sources, COMMIT, "_run_stamped")
    changes = [
        *((remote, node) for node in ast.walk(remote) if _kind(node) == "update"),
        *((local, node) for node in ast.walk(local) if _name(node) == "operation"),
    ]
    assert {function for function, _node in changes} == {remote, local}
    return [ast.unparse(node) for function, node in changes if node not in _recorded(function)]


def _wrong(sources: Sources) -> bool:
    return _sites(sources) != KNOWN or bool(_unrecorded(sources))


def test_no_new_place_changes_a_document_unseen() -> None:
    assert _sites(_package()) == KNOWN


def test_the_two_places_that_change_a_content_document_record_it() -> None:
    assert _unrecorded(_package()) == []


def _replaced(path: str, old: str, new: str) -> Callable[[dict[str, str]], None]:
    def change(sources: dict[str, str]) -> None:
        assert sources[path].count(old) == 1
        sources[path] = sources[path].replace(old, new)

    return change


def _added(text: str) -> Callable[[dict[str, str]], None]:
    def change(sources: dict[str, str]) -> None:
        sources[REMOTE] += text

    return change


_RECORDED = "                document.apply_update(update)\n"
_ENTERED = "with recording, local_commit(document, kind, self.author, via=self.actor) as stamp:"
MUTANTS = {
    "after the context": _replaced(REMOTE, _RECORDED, "                pass\n            document.apply_update(update)\n"),
    "in a function defined inside": _replaced(
        REMOTE, _RECORDED, "                later = lambda: document.apply_update(update)\n            later()\n"
    ),
    "transaction first": _replaced(
        COMMIT, _ENTERED, "with local_commit(document, kind, self.author, via=self.actor) as stamp, recording:"
    ),
    "local without recording": _replaced(COMMIT, _ENTERED, _ENTERED.replace("recording, ", "")),
    "new function": _added("\n\ndef _other(document, update):\n    document.apply_update(update)\n"),
    "async function": _added("\n\nasync def _other(document, update):\n    document.apply_update(update)\n"),
    "alias": _added("\n\ndef _other(document, update):\n    change = document.apply_update\n    change(update)\n"),
    "getattr": _added('\n\ndef _other(document, update):\n    getattr(document, "apply_update")(update)\n'),
    "module level": _added("\n\n_CHANGE = _ContentDocument.apply_update\n"),
    "map write": _added('\n\ndef _other(doc):\n    doc.get("blocks", type=Map)["x"] = "1"\n'),
    "map write by the constant": _added("\n\ndef _other(doc):\n    doc.get(block_map.ROOT, type=Map)[\"x\"] = \"1\"\n"),
    "map write by index": _added('\n\ndef _other(doc):\n    doc["blocks"]["x"] = "1"\n'),
    "helper": _added("\n\ndef _other(doc, text):\n    block_map.replace_blocks(doc, text)\n"),
}


@pytest.mark.parametrize("name", MUTANTS)
def test_a_way_around_the_recording_is_seen(name: str) -> None:
    sources = _package()
    MUTANTS[name](sources)
    assert _wrong(sources)
