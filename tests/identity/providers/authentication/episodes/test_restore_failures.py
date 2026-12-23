"""Restore and terminal notice failure scenarios."""

import threading
import time
from types import SimpleNamespace

import pytest
from mobe.core.engine import AdmissionResult
from mobe.core.edge.adapters.provider.provider_auth.actor._base import RetryProviderCapability
from mobe.core.edge.adapters.provider.provider_auth.coordinator._base import (
    REASON_PROVIDER_AUTH_INVALID,
)
from mobe.core.edge.adapters.provider.provider_auth.helper import DeviceCodeAnnouncement, HelperOutcome

from .support import _authority, _fail, _mark_provider, _wait


@pytest.mark.parametrize("trigger", ["restore", "turn"])
@pytest.mark.parametrize("failure_mode", ["once", "always"])
def test_mark_write_failure_retries_without_stopping_login(tmp_path, failure_mode, trigger):
    started = []
    retry_seen = threading.Event()
    recovered_write = threading.Event()
    retry_delays = []

    def runner(provider, _announce, **kwargs):
        started.append(provider)
        return HelperOutcome.STOPPED

    def log(event, **fields):
        if event in (
            "provider.auth.capability.mark.failed",
            "provider.auth.capability.mark.retry",
        ) and fields["provider"] == "kimi-coding":
            retry_delays.append(fields.get("retryInSeconds"))

    actor = _authority(tmp_path, runner, logger=log, notification_retry_seconds=0.02)
    expected = ["kimi-coding"]
    if trigger == "restore":
        _mark_provider(actor, "kimi-coding", "kimi-for-coding")
        _mark_provider(actor, "openai-codex", "gpt")
        expected.append("openai-codex")
    original_set = actor._core._store.set
    failures = 0

    def failing_set(owner_key, capability):
        if capability.provider != "kimi-coding" or capability.status != "unavailable":
            return original_set(owner_key, capability)
        nonlocal failures
        if failure_mode == "always" or failures == 0:
            failures += 1
            if failures >= 3:
                retry_seen.set()
            raise OSError("capability cache unavailable")
        original_set(owner_key, capability)
        recovered_write.set()

    actor._core._store.set = failing_set
    try:
        admission = actor.resume_after_restore() if trigger == "restore" else _fail(actor)
        assert admission is AdmissionResult.ACCEPTED
        _wait(lambda: len(started) >= len(expected), timeout=10)
        if failure_mode == "always":
            assert retry_seen.wait(10), f"unavailable write failures: {failures}"
            _wait(lambda: len(retry_delays) >= 3, timeout=10)
            assert retry_delays[:3] == [0.02, 0.04, 0.08]
        else:
            assert recovered_write.wait(10), "no successful unavailable write retry"
        assert sorted(started) == expected
    finally:
        assert actor.close(10)


def test_restore_error_retries_failed_provider_after_later_providers(tmp_path):
    calls = []
    failed_once = threading.Event()

    def runner(provider, _announce, **kwargs):
        calls.append(provider)
        return HelperOutcome.OK

    actor = _authority(
        tmp_path,
        runner,
        lambda *args, **kwargs: SimpleNamespace(delivered=True),
        notification_retry_seconds=0.01,
    )
    for provider, model in (
        ("deepseek", "deepseek-flash"),
        ("kimi-coding", "k3"),
        ("openai-codex", "gpt-6-astra"),
    ):
        _mark_provider(actor, provider, model)
    original_live = actor._core._credential_live

    def failing_live(provider, **kwargs):
        if provider == "deepseek" and not failed_once.is_set():
            failed_once.set()
            raise OSError("temporary auth probe failure")
        return original_live(provider, **kwargs)

    actor._core._credential_live = failing_live
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: set(calls) == {"deepseek", "kimi-coding", "openai-codex"}, timeout=10)
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        assert actor._core._providers_marked(REASON_PROVIDER_AUTH_INVALID) == []
    finally:
        assert actor.close(2)


def test_unreadable_restore_list_retries_when_readable(tmp_path):
    started = threading.Event()
    actor = _authority(
        tmp_path,
        lambda provider, _announce, **kwargs: (
            started.set() or HelperOutcome.STOPPED
        ),
        notification_retry_seconds=0.01,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    original_list = actor._core._store.list
    reads = 0

    def unreadable_once(owner_key):
        nonlocal reads
        reads += 1
        if reads == 1:
            raise OSError("capability cache temporarily unreadable")
        return original_list(owner_key)

    actor._core._store.list = unreadable_once
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        assert started.wait(10)
    finally:
        assert actor.close(2)


def test_recovery_notice_releases_credit_before_mark_retry(tmp_path):
    recovered = []
    clear_failed = threading.Event()

    def notify(_text, *, idempotency_key):
        if ":recovered:" in idempotency_key:
            recovered.append(idempotency_key)
        return SimpleNamespace(delivered=True)

    actor = _authority(
        tmp_path,
        lambda provider, _announce, **kwargs: HelperOutcome.OK,
        notify,
        notification_retry_seconds=0.01,
    )
    original_set = actor._core._store.set

    def fail_clear_once(owner_key, capability):
        if capability.status == "available" and not clear_failed.is_set():
            clear_failed.set()
            raise OSError("capability cache temporarily read-only")
        return original_set(owner_key, capability)

    actor._core._store.set = fail_clear_once
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _wait(lambda: len(recovered) == 1, timeout=10)
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        _wait(
            lambda: actor._core._providers_marked(REASON_PROVIDER_AUTH_INVALID) == [],
            timeout=10,
        )
        assert len(recovered) == 1
    finally:
        assert actor.close(2)


def test_close_finishes_with_restore_error_retry_pending(tmp_path):
    actor = _authority(tmp_path, lambda *args, **kwargs: HelperOutcome.STOPPED)
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    actor._core._credential_live = lambda *args, **kwargs: (_ for _ in ()).throw(
        OSError("temporary auth probe failure")
    )
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["retryScheduled"] == 1)
        assert actor.close(2)
    finally:
        actor.close(2)


def test_forty_superseded_terminal_notices_release_all_business_credit(tmp_path):
    failure_notices = []

    def notify(_text, *, idempotency_key):
        if ":failed:" in idempotency_key:
            failure_notices.append(idempotency_key)
            return SimpleNamespace(delivered=len(failure_notices) > 40)
        return SimpleNamespace(delivered=True)

    actor = _authority(
        tmp_path,
        lambda provider, _announce, **kwargs: HelperOutcome.FAILED,
        notify,
        notification_retry_seconds=60.0,
    )
    try:
        assert _fail(actor, "worker-0") is AdmissionResult.ACCEPTED
        _wait(lambda: len(failure_notices) == 1, timeout=10)
        _wait(lambda: actor.status()["notificationAttempts"] == 0, timeout=10)
        for index in range(1, 41):
            episode = actor._core._episodes["kimi-coding"]
            episode.closing_sent = True
            episode.failure_alert_pending = False
            assert _fail(actor, f"worker-{index}") is AdmissionResult.ACCEPTED
            _wait(lambda: len(failure_notices) >= index + 1, timeout=10)
            _wait(lambda: actor.status()["notificationAttempts"] == 0, timeout=10)
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        assert actor.status()["businessCredits"] == 0
    finally:
        assert actor.close(2)


def test_superseded_terminal_notice_releases_restore_capacity(tmp_path):
    second_started = threading.Event()
    first_recovered = threading.Event()
    failed_notice = threading.Event()
    calls = {"kimi-coding": 0}

    def runner(provider, _announce, **kwargs):
        if provider == "openai-codex":
            second_started.set()
        if provider == "kimi-coding":
            calls[provider] += 1
            if calls[provider] == 2:
                return HelperOutcome.FAILED
        return HelperOutcome.OK

    def notify(text, *, idempotency_key):
        if ":recovered:" in idempotency_key and "kimi-coding" in text:
            first_recovered.set()
            return SimpleNamespace(delivered=failed_notice.is_set())
        if ":failed:" in idempotency_key:
            failed_notice.set()
        return SimpleNamespace(delivered=True)

    actor = _authority(
        tmp_path,
        runner,
        notify,
        helper_capacity=1,
        notification_retry_seconds=0.01,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    _mark_provider(actor, "openai-codex", "gpt-6-astra")
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        assert first_recovered.wait(2)
        _wait(lambda: actor.status()["notificationAttempts"] == 0, timeout=2)
        assert _fail(actor, "retry") is AdmissionResult.ACCEPTED
        assert failed_notice.wait(2)
        assert second_started.wait(10)
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
    finally:
        assert actor.close(2)


def test_restore_retry_uses_earlier_wakeup_after_capacity_frees(tmp_path):
    started = []
    gate = threading.Event()

    def runner(provider, _announce, **kwargs):
        started.append(provider)
        if provider == "kimi-coding":
            gate.wait(10)
        return HelperOutcome.OK

    actor = _authority(
        tmp_path,
        runner,
        lambda *args, **kwargs: SimpleNamespace(delivered=True),
        notification_retry_seconds=1.0,
        helper_capacity=1,
        observation_capacity=1,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    _mark_provider(actor, "openai-codex", "gpt-6-astra")
    real_marked = actor._core._providers_marked
    actor._core._providers_marked = lambda reason: [
        "aaa", *real_marked(reason)
    ]
    real_live = actor._core._credential_live
    actor._core._credential_live = lambda provider, **kwargs: (
        (_ for _ in ()).throw(OSError("temporary probe failure"))
        if provider == "aaa"
        else real_live(provider, **kwargs)
    )
    actor._core._restore_error_attempts["aaa"] = 5
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: started == ["kimi-coding"], timeout=2)
        gate.set()
        _wait(lambda: "openai-codex" in started, timeout=7.5)
    finally:
        gate.set()
        assert actor.close(2)


@pytest.mark.parametrize("old_status", ["available", "unavailable"])
def test_queued_mark_retry_cannot_undo_newer_failure_or_recovery(tmp_path, old_status):
    gate = threading.Event()
    calls = []
    writes = []

    def runner(provider, _announce, **kwargs):
        calls.append(provider)
        if old_status == "unavailable":
            gate.wait(10)
        return HelperOutcome.OK if len(calls) == 1 else HelperOutcome.FAILED

    actor = _authority(
        tmp_path,
        runner,
        lambda *args, **kwargs: SimpleNamespace(delivered=True),
        notification_retry_seconds=60.0,
    )
    core = actor._core
    write = core._store.set
    failing = True

    def fail_write(owner_key, capability):
        writes.append(capability.status)
        if failing and capability.status == old_status:
            raise OSError("disk full")
        return write(owner_key, capability)

    core._store.set = fail_write
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["retryScheduled"] == 1, timeout=10)
        wish = core._mark_wishes["kimi-coding"]
        failing = False
        if old_status == "available":
            _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
            assert _fail(actor, "second") is AdmissionResult.ACCEPTED
        else:
            gate.set()
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        assert actor.status()["retryScheduled"] == 0
        count = len(writes)
        completed = actor.status()["completed"]
        assert actor._admit(RetryProviderCapability(wish), internal=True) is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["completed"] > completed, timeout=10)
        assert len(writes) == count
        expected = ["kimi-coding"] if old_status == "available" else []
        assert core._providers_marked(REASON_PROVIDER_AUTH_INVALID) == expected
    finally:
        gate.set()
        assert actor.close(10)


def test_restore_probe_failure_does_not_restart_an_inflight_login(tmp_path):
    gate = threading.Event()
    started = []

    def runner(provider, _announce, **kwargs):
        started.append(provider)
        gate.wait(10)
        return HelperOutcome.STOPPED

    actor = _authority(tmp_path, runner, notification_retry_seconds=0.01)
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _wait(lambda: started == ["kimi-coding"], timeout=2)
        episode = actor._core._episodes["kimi-coding"]
        probes = []

        def live(provider):
            probes.append(provider)
            if len(probes) == 1:
                raise AttributeError("auth.json is a list")
            return False

        actor._core._credential_live = live
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: len(probes) >= 2 and not actor.status()["restorePending"], timeout=10)
        assert started == ["kimi-coding"]
        assert episode.inflight and episode.round == 1
    finally:
        gate.set()
        assert actor.close(2)


def test_mark_clear_retry_uses_backoff(tmp_path):
    actor = _authority(
        tmp_path,
        lambda *args, **kwargs: HelperOutcome.OK,
        lambda *args, **kwargs: SimpleNamespace(delivered=True),
        notification_retry_seconds=0.2,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    attempts = []

    def clear(_provider):
        attempts.append(time.monotonic())
        raise OSError("disk full")

    actor._core._clear_marks = clear
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: len(attempts) >= 4, timeout=10)
        gaps = [b - a for a, b in zip(attempts, attempts[1:4])]
        assert all(actual >= expected for actual, expected in zip(gaps, (0.2, 0.4, 0.8)))
    finally:
        assert actor.close(2)


def test_restore_failed_provider_is_dropped_when_its_mark_disappears(tmp_path):
    started = threading.Event()
    actor = _authority(
        tmp_path,
        lambda *args, **kwargs: (started.set() or HelperOutcome.STOPPED),
        notification_retry_seconds=60.0,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    core = actor._core
    core._credential_live = lambda *args, **kwargs: (_ for _ in ()).throw(
        OSError("temporary probe failure")
    )
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["retryScheduled"] == 1, timeout=10)
        assert core._restore_errors == {"kimi-coding": "temporary probe failure"}
        assert core._restore_error_attempts == {"kimi-coding": 1}
        core._clear_marks("kimi-coding")
        actor._cancel_retry("restore", actor._restore_token)
        actor._schedule_retry("restore", actor._restore_token, delay=0)
        _wait(lambda: not actor.status()["restorePending"], timeout=10)
        assert not started.is_set()
        assert not core._restore_failed
        assert (core._restore_errors, core._restore_error_attempts) == ({}, {})
    finally:
        assert actor.close(10)


def test_restore_and_mark_error_state_resets_after_success(tmp_path):
    logs = []
    actor = _authority(
        tmp_path,
        lambda *args, **kwargs: HelperOutcome.STOPPED,
        logger=lambda *args, **kwargs: logs.append((args, kwargs)),
        notification_retry_seconds=0.01,
    )
    original_set = actor._core._store.set
    failed = [True]

    def set_once(owner_key, capability):
        if failed[0] and capability.status == "unavailable":
            failed[0] = False
            raise OSError("mark unavailable failed")
        return original_set(owner_key, capability)

    actor._core._store.set = set_once
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _wait(
            lambda: actor._core._mark_errors.get("kimi-coding")
            == "mark unavailable failed",
            timeout=3,
        )
        actor._core._mark_unavailable_safely(
            "kimi-coding", REASON_PROVIDER_AUTH_INVALID
        )
        assert "kimi-coding" not in actor._core._mark_errors

        original_marked = actor._core._providers_marked
        unreadable = [True]

        def marked(reason):
            if unreadable[0]:
                unreadable[0] = False
                raise OSError("capability list unavailable")
            return original_marked(reason)

        actor._core._providers_marked = marked
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["retryScheduled"] == 1, timeout=2)
        _wait(
            lambda: "capability-list" not in actor._core._restore_error_attempts,
            timeout=3,
        )
    finally:
        assert actor.close(2)


@pytest.mark.parametrize("slow_provider", ["kimi-coding", "openai-codex"])
def test_restore_retry_keeps_the_shortest_requested_delay(tmp_path, slow_provider):
    scheduled = []
    actor = _authority(
        tmp_path,
        lambda *args, **kwargs: HelperOutcome.STOPPED,
        notification_retry_seconds=0.2,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    _mark_provider(actor, "openai-codex", "gpt")
    actor._core._restore_error_attempts[slow_provider] = 9
    schedule_retry = actor._schedule_retry

    def fail_probe(provider):
        raise OSError(f"probe failed: {provider}")

    def record_retry(kind, key, *, delay=None):
        schedule_retry(kind, key, delay=delay)
        if kind == "restore":
            scheduled.append(delay)

    actor._core._credential_live = fail_probe
    actor._schedule_retry = record_retry
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: bool(scheduled), timeout=10)
        assert scheduled[0] == 0.2
    finally:
        assert actor.close(10)


@pytest.mark.parametrize("fault", ["new_before_credit", "new_after_credit", "restart", "older_credit"])
def test_restore_failure_rolls_back_only_its_own_claim(tmp_path, fault):
    provider = "kimi-coding"
    calls = []
    code_entered = threading.Event()
    release_code = threading.Event()

    def runner(provider, announce, **kwargs):
        calls.append(provider)
        if len(calls) == 1:
            if fault == "restart":
                return HelperOutcome.FAILED
            if fault == "older_credit":
                announce(DeviceCodeAnnouncement("TEST", "https://auth.example.test/device", 1, 60))
                assert code_entered.wait(10)
                return HelperOutcome.STOPPED
        return HelperOutcome.OK

    def notify(_text, *, idempotency_key):
        if ":code:" in idempotency_key:
            code_entered.set()
            assert release_code.wait(10)
        return SimpleNamespace(delivered=True)

    actor = _authority(
        tmp_path, runner, notify, helper_capacity=1, notification_retry_seconds=60.0,
    )
    core = actor._core
    old_episode = None
    old_credits = {}
    try:
        if fault in {"restart", "older_credit"}:
            assert _fail(actor) is AdmissionResult.ACCEPTED
            if fault == "older_credit":
                assert code_entered.wait(10)
            _wait(
                lambda: calls and actor.status()["helpers"] == 0
                and actor.status()["decisionPending"] == 0,
                timeout=10,
            )
            if fault == "restart":
                _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
            old_episode = core._episodes[provider]
            old_credits = actor._episode_credits.copy()
            assert len(old_credits) == (1 if fault == "older_credit" else 0)
        else:
            _mark_provider(actor, provider, "kimi-for-coding")
        _mark_provider(actor, "openai-codex", "gpt")
        claim_credit = actor._claim_episode_credit
        start_helper = actor._start_helper
        new_episode = core._new_episode

        def fail_claim(episode_key, episode_id):
            if episode_key == provider:
                raise OSError("creation failed before taking credit")
            return claim_credit(episode_key, episode_id)

        def fail_created(target, *args, **kwargs):
            episode = new_episode(target, *args, **kwargs)
            if target == provider:
                raise OSError("creation failed after taking credit")
            return episode

        if fault == "new_before_credit":
            actor._claim_episode_credit = fail_claim
        elif fault == "new_after_credit":
            core._new_episode = fail_created
        else:
            def fail_first_provider(episode, **kwargs):
                if episode.provider == provider:
                    raise OSError("spawn failed before admission")
                return start_helper(episode, **kwargs)

            actor._start_helper = fail_first_provider
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(
            lambda: actor.status()["retryScheduled"] == 1 or actor.status()["failed"] > 0,
            timeout=10,
        )
        actual = core._episodes.get(provider)
        assert (actual.round if actual else None) == (1 if old_episode else None)
        assert actual is old_episode
        _wait(lambda: actor._episode_credits == old_credits, timeout=10)
        assert "openai-codex" in calls
        assert actor.status()["restorePending"] and actor.status()["retryScheduled"] == 1
        actor._claim_episode_credit = claim_credit
        actor._start_helper = start_helper
        core._new_episode = new_episode
        token = actor._restore_token
        actor._cancel_retry("restore", token)
        actor._schedule_retry("restore", token, delay=0)
        _wait(lambda: not actor.status()["restorePending"], timeout=10)
        release_code.set()
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        assert calls.count(provider) == (2 if old_episode else 1)
        assert calls.count("openai-codex") == 1
    finally:
        release_code.set()
        assert actor.close(10)


@pytest.mark.parametrize("outcome", [HelperOutcome.STOPPED, HelperOutcome.FAILED])
def test_restore_child_without_terminal_notice_wakes_group(tmp_path, outcome):
    """The group wakes once the terminal child is gone and its notice is counted.

    #1975 follow-up: the notice credit is released one actor turn before the
    notice is counted, so waiting for the credit alone and then reading the
    counter raced the counting turn.  The wait now covers both, as a lower
    bound; the assertion stays an exact count, so a surplus notice still
    fails instead of being waited away.
    """

    calls = []
    gate = threading.Event()

    def runner(provider, _announce, **kwargs):
        calls.append(provider)
        if provider == "openai-codex":
            return HelperOutcome.OK
        if len(calls) == 1:
            return HelperOutcome.FAILED
        gate.wait(10)
        return outcome

    actor = _authority(
        tmp_path,
        runner,
        lambda *args, **kwargs: SimpleNamespace(delivered=True),
        helper_capacity=1,
        notification_retry_seconds=0.02,
    )
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["notificationsSent"] == 1, timeout=10)
        _mark_provider(actor, "openai-codex", "gpt")
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["restorePending"] and len(calls) == 2, timeout=10)
        gate.set()
        _wait(lambda: "openai-codex" in calls, timeout=10)
        _wait(
            lambda: actor.status()["businessCredits"] == 0
            and actor.status()["notificationsSent"] >= 2,
            timeout=10,
        )
        assert actor.status()["notificationsSent"] == 2
    finally:
        gate.set()
        assert actor.close(10)


@pytest.mark.parametrize("providers", [("kimi-coding",), ("kimi-coding", "openai-codex")])
def test_completed_restore_releases_final_failed_child(tmp_path, providers):
    """Each failed child is released, with its notice counted before it is read.

    #1975 follow-up: same window as the group-wake test above -- the credit is
    released before the notice is counted.  Waiting for both, then asserting
    the exact count, keeps a surplus notice a failure.

    The later ``notificationsSent == len(providers)`` needs no such wait: it
    only rules out extra notices after a restore, and the counter cannot go
    below the count these iterations already waited for.
    """

    calls = []
    final_started = threading.Event()
    finish = threading.Event()

    def runner(provider, _announce, **kwargs):
        calls.append(provider)
        if provider == providers[-1] and calls.count(provider) == 2:
            final_started.set()
            assert finish.wait(10)
        return HelperOutcome.FAILED

    actor = _authority(
        tmp_path,
        runner,
        lambda *a, **kw: SimpleNamespace(delivered=True),
        helper_capacity=1,
        observation_capacity=1,
        notification_retry_seconds=0.02,
    )
    try:
        for count, provider in enumerate(providers, 1):
            assert actor.handle_turn_failure(
                f"OAuth refresh failed for {provider}: invalid_grant",
                harness="pi", provider=provider, model="test-model", worker="worker",
            ) is AdmissionResult.ACCEPTED
            _wait(
                lambda: actor.status()["businessCredits"] == 0
                and actor.status()["notificationsSent"] >= count,
                timeout=10,
            )
            assert actor.status()["notificationsSent"] == count
            assert actor._core._episodes[provider].failure_alerted

        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        assert final_started.wait(10)
        _wait(lambda: actor._restore_token is None, timeout=10)
        status = actor.status()
        assert not status["restorePending"]
        assert status["businessCredits"] == status["episodeCredits"] == 1
        finish.set()
        _wait(lambda: actor.status()["helpers"] == actor.status()["decisionPending"] == 0,
              timeout=10)

        status = actor.status()
        assert calls == list(providers) * 2
        assert status["notificationsSent"] == len(providers)
        assert status["notificationsPending"] == status["retryScheduled"] == 0
        assert status["businessCredits"] == 0
        assert status["episodeCredits"] == 0
    finally:
        finish.set()
        assert actor.close(10)


def test_successful_recovery_cancels_the_pending_clear(tmp_path):
    writes = []
    actor = _authority(
        tmp_path,
        lambda *a, **kw: HelperOutcome.STOPPED,
        lambda *a, **kw: SimpleNamespace(delivered=True),
        notification_retry_seconds=60.0,
    )
    _mark_provider(actor, "kimi-coding", "kimi-for-coding")
    core = actor._core
    clear_marks = core._clear_marks

    def clear(provider):
        writes.append(provider)
        if len(writes) == 1:
            raise OSError("first recovery clear fails")
        clear_marks(provider)

    core._credential_live = lambda provider: True
    core._clear_marks = clear
    try:
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        assert actor.status()["retryScheduled"] == 1
        assert actor.resume_after_restore() is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["businessCredits"] == 0, timeout=10)
        assert writes == ["kimi-coding"] * 2
        assert core._providers_marked(REASON_PROVIDER_AUTH_INVALID) == []
        assert actor.status()["retryScheduled"] == 0
    finally:
        assert actor.close(10)
