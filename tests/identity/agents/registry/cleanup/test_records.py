"""Interrupt each SQL statement in the transaction and inspect a fresh connection."""

import json
import sqlite3

import pytest

from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.lifecycle_manager.steps import (
    _command,
    _operation_from_json,
    _operation_json,
    _plan,
)
from mobe.identity import AgentRegistry, CreateAgentCommand, DestroyAgentCommand
from mobe.kernel import LifecycleMutationRequest
from tests.daemon.lifecycle.process.manager.support import _spec


def registry(root, home=False):
    return AgentRegistry(
        root / "agents.db",
        owner="owner",
        machine="node",
        clock=lambda: 123456,
        mobe_home=root / "home" if home else None,
    )


PREFIX = "agent-cell-cleanup:"
DELETIONS = [
    ("direct", "unknown"),
    ("prepared", "unknown"),
    ("landing", "landing-rolled-back"),
    ("rotate", "changed-id"),
    ("lifecycle", "unknown"),
    ("home", "unknown"),
    ("undo", "landing-rolled-back"),
]
RETURNS = ("restore", "revive", "revive-home")
HOMES = ("prepared", "home", "revive-home")


def record(db, agent):
    return db.execute(
        "SELECT * FROM lifecycle_resources WHERE resource_key=?",
        (PREFIX + agent.agent_id,),
    ).fetchone()


class Interruption(BaseException):
    pass


class Fault:
    def __init__(self, db, stop):
        self.db, self.stop = db, stop
        self.sql = []

    def __getattr__(self, name):
        return getattr(self.db, name)

    def __enter__(self):
        self.db.__enter__()
        return self

    def __exit__(self, *args):
        return self.db.__exit__(*args)

    def execute(self, sql, *args):
        result = self.db.execute(sql, *args)
        if self.db.in_transaction:
            self.sql.append(sql)
            if len(self.sql) == self.stop:
                raise Interruption
        return result


class Refusal(Fault):
    def execute(self, sql, *args):
        if "INSERT" in sql and args and str(args[0][0]).startswith(PREFIX):
            self.sql.append(sql)
            raise sqlite3.OperationalError("disk I/O error")
        return self.db.execute(sql, *args)


def lifecycle(reg, direction, command, token=None):
    request = LifecycleMutationRequest(
        command.correlation_id,
        f"op:{direction}:{command.correlation_id}",
        "op",
        token,
        command,
    )
    return reg.apply_lifecycle(request)


def mutate(reg, path, agent, token=None):
    if path == "direct":
        return reg.destroy(agent.actor)
    if path == "prepared":
        return reg.prepare_destroy_record(agent.actor, agent.entity_token)
    if path == "landing":
        return reg.prepare_destroy_settlement(agent.actor, agent.entity_token)
    if path == "rotate":
        return reg.rotate_secret_authority(agent.actor)
    if path == "restore":
        return reg.create(agent.actor, entity_token=agent.entity_token)
    if path.startswith("revive"):
        command = CreateAgentCommand("revive", agent.actor)
        return lifecycle(reg, "compensation", command, token)
    command = DestroyAgentCommand("remove", agent.actor)
    direction = "compensation" if path == "undo" else "forward"
    request = LifecycleMutationRequest(
        "remove", f"op:{direction}:1", "op", None, command
    )
    if path == "home":
        return reg.prepare_home_lifecycle(request)
    return reg.apply_lifecycle(request)


@pytest.mark.parametrize("path,reason", DELETIONS + [(path, None) for path in RETURNS])
def test_transaction(tmp_path, path, reason):
    def attempt(stop):
        root = tmp_path / str(stop)
        reg = registry(root, path in HOMES)
        agent = reg.create("worker")
        token = before = None
        if path == "restore":
            reg.destroy(agent.actor)
        elif path in RETURNS:
            removal = DestroyAgentCommand("remove", agent.actor, cleanup_reason="moved")
            token = lifecycle(reg, "forward", removal)[0].resource_token
        if path in RETURNS:
            before = record(reg._db, agent)
        fault = Fault(reg._db, stop)
        reg._db = fault
        try:
            assert before or path not in RETURNS
            if stop:
                with pytest.raises(Interruption):
                    mutate(reg, path, agent, token)
            else:
                mutate(reg, path, agent, token)
        finally:
            reg.close()
        reopened = registry(root)
        try:
            row = record(reopened._db, agent)
            found = reopened.get_by_agent_id(agent.agent_id)
            present = found is not None
            assert present == (bool(stop) != (path in RETURNS))
            assert (row is None) == present
            assert found is None or found.entity_token == agent.entity_token
            if row and path in RETURNS:
                assert tuple(row) == tuple(before)
            elif row:
                assert row["active"] == 1 and row["resource_token"]
                assert json.loads(row["payload"]) == dict(
                    agentId=agent.agent_id,
                    owner=agent.owner,
                    machine=agent.machine,
                    entityToken=agent.entity_token,
                    reason=reason,
                    recordedAtMs=123456,
                )
            if path == "rotate":
                assert (reopened.require("worker").agent_id != agent.agent_id) == (
                    not stop
                )
        finally:
            reopened.close()
        return fault.sql

    queries = attempt(0)
    assert queries[0] == "BEGIN IMMEDIATE"
    assert any("lifecycle_resources" in sql for sql in queries)
    for index in range(1, len(queries) + 1):
        assert attempt(index) == queries[:index]


@pytest.mark.parametrize("path", [path for path, _ in DELETIONS])
def test_unsaved_record_fails_the_deletion(tmp_path, path):
    reg = registry(tmp_path, path in HOMES)
    agent = reg.create("worker")
    fault = Refusal(reg._db, 0)
    reg._db = fault
    try:
        with pytest.raises(sqlite3.OperationalError):
            mutate(reg, path, agent)
    finally:
        reg.close()
    assert len(fault.sql) == 1
    reopened = registry(tmp_path)
    try:
        assert reopened.get_by_agent_id(agent.agent_id) is not None
        assert record(reopened._db, agent) is None
    finally:
        reopened.close()


@pytest.mark.parametrize("reason", [None, "moved", "destroyed"])
def test_resume_stored_remove_and_replay(tmp_path, reason):
    op = LifecycleOperation.remove(
        "remove", _spec(), **({"cleanup_reason": reason} if reason else {})
    )
    stored = _operation_json(op)
    if reason is None:
        assert "cleanupReason" not in stored
    else:
        assert json.loads(stored)["cleanupReason"] == reason
    original = registry(tmp_path, True)
    agent = original.create("worker")
    original.close()
    resumed = _operation_from_json(stored)
    assert _operation_json(resumed) == stored
    step = next(
        s for s in _plan(resumed) if s.domain == "agent" and s.forward == "destroy"
    )
    command = _command(
        step,
        "forward",
        correlation="remove",
        attempt_token="remove:forward:1",
        generation=2,
        version=1,
    )
    request = LifecycleMutationRequest(
        "remove", "remove:forward:1", "remove", None, command
    )
    reg = registry(tmp_path, True)
    try:
        assert reg.apply_lifecycle(request)[0].changed
        assert reg.get("worker") is None
        row = record(reg._db, agent)
        assert row and json.loads(row["payload"])["reason"] == (reason or "unknown")
        assert reg.apply_lifecycle(request)[2]
        assert not reg.destroy("worker")
        reg.create("worker")
        assert tuple(record(reg._db, agent)) == tuple(row)
    finally:
        reg.close()


def test_active_record_is_not_a_recovery_claim(tmp_path):
    reg = registry(tmp_path)
    agent = reg.create("worker")
    mutate(reg, "lifecycle", agent)
    reg.close()
    reg = registry(tmp_path)
    try:
        row = record(reg._db, agent)
        assert row and row["active"] == 1
        assert len(reg.lifecycle_effect_claims()) == 1
        assert reg.expire_lifecycle_receipts() == 1
        assert reg.lifecycle_effect_claims() == []
        assert reg.expire_lifecycle_receipts() == 0
        assert tuple(record(reg._db, agent)) == tuple(row)
    finally:
        reg.close()
