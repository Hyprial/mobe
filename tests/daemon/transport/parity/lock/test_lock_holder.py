"""Who holds the transport's internal lock (#2269).

Decision record (file header; no inline comments by repository rule):
- The session is the real Rust adapter behind the real
  ``TransportSessionAuthority``, opened as the daemon opens it. The report is
  read through the authority, which is what the maintenance watchdog does.
- A rebuild is parked in a before-install hook, registered on the raw binding:
  the adapter's ``on_rebuild`` is the completion hook, which runs after the
  rebuild record is cleared, so only the binding's own ``on_rebuild`` observes
  the window in which a rebuild runs without holding the owner lock. The Rust
  unit tests in ``recovery/close.rs`` cover the lock role itself, including a
  holder that waits on a condition variable; no Python hook runs while the
  owner lock is held, so that role cannot be produced from here.
- The Python stack is the point of the report: a watchdog reader must see what
  the blocking thread is doing, not only its name. The hook's own function
  name has to appear in it.
"""

from __future__ import annotations

import threading

from ..conftest import open_session

HOOK_SECONDS = 15.0
JOIN_SECONDS = 30.0


def test_an_idle_transport_has_no_lock_holder(impl: str) -> None:
    session = open_session(impl)
    try:
        assert session.lock_holder() is None
    finally:
        session.close()


def test_a_rebuild_names_its_thread_and_shows_its_python_stack() -> None:
    session = open_session("rust")
    entered = threading.Event()
    leave = threading.Event()
    running = []

    def pause_install() -> None:
        running.append(threading.current_thread().name)
        entered.set()
        leave.wait(HOOK_SECONDS)

    raw = session._native._native
    registration = raw.on_rebuild(pause_install)
    rebuilder = threading.Thread(
        target=session.reconfigure_connect,
        args=((),),
        name="rebuild-probe",
    )
    try:
        rebuilder.start()
        assert entered.wait(HOOK_SECONDS), "the rebuild did not reach its hook"

        holder = session.lock_holder()
        assert holder is not None, "a rebuild in progress must be reported"
        assert holder["role"] == "rebuild"
        assert holder["thread"] == running[0]
        assert holder["heldSeconds"] >= 0.0
        assert "pause_install" in holder["stack"], holder["stack"]
    finally:
        leave.set()
        rebuilder.join(JOIN_SECONDS)
        registration.close()
        session.close()

    assert not rebuilder.is_alive(), "the rebuild did not finish"
    assert session.lock_holder() is None, "a finished rebuild is forgotten"
