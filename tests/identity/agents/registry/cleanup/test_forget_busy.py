"""The deletion decides the age itself, never waits, and loses to a registration.

A second thread holds the registry lock, or a second connection holds the write lock
of the database as an offline command of another process would. The races run
registration and deletion of one Agent on two real threads, in both orders and at once.
"""

import sqlite3
import threading
import time
from contextlib import contextmanager

import pytest

from tests.identity.agents.registry.cleanup.test_forget import (
    EXPIRED,
    WRITTEN,
    removed,
)
from tests.identity.agents.registry.cleanup.test_forget import reg as reg
from tests.identity.agents.registry.cleanup.test_records import PREFIX, record

ROUNDS = 40
PROMPT = 2.0


@contextmanager
def lock_held(reg):
    """Another thread owns the registry lock inside the block."""
    held, release = threading.Event(), threading.Event()

    def hold():
        with reg._lock:
            held.set()
            release.wait(60)

    thread = threading.Thread(target=hold)
    thread.start()
    assert held.wait(10)
    try:
        yield
    finally:
        release.set()
        thread.join()


@contextmanager
def write_held(reg):
    """Another connection owns the write lock of the database inside the block."""
    file = reg._db.execute("PRAGMA database_list").fetchone()["file"]
    other = sqlite3.connect(file)
    try:
        other.execute("BEGIN IMMEDIATE")
        yield
        other.rollback()
    finally:
        other.close()


def timeout(reg):
    return reg._db.execute("PRAGMA busy_timeout").fetchone()[0]


@pytest.mark.parametrize("early", [1, 0])
def test_age_is_decided_inside_the_transaction_with_the_registry_clock(reg, early):
    agent, found = removed(reg)
    asked = []

    def clock():
        asked.append(reg._db.in_transaction)
        return EXPIRED - early

    reg._clock = clock
    assert found.expired(EXPIRED) and not found.expired(EXPIRED - 1)
    assert reg.forget_cleanup(found) is (not early)
    assert asked == [True]
    assert (record(reg._db, agent) is None) is (not early)


@pytest.mark.parametrize("stored", [0, -1, 10 * EXPIRED + 1, None, "123456", 1.5])
def test_time_that_cannot_be_trusted_never_expires(reg, stored):
    agent, found = removed(reg)
    row = record(reg._db, agent)
    payload = row["payload"].replace(
        f'"recordedAtMs": {WRITTEN}',
        '"recordedAtMs": '
        + ("null" if stored is None else repr(stored).replace("'", '"')),
    )
    assert payload != row["payload"]
    reg._db.execute(
        "UPDATE lifecycle_resources SET payload=? WHERE resource_key=?",
        (payload, PREFIX + agent.agent_id),
    )
    reg._db.commit()
    (changed,) = reg.cell_cleanups()
    reg._clock = lambda: 10 * EXPIRED
    assert not changed.expired(10 * EXPIRED)
    assert reg.forget_cleanup(changed) is False
    assert reg.forget_cleanup(found) is False
    assert record(reg._db, agent)["payload"] == payload


def test_busy_registry_lock_is_a_miss_and_the_next_call_deletes(reg):
    agent, found = removed(reg)
    with lock_held(reg):
        started = time.monotonic()
        assert reg.forget_cleanup(found) is False
        assert reg.cleanup_current(found, wait=False) is None
        assert reg.cell_cleanups(wait=False) is None
        assert time.monotonic() - started < PROMPT
    assert record(reg._db, agent) is not None
    assert reg.cleanup_current(found, wait=False) is True
    assert reg.cell_cleanups(wait=False) == reg.cell_cleanups() == (found,)
    assert reg.forget_cleanup(found) is True
    assert record(reg._db, agent) is None


def test_ordinary_check_still_waits_for_the_registry_lock(reg):
    agent, found = removed(reg)
    answers = []
    with lock_held(reg):
        thread = threading.Thread(
            target=lambda: answers.append(reg.cleanup_current(found))
        )
        thread.start()
        thread.join(0.3)
        assert thread.is_alive() and not answers
    thread.join(10)
    assert answers == [True]


def test_write_of_another_connection_is_a_miss_and_the_next_call_deletes(reg):
    agent, found = removed(reg)
    assert timeout(reg) == 5000
    with write_held(reg):
        started = time.monotonic()
        assert reg.forget_cleanup(found) is False
        assert time.monotonic() - started < PROMPT
        assert timeout(reg) == 5000 and not reg._db.in_transaction
        assert reg.cleanup_current(found, wait=False) is True
    assert record(reg._db, agent) is not None
    assert reg.forget_cleanup(found) is True
    assert record(reg._db, agent) is None
    assert timeout(reg) == 5000


def test_other_database_errors_are_not_taken_for_busy(reg):
    agent, found = removed(reg)
    reg._db.execute("BEGIN")
    try:
        with pytest.raises(sqlite3.OperationalError, match="within a transaction"):
            reg.forget_cleanup(found)
    finally:
        reg._db.rollback()
    assert timeout(reg) == 5000
    assert reg._lock.acquire(blocking=False)
    reg._lock.release()
    assert record(reg._db, agent) is not None


def race(first, register, forget):
    """Run both on their own threads: one after the other, or released together."""
    done = {"register": threading.Event(), "forget": threading.Event()}
    start = threading.Barrier(2)
    result, errors = {}, []

    def run(name, call, other):
        try:
            if first == "together":
                start.wait(10)
            elif first != name:
                assert done[other].wait(10)
            result[name] = call()
        except BaseException as error:  # noqa: BLE001 - reported by the test thread
            errors.append(error)
        finally:
            done[name].set()

    threads = [
        threading.Thread(target=run, args=("register", register, "forget")),
        threading.Thread(target=run, args=("forget", forget, "register")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors and len(result) == 2, errors
    return result


@pytest.mark.parametrize("first", ["register", "forget", "together"])
def test_registration_against_deletion_keeps_the_agent(reg, first):
    forgot = []
    for number in range(ROUNDS):
        name = f"worker{number}"
        agent, found = removed(reg, name)
        result = race(
            first,
            lambda: reg.create(name, entity_token=agent.entity_token),
            lambda: reg.forget_cleanup(found),
        )
        forgot.append(result["forget"])
        assert result["register"].agent_id == agent.agent_id
        assert reg.get_by_agent_id(agent.agent_id) == result["register"]
        assert reg.require(name).entity_token == agent.entity_token
        assert record(reg._db, agent) is None
        assert reg.forget_cleanup(found) is False
        assert not reg._db.in_transaction and timeout(reg) == 5000
    assert len(reg.list()) == ROUNDS and reg.cell_cleanups() == ()
    if first != "together":
        assert forgot == [first == "forget"] * ROUNDS


@pytest.mark.parametrize("first", ["register", "forget", "together"])
def test_deletion_never_takes_the_record_of_a_later_removal(reg, first):
    for number in range(ROUNDS):
        name = f"worker{number}"
        agent, found = removed(reg, name)

        def back_and_gone():
            reg.create(name, entity_token=agent.entity_token)
            return reg.destroy(name, cleanup_reason="moved")

        result = race(first, back_and_gone, lambda: reg.forget_cleanup(found))
        assert result["register"]
        (newer,) = (r for r in reg.cell_cleanups() if r.agent_id == agent.agent_id)
        assert newer.resource_token != found.resource_token
        assert newer.reason == "moved" and newer.recorded_at_ms == EXPIRED
        assert reg.forget_cleanup(found) is False
        assert reg.cleanup_current(newer) is True
    assert len(reg.cell_cleanups()) == ROUNDS and not reg.list()
