"""Deleting a cleanup record needs the exact record, its thirty days and an absent Agent.

Every record here is written at ``WRITTEN``. ``removed`` then moves the registry clock
to the first expired millisecond, so each test fails for its own reason only.
"""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.identity.agents.registry.cleanup.test_records import (
    PREFIX,
    Fault,
    Interruption,
    record,
    registry,
)


WRITTEN = 123456
EXPIRED = WRITTEN + 30 * 86_400_000


@pytest.fixture
def reg(tmp_path):
    reg = registry(tmp_path)
    yield reg
    reg.close()


def removed(reg, name="worker"):
    reg._clock = lambda: WRITTEN
    agent = reg.create(name)
    assert reg.destroy(name, cleanup_reason="destroyed")
    (found,) = (r for r in reg.cell_cleanups() if r.agent_id == agent.agent_id)
    assert found.recorded_at_ms == WRITTEN
    reg._clock = lambda: EXPIRED
    return agent, found


def test_exact_record_of_an_absent_agent_is_deleted_once(reg):
    agent, found = removed(reg)
    other, kept = removed(reg, "other")
    reg._db.execute(
        "INSERT INTO lifecycle_resources (resource_key, resource_token, active, payload)"
        " VALUES ('unrelated', 'token', 1, '{}')"
    )
    reg._db.commit()
    assert reg.forget_cleanup(found) is True
    assert record(reg._db, agent) is None
    assert reg.cell_cleanups() == (kept,)
    assert tuple(
        reg._db.execute(
            "SELECT COUNT(*) FROM lifecycle_resources WHERE resource_key='unrelated'"
        ).fetchone()
    ) == (1,)
    assert reg.forget_cleanup(found) is False
    assert reg.cell_cleanups() == (kept,)


def test_newer_record_of_the_same_agent_stays(reg):
    agent, old = removed(reg)
    reg._clock = lambda: WRITTEN
    reg.create("worker", entity_token=agent.entity_token)
    assert reg.destroy("worker", cleanup_reason="moved")
    reg._clock = lambda: EXPIRED
    (new,) = reg.cell_cleanups()
    assert new.resource_token != old.resource_token
    assert new.recorded_at_ms == old.recorded_at_ms
    assert reg.forget_cleanup(old) is False
    assert reg.cell_cleanups() == (new,)
    assert reg.forget_cleanup(replace(new, resource_token=old.resource_token)) is False
    assert reg.cell_cleanups() == (new,)
    assert reg.forget_cleanup(new) is True


class Replaced:
    """The row gets a newer token right after ``forget_cleanup`` has read it."""

    def __init__(self, db):
        self.db = db

    def __getattr__(self, name):
        return getattr(self.db, name)

    def __enter__(self):
        return self.db.__enter__()

    def __exit__(self, *args):
        return self.db.__exit__(*args)

    def execute(self, sql, *args):
        found = self.db.execute(sql, *args)
        if not sql.startswith("SELECT * FROM lifecycle_resources"):
            return found
        row = found.fetchone()
        self.db.execute(
            "UPDATE lifecycle_resources SET resource_token='newer' WHERE resource_key=?",
            *args,
        )
        return SimpleNamespace(fetchone=lambda: row)


def test_record_replaced_after_the_read_stays(reg):
    agent, found = removed(reg)
    db = reg._db
    reg._db = Replaced(db)
    try:
        assert reg.forget_cleanup(found) is False
    finally:
        reg._db = db
    assert reg.cell_cleanups() == (replace(found, resource_token="newer"),)


@pytest.mark.parametrize("same", ["agent", "token"])
def test_record_of_a_registered_agent_stays(reg, same):
    agent, found = removed(reg)
    row = tuple(record(reg._db, agent))
    reg.create("worker", entity_token=agent.entity_token)
    assert record(reg._db, agent) is None
    if same == "token":
        reg._db.execute("UPDATE agents SET agent_id='a.other' WHERE actor='worker'")
    else:
        reg._db.execute("UPDATE agents SET entity_token='other' WHERE actor='worker'")
    reg._db.execute("INSERT INTO lifecycle_resources VALUES (?, ?, ?, ?)", row)
    reg._db.commit()
    assert reg.forget_cleanup(found) is False
    assert tuple(record(reg._db, agent)) == row
    reg._db.execute("DELETE FROM agents")
    reg._db.commit()
    assert reg.forget_cleanup(found) is True


@pytest.mark.parametrize("field", ["machine", "owner"])
def test_record_of_another_device_or_owner_stays(reg, field):
    agent, found = removed(reg)
    row = record(reg._db, agent)
    payload = json.loads(row["payload"]) | {field: "other"}
    reg._db.execute(
        "UPDATE lifecycle_resources SET payload=? WHERE resource_key=?",
        (json.dumps(payload), PREFIX + agent.agent_id),
    )
    reg._db.commit()
    (foreign,) = reg.cell_cleanups()
    assert getattr(foreign, field) == "other"
    assert reg.forget_cleanup(foreign) is False
    assert reg.forget_cleanup(found) is False
    assert record(reg._db, agent) is not None


def test_unusable_or_inactive_record_stays(reg):
    agent, found = removed(reg)
    reg._db.execute(
        "UPDATE lifecycle_resources SET active=0 WHERE resource_key=?",
        (PREFIX + agent.agent_id,),
    )
    reg._db.commit()
    (blank,) = reg.cell_cleanups()
    assert blank.reason == ""
    assert reg.forget_cleanup(blank) is False
    assert reg.forget_cleanup(found) is False
    assert record(reg._db, agent) is not None


def test_interrupted_deletion_leaves_the_record(tmp_path):
    reg = registry(tmp_path)
    agent, found = removed(reg)
    row = tuple(record(reg._db, agent))
    fault = Fault(reg._db, 4)
    reg._db = fault
    try:
        with pytest.raises(Interruption):
            reg.forget_cleanup(found)
    finally:
        reg.close()
    assert fault.sql[0] == "BEGIN IMMEDIATE"
    assert fault.sql[-1].startswith("DELETE FROM lifecycle_resources")
    reopened = registry(tmp_path)
    reopened._clock = lambda: EXPIRED
    try:
        assert tuple(record(reopened._db, agent)) == row
        assert reopened.forget_cleanup(found) is True
        assert reopened.cell_cleanups() == ()
    finally:
        reopened.close()
