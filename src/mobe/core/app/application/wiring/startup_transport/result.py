"""Reconcile the daemon's startup network state with an opened session."""

from typing import Any


def apply_transport_open_result(
    app: Any,
    transport: Any,
    *,
    listen: tuple[str, ...],
    forwarding_listen: tuple[str, ...],
    connect: tuple[str, ...],
    derived_listen: str | None,
    derived_error: str | None,
) -> None:
    """Read peers after any rebind, when the replacement backend is live.

    Only forwarding or a failed derived listener requires reading the
    session's effective listeners. Otherwise keep the requested endpoints.
    """
    if forwarding_listen and forwarding_listen != listen:
        app._rebind_forwarding_endpoint(forwarding_listen[0])
    poll = getattr(app._forwarding_backend(), "last_poll", None)
    if isinstance(poll, dict) and isinstance(poll.get("peers"), dict):
        transport.set_endpoint_peers(poll["peers"])
    app.zenoh_listen = (
        transport.config.listen
        if forwarding_listen or derived_error is not None
        else listen
    )
    if derived_error is not None:
        app._startup_network["listenDerived"] = False
        app._log(
            "warn",
            "zenoh",
            "zenoh.listen.derived_unavailable",
            endpoint=derived_listen,
            error=derived_error,
            reason="DERIVED_LISTEN_OPEN_FAILED",
            detail=(
                "the session could not open with the best-effort derived "
                "listener; reopened once without it"
            ),
        )
    if not app.zenoh_listen:
        app._log(
            "warn",
            "zenoh",
            "zenoh.listen.absent",
            detail=(
                "this node has no listen endpoint, so other nodes cannot "
                "connect to it and it will not appear in their targets -- "
                "it will still see peers it dials, so this is not "
                "observable from here"
            ),
        )
    if not app.zenoh_listen and not connect:
        app._log(
            "warn",
            "zenoh",
            "zenoh.endpoints.unset",
            detail=(
                "no explicit listen/connect endpoints and discovery is "
                "disabled; this node is isolated from every other node "
                "until endpoints are configured"
            ),
        )
