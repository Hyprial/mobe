"""Local operator IPC admission using daemon-observed peer and process ancestry."""

import os

from mobe.kernel import DaemonRequestError, process_parent_pid


def is_local_operator(app, params, origin):
    """Admit local operator IPC, not a relay, session or descendant of a managed process."""
    if origin != "ipc" or any(key in params for key in ("actor", "sessionRef", "onBehalfOf")):
        return False
    operator, pid = app._identity_binding_operator(params, trusted_message_origin=origin)
    if not operator or pid is None or pid <= 1:
        return False
    connector = getattr(app, "_member_terminal_connector", None)
    try:
        if connector is not None and connector.owns_peer(pid):
            return False
    except DaemonRequestError:
        return False
    sessions = {row.process_pid for row in app.desired_state.load().interactive_sessions}
    visited = set()
    for _ in range(64):
        if pid in visited or pid == os.getpid() or (pid in sessions and app._interactive_identity_binding_peer(pid)):
            return False
        visited.add(pid)
        pid = process_parent_pid(pid)
        if pid is None:
            return False
        if pid <= 1:
            return True
    return False
