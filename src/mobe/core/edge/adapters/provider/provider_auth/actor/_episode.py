from __future__ import annotations

from mobe.core.edge.adapters.provider.provider_auth.coordinator._base import AuthNoticeIntent
from mobe.core.edge.adapters.provider.provider_auth.coordinator._coordinator import ProviderAuthCoordinator
import time



class _StopView:
    def __init__(self, daemon_stop, local_stop):
        self._daemon = daemon_stop
        self._local = local_stop

    def is_set(self):
        return self._daemon.is_set() or self._local.is_set()

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return self.is_set()
            remaining = (
                0.1
                if deadline is None
                else min(0.1, max(0.0, deadline - time.monotonic()))
            )
            self._local.wait(remaining)
        return True
class _EpisodeWriter(ProviderAuthCoordinator):
    def __init__(self, authority, **options):
        self._authority = authority
        self._restore_retry_seconds = float(
            options.pop("restore_retry_seconds", 1.0)
        )
        super().__init__(**options)

    def _spawn_round(self, episode):
        if self._stop.is_set():
            episode.inflight = False
            return False
        self._authority._claim_episode_credit(
            episode.key, episode.episode_id
        )
        successor = bool(
            getattr(self._authority._helper_decision_context, "active", False)
        )
        if self._authority._start_helper(episode, successor=successor):
            return True
        episode.inflight = False
        self._log("provider.auth.helper.overloaded", provider=episode.provider)
        return False

    def _new_episode(self, *args, **kwargs):
        episode = super()._new_episode(*args, **kwargs)
        self._authority._claim_episode_credit(
            episode.key, episode.episode_id
        )
        return episode

    def _restore_child_available(self, episode_key, episode_id):
        return self._authority._restore_child_available(
            episode_key, episode_id
        )

    def _restore_has_credit(self, episode):
        authority = self._authority
        with authority._guard:
            return (episode.key, episode.episode_id) in authority._episode_credits

    def _undo_unadmitted_restore(self, episode, *, had_credit):
        """Leave older custody and admitted or deferred helpers with their owners."""
        authority = self._authority
        ref = (episode.key, episode.episode_id)
        with authority._guard:
            if ref in authority._helper_starts or any(
                (helper.episode_key, helper.episode_id, helper.round_no) == (*ref, episode.round)
                for _, helper in authority._runners.values()
            ):
                return False
            if not had_credit and authority._episode_credits.get(ref) == authority._restore_token:
                authority._release_episode_credit_locked(ref)
        return True

    def _request_mark_retry(self, wish, delay):
        """Retry the diagnostic write, not the login, on the serial lane."""
        self._authority._schedule_retry("mark", wish, delay=delay)

    def _cancel_mark_retry(self, wish):
        self._authority._cancel_retry("mark", wish)

    def _notify(self, intent: AuthNoticeIntent) -> bool:
        self._authority._accept_notice(intent)
        return False  # admission is pending, never a delivered receipt
