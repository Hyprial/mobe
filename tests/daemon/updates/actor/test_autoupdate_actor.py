import json
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta

import pytest

import mobe.core.app.updates as updates
from mobe.core.app.autoupdate.actor import AutoUpdateAuthority
from mobe.kernel import ProcessFileLock, secure_private_directory
from tests.support.upgrade_channel import pin_install_kind, script_installation, script_receipt


@pytest.fixture(autouse=True)
def _script_install(monkeypatch):
    pin_install_kind(monkeypatch)
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("2.0"))
    monkeypatch.setattr(updates, "read_install_receipt", lambda: script_receipt("2.0"))


@pytest.fixture
def private_home(tmp_path):
    home = secure_private_directory(tmp_path / "home", create=True, mode=0o700)
    (home / "settings.json").write_text(json.dumps({"autoUpgrade": True}))
    return home


def test_stale_run_completion_cannot_release_new_active_update(
    tmp_path, private_home, actor_host, generation_scheduler
):
    entered, release = threading.Event(), threading.Event()
    calls = []
    completions = []

    def runner(command, **kwargs):
        calls.append(command)
        if len(calls) == 2:
            entered.set()
            assert release.wait(3)
        return subprocess.CompletedProcess(command, 0)

    actor = AutoUpdateAuthority(
        actor_host=actor_host,
        scheduler=generation_scheduler,
        state_dir=tmp_path / "state",
        mobe_home=private_home,
        runner=runner,
    )
    original = actor._effects._complete

    def complete(event):
        if event.operation_id.startswith("run:"):
            completions.append(event)
        return original(event)

    actor._effects._complete = complete
    try:
        actor.start()
        assert actor.trigger("first")
        _wait(
            lambda: actor.status()["lastExitCode"] == 0 and not actor.status()["active"]
        )
        assert actor.trigger("second")
        assert entered.wait(1)
        actor._cell.tell(completions[0])
        _wait(
            lambda: (
                actor._cell.snapshot().queued == 0
                and actor._cell.snapshot().in_flight == 0
            )
        )
        assert actor.status()["active"]
        assert not actor.trigger("third")
    finally:
        release.set()
        assert actor.stop(timeout=2)


def test_trigger_before_start_is_queued_without_running_child(
    tmp_path, private_home, actor_host, generation_scheduler
):
    calls = []
    actor = AutoUpdateAuthority(
        actor_host=actor_host,
        scheduler=generation_scheduler,
        state_dir=tmp_path / "state",
        mobe_home=private_home,
        runner=lambda command, **kwargs: (
            calls.append(command) or subprocess.CompletedProcess(command, 0)
        ),
    )
    try:
        assert actor.trigger("queued")
        _wait(
            lambda: (
                actor._cell.snapshot().queued == 0
                and actor._cell.snapshot().in_flight == 0
            )
        )
        assert calls == []
        actor.start()
        _wait(lambda: len(calls) == 1 and not actor.status()["active"])
    finally:
        assert actor.stop(timeout=2)


def _wait(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert predicate()


def test_developer_install_actor_does_not_spawn_or_write_update_artifacts(
    tmp_path, private_home, monkeypatch, actor_host, generation_scheduler
):
    pin_install_kind(monkeypatch, updates.INSTALL_KIND_INDEX)
    calls = []
    actor = AutoUpdateAuthority(
        actor_host=actor_host,
        scheduler=generation_scheduler,
        state_dir=tmp_path / "state",
        mobe_home=private_home,
        runner=lambda *args, **kwargs: calls.append(args),
    )
    try:
        actor.start()
        assert actor.trigger("test")
        _wait(lambda: actor.status()["lastSkipReason"] == "disabled")
        assert actor.status()["autoUpgradeEnabled"] is False
        assert calls == []
        assert not (tmp_path / "state").exists()
    finally:
        assert actor.stop(timeout=2)


def test_stalled_upgrade_does_not_block_status_or_admit_duplicate_run(
    tmp_path, private_home, actor_host, generation_scheduler
):
    entered, release = threading.Event(), threading.Event()

    def runner(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(args[0], 0)

    actor = AutoUpdateAuthority(
        actor_host=actor_host,
        scheduler=generation_scheduler,
        state_dir=tmp_path / "state",
        mobe_home=private_home,
        runner=runner,
    )
    try:
        actor.start()
        assert actor.trigger("test")
        assert entered.wait(1)
        assert actor.status()["active"]
        assert not actor.trigger("duplicate")
        assert actor._auto_upgrade_enabled(timeout=0.5) is True
        saved = actor.settings.configure({"enabled": False})
        assert saved["autoUpgradeEnabled"] is False
        assert actor._auto_upgrade_enabled(timeout=0.5) is False
        assert not actor.stop(timeout=0.01)
    finally:
        release.set()
        assert actor.stop(timeout=2)


def test_calendar_catches_clock_jump_without_repeated_runs(
    tmp_path, private_home, actor_host, generation_scheduler
):
    clock = [datetime(2026, 9, 27, 3, 16, 59)]
    calls = []
    actor = AutoUpdateAuthority(
        actor_host=actor_host,
        scheduler=generation_scheduler,
        state_dir=tmp_path / "state",
        mobe_home=private_home,
        now=lambda: clock[0],
        calendar_recheck_seconds=0.01,
        runner=lambda command, **kwargs: (
            calls.append(command) or subprocess.CompletedProcess(command, 0)
        ),
    )
    try:
        actor.start()
        _wait(lambda: actor.status()["nextRunAt"] is not None)
        clock[0] = datetime(2026, 9, 27, 3, 20)
        _wait(
            lambda: (
                actor.status()["lastTrigger"] == "schedule"
                and not actor.status()["active"]
            )
        )
        assert len(calls) == 1
    finally:
        assert actor.stop(timeout=2)


class _Calendar:
    def __init__(self):
        self.callback = None

    def schedule(self, key, generation, delay, callback):
        self.callback = lambda: callback(generation)

    def cancel(self, key):
        self.callback = None

    def fire(self):
        assert self.callback is not None
        self.callback()


class _ObservedUpdate(AutoUpdateAuthority):
    def __init__(self, **options):
        self.observed = threading.Condition()
        super().__init__(**options)

    def _receive(self, command):
        try:
            super()._receive(command)
        finally:
            with self.observed:
                self.observed.notify_all()

    def expect(self, predicate):
        with self.observed:
            assert self.observed.wait_for(lambda: predicate(self.status()), timeout=2), self.status()


def _runner(state, clock, outcomes, calls):
    from mobe.core.app.autoupdate import write_last_run

    def run(argv, *, env, **_kwargs):
        calls.append(env["MOBE_AUTOUPDATE_TRIGGER"])
        code = next(outcomes)
        record = {"ok": code is None, "at": clock[0].isoformat()}
        if code:
            record["code"] = code
        if run_id := env.get("MOBE_AUTOUPDATE_RUN_ID"):
            record["runId"] = run_id
        write_last_run(state, record)
        return subprocess.CompletedProcess(argv, int(code is not None))

    return run


def _start_update(actor_host, home, state, clock, runner):
    calendar = _Calendar()
    actor = _ObservedUpdate(
        actor_host=actor_host, scheduler=calendar, mobe_home=home,
        state_dir=state, now=lambda: clock[0], runner=runner,
    )
    actor.start()
    actor.expect(lambda status: status["autoUpgradeEnabled"] is not None)
    return actor, calendar


@pytest.mark.parametrize("damage", ["empty", "json", "list", "missing", "date", "extra", "unreadable", "lock", "directory"])
def test_unusable_retry_state_does_not_block_upgrade(tmp_path, private_home, actor_host, monkeypatch, damage):
    first = datetime(2026, 12, 22, 3, 17)
    clock = [first - timedelta(seconds=1)]
    state = tmp_path / "state"
    state.mkdir()
    schedule = state / "autoupdate-schedule.json"
    discarded = schedule.with_suffix(".invalid")
    discarded.write_text("older-record")
    attempt = {
        "runId": "fixture-run", "trigger": "schedule", "retryCount": 0,
        "startedAt": "2026-12-21T15:17:00", "finishedAt": "2026-12-21T15:18:00",
        "expiresAt": first.isoformat(),
    }
    data = {"revision": 9, "attempt": attempt}
    if damage == "missing":
        del attempt["finishedAt"]
    if damage == "date":
        attempt["startedAt"] = "invalid-date"
    if damage == "extra":
        data["extra"] = {"future": True}
        attempt["extra"] = [None]
    text = {"empty": "", "json": "{", "list": "[]"}.get(damage, json.dumps(data))
    schedule.write_text(text)
    if damage == "unreadable":
        read_text = type(schedule).read_text

        def deny_read(path, *args, **kwargs):
            if path == schedule:
                raise PermissionError("fixture read denied")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(type(schedule), "read_text", deny_read)
    if damage == "lock":
        (state / "autoupdate-schedule.lock").mkdir()
    if damage == "directory":
        shutil.rmtree(state)
        state.touch()
    calls = []

    def runner(argv, *, env, **_kwargs):
        calls.append(env["MOBE_AUTOUPDATE_TRIGGER"])
        if damage in {"unreadable", "lock", "directory"}:
            assert "MOBE_AUTOUPDATE_RUN_ID" not in env
        return subprocess.CompletedProcess(argv, 0)

    calendar = _Calendar()
    events = []
    actor = _ObservedUpdate(
        actor_host=actor_host, scheduler=calendar, mobe_home=private_home,
        state_dir=state, now=lambda: clock[0], runner=runner,
        logger=lambda level, event, **fields: events.append((level, event, fields)),
    )
    corrupt = damage in {"empty", "json", "list", "missing", "date"}
    try:
        if corrupt:
            assert actor.settings.configure({"enabled": False})["autoUpgradeEnabled"] is False
            assert discarded.read_text() == text
            assert actor.settings.configure({"enabled": True})["autoUpgradeEnabled"] is True
            schedule.write_text(text)
        actor.start()
        actor.expect(lambda status: status["autoUpgradeEnabled"] is True)
        invalid_events = [event for event in events if event[1] == "autoupdate.schedule.invalid"]
        assert invalid_events == ([("warning", "autoupdate.schedule.invalid", {})] * 2 if corrupt else [])
        assert actor.status()["nextRunAt"] == first.isoformat()
        clock[0] = first
        calendar.fire()
        actor.expect(lambda status: status["lastExitCode"] == 0)
        assert actor.trigger("manual")
        actor.expect(lambda status: status["lastTrigger"] == "manual" and not status["active"])
        assert actor.status()["nextRunAt"] == first.replace(hour=15).isoformat()
        assert actor.status()["retryAt"] is None
        assert calls == ["schedule", "manual"]
        if damage in {"extra", "unreadable", "lock"}:
            assert discarded.read_text() == "older-record"
        if damage == "extra":
            assert json.loads(schedule.read_text())["extra"] == data["extra"]
    finally:
        assert actor.stop(timeout=3)


@pytest.mark.parametrize("disable_while_busy", [False, True])
def test_busy_retry_journal_recovers_after_release(tmp_path, private_home, actor_host, disable_while_busy):
    first = datetime(2026, 12, 22, 3, 17)
    clock = [first - timedelta(seconds=1)]
    state = tmp_path / "state"
    calls = []
    runner = _runner(state, clock, iter(["UPGRADE_FAILED", None]), calls)
    actor, calendar = _start_update(actor_host, private_home, state, clock, runner)
    retry_at = first + timedelta(minutes=15)
    try:
        clock[0] = first
        calendar.fire()
        actor.expect(lambda status: status["retryAt"] == retry_at.isoformat())
        with ProcessFileLock(state / "autoupdate-schedule.lock") as lock:
            lock.acquire(0)
            if disable_while_busy:
                assert actor.settings.configure({"enabled": False})["autoUpgradeEnabled"] is False
                assert actor.settings.configure({"enabled": True})["autoUpgradeEnabled"] is True
            else:
                assert actor._auto_upgrade_enabled(timeout=5.0) is True
            assert actor.status()["retryAt"] is None
            assert not (state / "autoupdate-schedule.invalid").exists()
        calendar.fire()
        if disable_while_busy:
            actor.expect(lambda status: status["autoUpgradeEnabled"] is True)
            assert actor.status()["retryAt"] is None
            assert "retry" not in json.loads((state / "autoupdate-schedule.json").read_text())
        else:
            actor.expect(lambda status: status["retryAt"] == retry_at.isoformat())
            clock[0] = retry_at
            calendar.fire()
            actor.expect(lambda status: status["lastExitCode"] == 0)
            assert calls == ["schedule", "retry"]
    finally:
        assert actor.stop(timeout=3)


@pytest.mark.parametrize("disable", [False, True])
def test_schedule_retries_are_counted_across_daemon_restart(
    tmp_path, private_home, actor_host, disable,
):
    first = datetime(2026, 12, 22, 3, 17)
    clock = [first - timedelta(seconds=1)]
    state = tmp_path / "state"
    calls = []
    outcomes = iter(["UPGRADE_CHECK_FAILED", "UPGRADE_FAILED", "UPGRADE_FAILED"])
    runner = _runner(state, clock, outcomes, calls)
    actor, calendar = _start_update(actor_host, private_home, state, clock, runner)
    try:
        clock[0] = first
        calendar.fire()
        retry1 = first + timedelta(minutes=15)
        actor.expect(lambda status: status["retryAt"] == retry1.isoformat())
        assert actor.status()["nextRunAt"] == retry1.isoformat()
        if disable:
            actor.settings.configure({"enabled": False})
            assert actor._auto_upgrade_enabled() is False
            assert actor.status()["retryAt"] is None
            actor.settings.configure({"enabled": True})
    finally:
        assert actor.stop(timeout=2)

    actor, calendar = _start_update(actor_host, private_home, state, clock, runner)
    try:
        if disable:
            assert actor.status()["retryAt"] is None
            clock[0] = retry1
            calendar.fire()
            assert actor._auto_upgrade_enabled() is True
            assert not actor.status()["active"]
            assert calls == ["schedule"]
            return
        assert actor.status()["retryAt"] == retry1.isoformat()
        clock[0] = retry1
        calendar.fire()
        retry2 = first + timedelta(hours=1)
        actor.expect(lambda status: status["retryAt"] == retry2.isoformat())
        assert actor.stop(timeout=2)
        actor, calendar = _start_update(actor_host, private_home, state, clock, runner)
        assert actor.status()["retryAt"] == retry2.isoformat()
        clock[0] = retry2
        calendar.fire()
        actor.expect(lambda status: status["lastTriggeredAt"] == retry2.isoformat() and not status["active"])
        assert actor.status()["retryAt"] is None
        assert actor.status()["nextRunAt"] == first.replace(hour=15).isoformat()
        assert calls == ["schedule", "retry", "retry"]
    finally:
        assert actor.stop(timeout=2)


@pytest.mark.parametrize("trigger,code", [("manual", "UPGRADE_FAILED"), ("schedule", "UPGRADE_REPORT_FAILED")])
def test_other_triggers_and_codes_do_not_schedule_a_retry(tmp_path, private_home, actor_host, trigger, code):
    when = datetime(2026, 12, 22, 3, 17)
    clock = [when - timedelta(seconds=1)]
    state = tmp_path / "state"
    runner = _runner(state, clock, iter([code]), [])
    actor, calendar = _start_update(actor_host, private_home, state, clock, runner)
    try:
        clock[0] = when
        if trigger == "schedule":
            calendar.fire()
        else:
            assert actor.trigger(trigger)
        actor.expect(lambda status: status["lastExitCode"] == 1)
        assert actor.status()["retryAt"] is None
    finally:
        assert actor.stop(timeout=2)


@pytest.mark.parametrize("recorded", [False, True])
def test_new_daemon_recovers_a_run_at_the_result_write_boundary(tmp_path, private_home, actor_host, monkeypatch, recorded):
    from mobe.core.app.autoupdate import write_last_run
    first = datetime(2026, 12, 22, 3, 17)
    clock = [first - timedelta(seconds=1)]
    state = tmp_path / "state"
    entered, release = threading.Event(), threading.Event()
    run_id = None

    def stall(command, *, env, **kwargs):
        nonlocal run_id
        run_id = env["MOBE_AUTOUPDATE_RUN_ID"]
        if recorded:
            write_last_run(state, {"ok": True, "at": first.isoformat(), "runId": run_id})
        entered.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(command, 0 if recorded else 1)

    actor, calendar = _start_update(actor_host, private_home, state, clock, stall)
    crash_snapshot = tmp_path / "restarted-state"
    try:
        clock[0] = first
        calendar.fire()
        assert entered.wait(1)
        shutil.copytree(state, crash_snapshot)
    finally:
        release.set()
        assert actor.stop(timeout=2)

    calls = []
    retry_at = first + timedelta(minutes=15)
    runner = _runner(crash_snapshot, clock, iter([None]), calls)
    actor, calendar = _start_update(actor_host, private_home, crash_snapshot, clock, runner)
    try:
        if recorded:
            assert actor.status()["lastRun"]["ok"] is True
            assert actor.status()["retryAt"] is None
            return
        assert actor.status()["lastRun"]["code"] == "UPGRADE_INTERRUPTED"
        assert actor.status()["retryAt"] == retry_at.isoformat()
        assert run_id is not None
        with monkeypatch.context() as patch:
            patch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
            patch.setenv("MOBE_AUTOUPDATE_RUN_ID", run_id)
            with pytest.raises(RuntimeError, match="finished run"):
                write_last_run(crash_snapshot, {"ok": True, "at": first.isoformat()})
        clock[0] = retry_at
        calendar.fire()
        actor.expect(lambda status: status["lastExitCode"] == 0)
        assert actor.status()["lastRun"]["ok"] is True
        assert actor.status()["retryAt"] is None
        assert calls == ["retry"]
    finally:
        assert actor.stop(timeout=2)


def test_earlier_daily_slot_supersedes_retry(tmp_path, private_home, actor_host):
    morning = datetime(2026, 12, 22, 3, 17)
    afternoon = morning.replace(hour=15)
    clock = [morning - timedelta(seconds=1)]
    state = tmp_path / "state"
    calls = []
    run = _runner(state, clock, iter(["UPGRADE_FAILED", None]), calls)

    def finish_near_afternoon(*args, **kwargs):
        if not calls:
            clock[0] = afternoon - timedelta(minutes=7)
        return run(*args, **kwargs)

    actor, calendar = _start_update(actor_host, private_home, state, clock, finish_near_afternoon)
    try:
        clock[0] = morning
        calendar.fire()
        actor.expect(lambda status: status["lastExitCode"] == 1)
        assert actor.status()["retryAt"] is None
        assert actor.status()["nextRunAt"] == afternoon.isoformat()
        clock[0] = afternoon
        calendar.fire()
        actor.expect(lambda status: status["lastExitCode"] == 0)
        assert calls == ["schedule", "schedule"]
    finally:
        assert actor.stop(timeout=2)


def test_actor_startup_prunes_staging_once_even_when_autoupgrade_disabled(
    tmp_path, private_home, monkeypatch, actor_host
):
    (private_home / "settings.json").write_text(json.dumps({"autoUpgrade": False}))
    tools = tmp_path / "tools"
    prefix = tools / "mobe"
    prefix.mkdir(parents=True)
    leftover = tools / ".mobe-upgrade-startup01"
    (leftover / "previous" / "Scripts").mkdir(parents=True)
    (leftover / "previous" / "Scripts" / "python.exe").write_bytes(b"exe")
    monkeypatch.setattr("sys.prefix", str(prefix))

    prune_calls = []
    real_prune = updates.staging.prune_current_installation_staging

    def tracked_prune():
        prune_calls.append(1)
        real_prune()

    monkeypatch.setattr(updates.staging, "prune_current_installation_staging", tracked_prune)
    clock = [datetime(2026, 12, 22, 10, 0)]
    actor, calendar = _start_update(
        actor_host, private_home, tmp_path / "state", clock,
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0),
    )
    try:
        actor.expect(lambda status: status["autoUpgradeEnabled"] is False)
        assert not leftover.exists()
        assert len(prune_calls) == 1

        later = tools / ".mobe-upgrade-after-startup"
        (later / "previous" / "Scripts").mkdir(parents=True)
        (later / "previous" / "Scripts" / "python.exe").write_bytes(b"exe")
        clock[0] = clock[0] + timedelta(seconds=31)
        calendar.fire()
        actor.expect(lambda status: status["autoUpgradeEnabled"] is False)
        assert len(prune_calls) == 1
        assert later.is_dir()
    finally:
        assert actor.stop(timeout=2)


def test_actor_startup_survives_staging_prune_failure(
    tmp_path, private_home, monkeypatch, actor_host
):
    monkeypatch.setattr(
        updates.staging,
        "prune_current_installation_staging",
        lambda: (_ for _ in ()).throw(OSError("prune failed")),
    )
    clock = [datetime(2026, 12, 22, 10, 0)]
    actor, _calendar = _start_update(
        actor_host, private_home, tmp_path / "state", clock,
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0),
    )
    try:
        actor.expect(lambda status: status["autoUpgradeEnabled"] is True)
        assert actor.status()["running"] is True
    finally:
        assert actor.stop(timeout=2)
