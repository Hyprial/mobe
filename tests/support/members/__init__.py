"""Put an agent online as a daemon-launched member, the way S9 keeps it.

Decisions:
- A member authenticates its ``sessionRef`` through the harness authority:
  ``_worker_session_ref(actor)`` finds the desired-state ``HarnessLaunchSpec``
  whose canonical URI is ``actor`` and reads ``projected_worker_session_refs``
  under ``(harness, name, member)``.  The helper writes exactly those two
  facts and nothing in ``interactive_sessions``.
- The projection is a wrapper around whatever harness double the test already
  installed, so its other answers (``status`` and the like) stay the test's.
- Presence is opt-in (``live=True``): an ``interactive`` Agent binding with the
  member's ref as session id, for tests that read the liveness verdict.
- A transferred (hosted) agent passes ``pinned_owner``: the harness row then
  canonicalizes to the admitted owner's URI, which is how a hosted visitor is
  keyed, so the same fence admits it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mobe.kernel import HarnessLaunchSpec

__all__ = ["MemberRefs", "bring_member_online", "member_refs"]


class MemberRefs:
    """A harness projection that adds member session refs to another double."""

    def __init__(self, inner: Any = None) -> None:
        self.inner = inner
        self.refs: dict[tuple[str, ...], str | None] = {}

    def projected_worker_session_refs(self) -> dict[tuple[str, ...], str | None]:
        merged: dict[tuple[str, ...], str | None] = {}
        read = getattr(self.inner, "projected_worker_session_refs", None)
        if callable(read):
            merged.update(read())
        merged.update(self.refs)
        return merged

    def __getattr__(self, name: str) -> Any:
        inner = self.__dict__.get("inner")
        if inner is None:
            raise AttributeError(name)
        return getattr(inner, name)


def member_refs(app: Any) -> MemberRefs:
    """The member projection installed on ``app``, installing it once."""

    current = getattr(app, "_harnesses", None)
    if isinstance(current, MemberRefs):
        return current
    wrapped = MemberRefs(current)
    app._harnesses = wrapped
    return wrapped


def bring_member_online(
    app: Any,
    name: str,
    session_ref: str,
    *,
    harness: str = "claude",
    headless: bool = False,
    member: str | None = None,
    cwd: str | Path | None = None,
    create: bool = True,
    live: bool = False,
    pinned_owner: str | None = None,
) -> str:
    """Make ``name`` a member whose ``session_ref`` passes the session fence.

    Returns the canonical address the daemon keys the member under.
    """

    if create and app.agents.get(name) is None:
        app.handle("agent.create", {"name": name})
    spec = HarnessLaunchSpec(
        harness=harness,
        name=name,
        headless=headless,
        member=member,
        session_ref=session_ref,
        cwd=None if cwd is None else str(cwd),
        pinned_owner=pinned_owner,
    )
    app.desired_state.upsert_harness(spec)
    member_refs(app).refs[(spec.harness, spec.name, spec.member)] = session_ref
    actor = app._canonical_harness_uri(spec.name, spec)
    if live:
        app._agent_liveness.bind(
            actor, harness=harness, runtime="interactive", session_id=session_ref
        )
    return actor
