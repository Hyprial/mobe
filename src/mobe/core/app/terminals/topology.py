"""Process topology of this home's private hc core."""

import os

from mobe.kernel import hc_core_socket_path, process_birth_identity, process_parent_pid

from .client import HcClient, HcRpcError, HcTransportError


def private_core_hosts_peer(app, pid):
    """Return whether ``pid`` descends from this home's private hc core.

    Process topology, not identity binding: the server and holder pids the
    private core reports, each matched with its birth identity, mark every
    process the core hosts as managed, whether or not the member terminal
    connector adopted it (coordinator 2026-12-09).  Only this home's private
    core counts; an operator's own hc core is never consulted.  An existing
    private core socket whose status cannot be read, an unidentifiable core
    server and an ancestry walk that cannot finish all fail closed.
    """
    socket = hc_core_socket_path(app.mobe_home)
    if not os.path.lexists(socket):
        return False
    try:
        status = HcClient(socket, timeout=2.0).server_status()
    except (HcTransportError, HcRpcError, OSError, ValueError, KeyError, TypeError):
        return True
    holders = (*status.holders, *((status.holder,) if status.holder is not None else ()))
    markers = {}
    for candidate in (status.pid, *(holder.pid for holder in holders)):
        if isinstance(candidate, int) and not isinstance(candidate, bool) and candidate > 1:
            birth = process_birth_identity(candidate)
            if birth:
                markers[candidate] = birth
    if status.pid not in markers:
        return True
    visited = set()
    for _ in range(64):
        if not isinstance(pid, int) or isinstance(pid, bool) or pid in visited:
            return True
        if pid <= 1:
            return False
        if pid in markers and process_birth_identity(pid) == markers[pid]:
            return True
        visited.add(pid)
        pid = process_parent_pid(pid)
    return True
