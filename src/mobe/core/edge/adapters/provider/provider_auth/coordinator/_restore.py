from __future__ import annotations

from mobe.core.edge.adapters.provider.provider_auth.classification import (
    ProviderFailureClass,
)
from mobe.core.edge.adapters.provider.provider_auth.coordinator._base import (
    MAX_ROUNDS,
    REASON_PROVIDER_AUTH_INVALID,
)


def _start_restore_round(core, provider, episode):
    """Roll back only this launch, including failures inside episode creation."""
    previous = core._episodes.get(provider)
    prior_round = episode.round if episode is not None else 0
    had_credit = previous is not None and core._restore_has_credit(previous)
    try:
        if episode is None:
            episode = core._new_episode(
                provider,
                ProviderFailureClass.RELOGINABLE,
                key=provider,
                auth_path=core._auth_path,
                runner=core._runner,
                mark_capabilities=True,
            )
        core._mark_unavailable_safely(provider, REASON_PROVIDER_AUTH_INVALID)
        episode.inflight = True
        episode.round += 1
        if core._spawn_round(episode) is False:
            raise RuntimeError("restore helper admission deferred without custody")
    except Exception:
        claimed = core._episodes.get(provider)
        if claimed is not None and core._undo_unadmitted_restore(
            claimed, had_credit=claimed is previous and had_credit
        ):
            if episode is previous and episode is not None:
                episode.inflight = False
                episode.round = prior_round
            if previous is None:
                core._episodes.pop(provider, None)
            else:
                core._episodes[provider] = previous
        raise


def run_restore_scan(core, *, after_provider: str | None) -> tuple[bool, str | None]:
    """Daemon restore hook: re-open episodes for providers still broken.

    追加 1 ①: the dispatch mark blocks the failures that would re-trigger
    the flow, so restore is the bounded re-trigger point.  A credential
    that came back while the daemon was down is honored first — no flow,
    just the recovery.

    Mark + claim the round under the SAME lock that created the episode. The
    old gap between "episode created" and "inflight set" (in _start_round) let
    a concurrent worker failure see inflight=False and start a second helper
    for the same provider (S1). Re-marking is defensively idempotent: restore
    found this provider via the mark, but a manual probe may have cleared it
    while the credential was still dead. An exhausted record is dropped, so
    restore restarts fresh.
    """

    last_provider = after_provider
    try:
        marked = core._providers_marked(REASON_PROVIDER_AUTH_INVALID)
    except Exception as error:
        core._restore_failure("capability-list", error)
        core._restore_failed.discard("capability-list")
        return False, last_provider

    core._restore_succeeded("capability-list")
    for provider in core._restore_failed.difference(marked):
        core._restore_succeeded(provider)
    for provider in sorted(set(marked)):
        next_cursor = max(last_provider or provider, provider)
        if (
            after_provider is not None
            and provider <= after_provider
            and provider not in core._restore_failed
        ):
            continue
        try:
            if core._credential_live(provider):
                if not core._restore_child_available(provider, "external"):
                    return False, last_provider
                core._recover(provider)
            else:
                with core._lock:
                    episode = core._episodes.get(provider)
                    if episode is not None and (
                        episode.inflight or episode.closing_pending or episode.failure_alert_pending
                    ):
                        core._restore_succeeded(provider)
                        last_provider = next_cursor
                        continue
                    if episode is not None and (
                        episode.closing_sent or episode.round >= MAX_ROUNDS
                    ):
                        episode = None
                    episode_id = None if episode is None else episode.episode_id
                    if not core._restore_child_available(provider, episode_id):
                        return False, last_provider
                    _start_restore_round(core, provider, episode)
            core._restore_succeeded(provider)
        except Exception as error:
            core._restore_failure(provider, error)
        last_provider = next_cursor
    return not core._restore_failed, last_provider
