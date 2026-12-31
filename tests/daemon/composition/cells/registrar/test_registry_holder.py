"""Registry snapshots, live reads and the first pass over a reopened Agent directory.

``HOLDER`` and ``DIRECT`` are the whole list of what the registrar may ask the Agent
directory and which of those answers come straight from the registry, without an
Agent command. Exactly one of them writes. A new pass-through, or another registry
method behind an old one, must be added here by hand and reviewed as an exception.
``ORG_DIRECTORY`` covers the read guard acquired by the organization actor on
inclusion. It does not give the registrar access to the guard.

The two list tests read the source of ``_RegistryHolder`` and ``AgentDirectoryFacade``
and nothing else. Inside them they also refuse a ``getattr`` that could hide a name,
the domains object or the registry handed on whole, and they read ``async def`` like
``def``. They do not see code outside the two classes: a helper that is given the
holder or the directory itself, another place that hands the Agent directory to the
cell thread, or a method added to the domains object that forwards to the registry.
``BYPASSES`` adds each refused shape to the real class once.
"""

import ast
import inspect
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.composition import views
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.app.composition.cells import wiring
from mobe.core.app.composition.cells.wiring import _RegistryHolder
from mobe.core.domain.cells.model import CellError
from mobe.core.domain.cells.runtime import CellRuntime
from tests.daemon.cells.runtime.holder.test_rows import AID, CID, SPEC, unavailable
from tests.daemon.cells.runtime.holder.test_rows import world as world
from tests.daemon.composition.cells.test_cell_runtime_wiring import _app
from tests.identity.agents.registry.cleanup.test_forget_busy import PROMPT, lock_held

from .test_lookup_by_id import _opened

HOLDER = {
    "list",
    "by_agent_id",
    "registered_agent_id",
    "cell_cleanups",
    "cleanup_current",
    "now_ms",
    "forget_cleanup",
}
DIRECT = {
    "registered_agent_id": ("registered_agent_id", "reads"),
    "cell_cleanups": ("cell_cleanups", "reads"),
    "cleanup_current": ("cleanup_current", "reads"),
    "now_ms": ("now_ms", "reads"),
    "forget_cleanup": ("forget_cleanup", "writes"),
}
ORG_DIRECTORY = {"directory_registration": {"directory_registration"}}
OTHER_THREADS = {
    "__init__": {"owner", "machine"},
    "native_actor": {"native_actor"},
    "batch_actor_home": {"home_receipt"},
}


def _class(module, name, extra=""):
    """The class as it is in the source, with *extra* added to the end of its body."""
    tree = ast.parse(inspect.getsource(module))
    (found,) = (
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == name
    )
    found.body += ast.parse(extra).body
    return found


def _is_directory(node):
    """``agents`` or ``self._agents`` inside the holder."""
    if isinstance(node, ast.Name):
        return node.id == "agents"
    return isinstance(node, ast.Attribute) and node.attr == "_agents"


def _is_domains(node):
    """``domains`` or ``self._domains`` inside the Agent directory."""
    if isinstance(node, ast.Name):
        return node.id == "domains"
    return isinstance(node, ast.Attribute) and node.attr == "_domains"


def _is_self(node):
    return isinstance(node, ast.Name) and node.id == "self"


def _is_getattr(node):
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) > 1
    )


def _stored(node):
    return isinstance(getattr(node, "ctx", None), ast.Store)


def _asked(holder):
    """Names asked of the directory, how often it is used whole, and every ``getattr``
    that could hide a name: on the holder itself, or with a name that is not written out.
    """
    asked, named, hidden = set(), set(), []
    for node in ast.walk(holder):
        if isinstance(node, ast.Attribute) and _is_directory(node.value):
            asked.add(node.attr)
            named.add(id(node.value))
        elif _is_getattr(node) and _is_directory(node.args[0]):
            named.add(id(node.args[0]))
            if isinstance(node.args[1], ast.Constant):
                asked.add(node.args[1].value)
            else:
                hidden.append(ast.unparse(node))
        elif _is_getattr(node) and _is_self(node.args[0]):
            hidden.append(ast.unparse(node))
    whole = sum(
        _is_directory(node) and id(node) not in named and not _stored(node)
        for node in ast.walk(holder)
    )
    return asked, whole, hidden


def _reached(facade):
    """Registry attributes each member of the directory touches, and every other use
    of the registry or of the domains object there: handed on whole, or in a ``getattr``.
    """
    reached, loose = {}, []
    for member in facade.body:
        name = getattr(member, "name", "")
        plain = set()
        for node in ast.walk(member):
            if _is_getattr(node) and (
                _is_self(node.args[0]) or _is_domains(node.args[0])
            ):
                loose.append((name, "getattr"))
                plain.add(id(node.args[0]))
            if not isinstance(node, ast.Attribute):
                continue
            direct = (
                isinstance(node.value, ast.Attribute) and node.value.attr == "_registry"
            )
            if direct:
                reached.setdefault(name, set()).add(node.attr)
            if direct or _is_domains(node.value):
                plain.add(id(node.value))
        for node in ast.walk(member):
            if id(node) in plain or _stored(node):
                continue
            if isinstance(node, ast.Attribute) and node.attr == "_registry":
                loose.append((name, "registry"))
            elif _is_domains(node):
                loose.append((name, "domains"))
    return reached, loose


KEPT = [("__init__", "domains")]
ESCAPE = 'getattr({}, "_registry").destroy("worker")'
BYPASSES = {
    "getattr-on-domains": (
        "def later(self):\n    return " + ESCAPE.format("self._domains"),
        (None, [("later", "getattr")]),
    ),
    "getattr-on-self": (
        "def later(self):\n    return " + ESCAPE.format('getattr(self, "_domains")'),
        (None, [("later", "getattr")]),
    ),
    "getattr-on-the-argument": (
        "def later(self, domains):\n    return " + ESCAPE.format("domains"),
        (None, [("later", "getattr")]),
    ),
    "domains-handed-on": (
        "def later(self):\n    return escape(self._domains)",
        (None, [("later", "domains")]),
    ),
    "async-method": (
        'async def later(self):\n    return self._domains._registry.destroy("worker")',
        ({"destroy"}, []),
    ),
}
HIDDEN = {
    "getattr-on-self": (
        'def later(self):\n    return getattr(self, "_agents").destroy("worker")',
        "getattr(self, '_agents')",
    ),
    "name-not-written-out": (
        "def later(self, name):\n    return getattr(self._agents, name)()",
        "getattr(self._agents, name)",
    ),
}


def test_holder_asks_the_agent_directory_for_the_listed_names_only():
    asked, whole, hidden = _asked(_class(wiring, "_RegistryHolder"))
    assert asked == HOLDER
    assert whole == 1
    assert hidden == []


def test_agent_directory_reaches_the_registry_directly_for_the_listed_methods_only():
    reached, loose = _reached(_class(views, "AgentDirectoryFacade"))
    assert loose == KEPT
    assert (
        reached
        == {name: {method} for name, (method, _) in DIRECT.items()}
        | ORG_DIRECTORY
        | OTHER_THREADS
    )
    assert HOLDER.isdisjoint(ORG_DIRECTORY)
    assert DIRECT.keys() == HOLDER - {"list", "by_agent_id"}
    assert [name for name, (_, kind) in DIRECT.items() if kind == "writes"] == [
        "forget_cleanup"
    ]


@pytest.mark.parametrize("shape", sorted(BYPASSES))
def test_agent_directory_list_refuses_each_way_around_it(shape):
    extra, found = BYPASSES[shape]
    reached, loose = _reached(_class(views, "AgentDirectoryFacade", extra))
    assert (reached.get("later"), loose) == (found[0], KEPT + found[1])


@pytest.mark.parametrize("shape", sorted(HIDDEN))
def test_holder_list_refuses_a_hidden_name(shape):
    extra, found = HIDDEN[shape]
    asked, whole, hidden = _asked(_class(wiring, "_RegistryHolder", extra))
    assert (asked, whole, hidden) == (HOLDER, 1, [found])


def test_first_pass_sees_persisted_registry_before_registration(tmp_path, monkeypatch):
    with _opened(tmp_path) as first:
        aid = first.agents.create("worker").agent_id
    with _opened(tmp_path, machine="renamed") as reopened:
        app = _app(tmp_path)
        app.agents = reopened.agents
        seen = []
        begin = _RegistryHolder.begin_pass

        def observe(holder):
            begin(holder)
            seen.append((holder(aid), holder.live(aid)))

        monkeypatch.setattr(_RegistryHolder, "begin_pass", observe)
        monkeypatch.setattr(CellRuntime, "start", CellRuntime.run_once)
        try:
            assert cell_runtime(app) is not None
            assert seen[0] == (True, True)
        finally:
            close_cell_runtime(app)


def test_registry_snapshot_and_live_lookup_are_independent():
    records = {AID: SimpleNamespace(agent_id=AID)}
    registry = SimpleNamespace(list=lambda: records.values(), by_agent_id=records.get)
    holder = _RegistryHolder(registry)
    holder.begin_pass()
    records.clear()
    assert holder(AID) is True and holder.live(AID) is False
    holder.begin_pass()
    records[AID] = SimpleNamespace(agent_id=AID)
    assert holder(AID) is False and holder.live(AID) is True
    registry.list = unavailable
    holder.begin_pass()
    assert holder(AID) is None and holder.live(AID) is True
    registry.by_agent_id = unavailable
    with pytest.raises(OSError):
        holder.live(AID)


def test_missing_registry_refuses_writes(world):
    rt = world.start(holder=_RegistryHolder(None))
    rt.run_once()
    with pytest.raises(CellError, match="registry-unavailable"):
        rt.ensure(SPEC)


@pytest.mark.parametrize("retired", [False, True])
def test_mid_pass_ensure_preserves_new_holder(world, monkeypatch, retired):
    w = world
    c = w.seed(w.start("peer"))
    w.put(replace(c, name="remote", retired=retired, revision=4))
    records = {}
    registry = SimpleNamespace(list=lambda: records.values(), by_agent_id=records.get)
    rt = w.start(holder=_RegistryHolder(registry))
    read = w.fs.read_text_snapshot
    created = []

    def register(*args, **kwargs):
        snapshot = read(*args, **kwargs)
        if not created:
            records[AID] = SimpleNamespace(agent_id=AID)
            created.append(rt.ensure(SPEC))
        return snapshot

    monkeypatch.setattr(w.fs, "read_text_snapshot", register)
    rt.run_once()
    assert created and rt.lookup(CID) == w.read() == replace(created[0], revision=5)


def test_negative_snapshot_rechecked_under_lock_even_after_a_miss(world):
    w = world
    w.seed(w.start("peer"))
    calls = []

    def lookup(aid):
        calls.append((aid, rt._lock._is_owned()))
        if len(calls) == 1:
            return None
        raise OSError("registry unavailable")

    registry = SimpleNamespace(list=lambda: (), by_agent_id=lookup)
    rt = w.start(holder=_RegistryHolder(registry))
    rt._agents.begin()
    cell = w.read()
    assert rt._agents.held(cell) is False
    assert rt._agents.held(cell) is None
    assert calls == [(AID, True), (AID, True)]
    rt.run_once()
    assert rt.lookup(CID) is None and not w.cache.copies(CID)


def test_composed_runtime_expires_a_cleanup_record_through_the_agent_directory(tmp_path, monkeypatch):
    with _opened(tmp_path) as domains:
        domains.agents.create("worker")
        domains.agents.destroy("worker")
        (record,) = domains.agents.cell_cleanups()
        app = _app(tmp_path)
        app.agents = domains.agents
        monkeypatch.setattr(CellRuntime, "start", CellRuntime.run_once)
        try:
            rt = cell_runtime(app)
            due = record.recorded_at_ms + 30 * 86_400_000
            monkeypatch.setattr(domains._registry, "_clock", lambda: due - 1)
            statements = []
            domains._registry._db.set_trace_callback(statements.append)
            rt.run_once()
            assert tuple(domains.agents.cell_cleanups()) == (record,)
            assert _writes(statements) == []
            monkeypatch.setattr(domains._registry, "_clock", lambda: due)
            rt.run_once()
            domains._registry._db.set_trace_callback(None)
            assert not domains.agents.cell_cleanups()
            assert "cell.pass_failed" not in app.logged
            begin, delete, commit = _writes(statements)
            assert (begin, commit) == ("BEGIN IMMEDIATE", "COMMIT")
            assert delete.startswith("DELETE FROM lifecycle_resources WHERE resource_key=")
        finally:
            close_cell_runtime(app)


def test_holder_and_agent_directory_pass_the_choice_not_to_wait(tmp_path):
    with _opened(tmp_path) as domains:
        assert isinstance(domains.agents, views.AgentDirectoryFacade)
        domains.agents.create("worker")
        domains.agents.destroy("worker")
        living = domains.agents.create("helper")
        (record,) = domains.agents.cell_cleanups()
        holder = _RegistryHolder(domains.agents)
        holder.begin_pass()
        with lock_held(domains._registry):
            assert holder.live(living.agent_id, wait=False) is None
            assert holder.live(record.agent_id, wait=False) is None
            started = time.monotonic()
            assert holder.cleanup_current(record, wait=False) is None
            assert holder.cell_cleanups(wait=False) is None
            assert holder.forget_cleanup(record) is False
            assert time.monotonic() - started < PROMPT
        assert holder.live(living.agent_id, wait=False) is True
        assert holder.live(record.agent_id, wait=False) is False
        assert holder.live(living.agent_id) is True
        assert holder.live(record.agent_id) is False
        assert holder.cleanup_current(record, wait=False) is True
        assert holder.cleanup_current(record) is True
        assert holder.cell_cleanups(wait=False) == (record,)
        assert tuple(domains.agents.cell_cleanups()) == (record,)


def _writes(statements):
    """Everything the registry connection ran that is neither a read nor a setting."""
    return [sql for sql in statements if not sql.startswith(("SELECT", "PRAGMA"))]
