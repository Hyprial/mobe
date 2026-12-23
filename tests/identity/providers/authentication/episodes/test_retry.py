"""provider_auth_actor: retry scenarios."""

import threading
from types import SimpleNamespace
from mobe.core.engine import AdmissionResult
from mobe.core.edge.adapters.provider.provider_auth.helper import HelperOutcome

from .support import (
    ACCOUNT_FAILURE,
    _authority,
    _await_event,
    _fail,
    _wait,
)


def test_helper_base_exception_keeps_completion_and_releases_credit(tmp_path):
    delivered = threading.Event()

    def runner(*args, **kwargs):
        raise KeyboardInterrupt

    def notify(_text, *, idempotency_key):
        if ":failed:" in idempotency_key:
            delivered.set()
        return SimpleNamespace(delivered=True)

    actor = _authority(
        tmp_path,
        runner,
        notify,
        helper_capacity=1,
        notification_capacity=1,
    )
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _await_event(actor, delivered, "the completion notice was delivered")
        _wait(lambda: actor.status()["helpers"] == 0)
        assert actor.status()["helperPending"] == 0
    finally:
        assert actor.close(2)


def test_failed_notice_retry_does_not_starve_independent_notice(tmp_path):
    account_delivered = threading.Event()
    allow_failure = threading.Event()
    keys = []

    def notify(_text, *, idempotency_key):
        keys.append(idempotency_key)
        if ":failed:" in idempotency_key and not allow_failure.is_set():
            return SimpleNamespace(delivered=False)
        if ":account:" in idempotency_key:
            account_delivered.set()
        return SimpleNamespace(delivered=True)

    actor = _authority(
        tmp_path,
        lambda *args, **kwargs: HelperOutcome.FAILED,
        notify,
        notification_retry_seconds=0.02,
    )
    try:
        _fail(actor)
        _wait(lambda: any(":failed:" in key for key in keys))
        actor.handle_turn_failure(
            ACCOUNT_FAILURE,
            harness="pi",
            provider="openai-codex",
            model="gpt-6-astra",
            worker="account-worker",
        )
        _await_event(actor, account_delivered, "the account notice was delivered")
        assert actor.status()["notificationsPending"] >= 1
        allow_failure.set()
        _wait(lambda: actor.status()["notificationsPending"] == 0)
    finally:
        allow_failure.set()
        assert actor.close(2)


def test_recovery_keeps_credit_until_obsolete_deferred_start_retires(tmp_path, monkeypatch):
    first_started = threading.Event()
    release_first = threading.Event()
    calls = []
    recovered = threading.Event()
    deferred_provider = "openai-codex"

    def runner(provider, announce, *, stop):
        calls.append(provider)
        if provider == "kimi-coding":
            first_started.set()
            assert release_first.wait(10)
        return HelperOutcome.STOPPED

    def notify(_text, **kwargs):
        recovered.set()
        return SimpleNamespace(delivered=True)

    actor = _authority(tmp_path, runner, notify, helper_capacity=1, notification_retry_seconds=60)

    def fail_deferred(worker):
        return actor.handle_turn_failure(
            "OAuth refresh failed for openai-codex: invalid_grant",
            harness="pi", provider=deferred_provider, model="gpt", worker=worker,
        )

    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        assert first_started.wait(10)
        assert fail_deferred("first") is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["helperStartsPending"] == 1, timeout=10)
        episode = actor._core._episodes[deferred_provider]
        ref = (episode.key, episode.episode_id)
        token = actor._episode_credits[ref]
        monkeypatch.setattr(actor._core, "_credential_live", lambda *a, **kw: True)
        assert fail_deferred("second") is AdmissionResult.ACCEPTED
        assert recovered.wait(10)
        _wait(lambda: actor.status()["notificationsSent"] == 1
              and actor.status()["decisionPending"] == 0, timeout=10)
        assert actor._episode_credits.get(ref) == token
        assert actor.status()["helperStartsPending"] == 1
        actor._schedule_retry("helper", ref, delay=0)
        _wait(lambda: actor.status()["helperStartsPending"] == 0
              and actor.status()["decisionPending"] == 0, timeout=10)
        assert ref not in actor._episode_credits
        release_first.set()
        _wait(lambda: actor.status()["helpers"] == actor.status()["decisionPending"] == 0,
              timeout=10)
        status = actor.status()
        assert status["businessCredits"] == status["episodeCredits"] == 0
        assert status["retryScheduled"] == 0
        assert calls == ["kimi-coding"]
    finally:
        release_first.set()
        assert actor.close(10)


def test_deferred_helper_retry_revalidates_on_episode_owner(tmp_path, monkeypatch):
    first, second, release = threading.Event(), threading.Event(), threading.Event()
    retry_threads = []

    def runner(provider, announce, *, stop):
        if provider == "kimi-coding":
            first.set()
            assert release.wait(3)
        else:
            second.set()
        return HelperOutcome.STOPPED

    actor = _authority(
        tmp_path, runner, helper_capacity=1, notification_retry_seconds=0.01
    )
    start = actor._start_helper

    def tracked(episode, **kwargs):
        if kwargs.get("allow_defer") is False:
            retry_threads.append(threading.current_thread().name)
        return start(episode, **kwargs)

    monkeypatch.setattr(actor, "_start_helper", tracked)
    try:
        assert _fail(actor) is AdmissionResult.ACCEPTED
        _await_event(actor, first, "the first helper was started")
        assert actor.handle_turn_failure(
            "OAuth refresh failed for openai-codex: invalid_grant",
            harness="pi", provider="openai-codex", model="gpt", worker="second",
        ) is AdmissionResult.ACCEPTED
        _wait(lambda: actor.status()["helperStartsPending"] == 1)
        release.set()
        assert second.wait(2)
        _wait(lambda: actor.status()["helpers"] == 0)
        assert retry_threads
        assert set(retry_threads) == {"provider-auth-state-0"}
    finally:
        release.set()
        assert actor.close(2)
