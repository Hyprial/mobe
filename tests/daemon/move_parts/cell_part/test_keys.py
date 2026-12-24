"""Keys travel without the logins of a harness, and no key shows up anywhere else (#2719). All keys are made up."""

import json
import sqlite3
import traceback
from contextlib import closing
from dataclasses import replace

import pytest

from mobe.core.domain.cells.kinds.agent.secret_store.store import AgentSecretStore
from mobe.core.runtime.ports.interface import MoveError, entries, made_entry

from .support import KEY, LOGIN, everything, move

KEYS = "state/arrived/keys.json"


@pytest.fixture
def keys(pair):
    store = AgentSecretStore(pair.source.home)
    store.set(service="forge", field="FORGE_TOKEN", value=KEY, actor="user:alice", via="cli", at_ms=11)
    store.set(service="mail", field="MAIL_PASSWORD", value="short-pass", actor="user:alice", via="cli", at_ms=12)
    store.set(service="claude", field="CLAUDE_CODE_OAUTH_TOKEN", value=LOGIN, actor="user:alice", via="cli", at_ms=13)
    return pair


def test_every_key_but_a_harness_login_is_in_the_new_store(keys):
    move(keys)
    rows = AgentSecretStore(keys.target.home, read_only=True).list()
    assert [(row.service, row.field, row.value, row.updated_at_ms) for row in rows] == [
        ("forge", "FORGE_TOKEN", KEY, 11), ("mail", "MAIL_PASSWORD", "short-pass", 12)]
    assert len(AgentSecretStore(keys.source.home, read_only=True).list()) == 3


def test_no_key_is_outside_the_store_and_no_login_leaves_the_device(keys):
    sent = list(keys.old.part.export(keys.source))
    assert LOGIN.encode() not in b"".join(block for item in sent for block in item.blocks())
    seen = f"{sent!r} {keys.old.part.owns(keys.source)!r} {keys.old.part.check(keys.source)!r}"
    keys.new.part.land(keys.target, sent)
    for value in (KEY, LOGIN, "short-pass"):
        assert value not in seen
        found = {name for home in (keys.old.home, keys.new.home) for name, body in everything(home).items() if value.encode() in body}
        assert found == {"agents/worker/secrets.sqlite"}
    assert LOGIN.encode() not in b"".join(everything(keys.new.home).values())
    assert not (keys.target.home / KEYS).exists()


def test_the_login_and_the_history_that_stay_are_named(keys):
    assert [(item.message, item.blocks) for item in keys.old.part.check(keys.source)] == [
        ("Not carried: the login claude/CLAUDE_CODE_OAUTH_TOKEN in the key store", False),
        ("Not carried: the history of the key store", False)]


@pytest.mark.parametrize("damage", [
    lambda item: replace(item, sha256="0" * 64),
    lambda item: replace(item, size=item.size + 1),
    lambda item: made_entry(KEYS, b"".join(item.blocks())[:-1]),
    lambda item: made_entry(KEYS, json.dumps([["forge", "PATH", KEY, 1]]).encode()),
])
def test_a_failed_landing_does_not_repeat_a_key(keys, damage):
    sent = [damage(item) if item.path == KEYS else item for item in keys.old.part.export(keys.source)]
    with pytest.raises(MoveError) as caught:
        keys.new.part.land(keys.target, sent)
    assert KEY not in "".join(traceback.format_exception(caught.value))
    error = caught.value
    while error is not None:
        assert KEY not in f"{error!r} {vars(error)!r} {getattr(error, 'doc', None)!r}"
        error = error.__cause__ or error.__context__
    keys.new.part.undo(keys.target)
    assert list(entries(keys.target.home)) == []


def test_a_key_the_new_store_refuses_blocks_before_the_move(keys):
    with closing(sqlite3.connect(keys.source.home / "secrets.sqlite")) as connection, connection:
        connection.execute("UPDATE secrets SET field = 'PATH' WHERE service = 'forge'")
    blocking, = (item.message for item in keys.old.part.check(keys.source) if item.blocks)
    assert "forge/PATH" in blocking and KEY not in blocking


def test_a_damaged_key_store_blocks_before_the_move(keys):
    (keys.source.home / "secrets.sqlite").write_bytes(b"not a database" + KEY.encode())
    problem, = keys.old.part.check(keys.source)
    assert problem.blocks and "key store" in problem.message and KEY not in problem.message


def test_an_agent_without_keys_gets_no_store(pair):
    assert pair.old.part.check(pair.source) == ()
    move(pair)
    assert not (pair.target.home / "secrets.sqlite").exists()
