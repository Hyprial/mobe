# Decision record (file header; no inline comments by repository rule):
# - KP-213 CI hard gate (owner ruling 2026-12-07, kp213-actor-audit section 4):
#   the runtime guard must know which thread is running an actor turn. This
#   package is the only product hook for that. It holds one optional wrapper
#   and nothing else: no thread-local state, no primitive patching, no output.
#   The guard that records blocking waits lives outside the product tree
#   (tests/support/turn_guard) and installs itself here.
# - Off by default and free when off: the engine asks for the wrapper once per
#   handler build (actor spawn, restart, pool worker), never per turn. With no
#   wrapper installed the built handler is returned unchanged.
# - Installing is process-wide and only meant for test and CI processes. A
#   wrapper installed after an actor was built does not reach that actor.
# - install only assigns (t2dp 2026-12-07, no defensive code): its only
#   caller, TurnGuard.install, runs once per process (the pytest plugin keeps
#   one guard; the self-test scenarios run in a fresh interpreter).
"""Optional observer of actor turns, installed only by test and CI tooling."""

from __future__ import annotations

from collections.abc import Callable

Handler = Callable[[object], object]
TurnWrapper = Callable[[str, Handler], Handler]

_wrapper: TurnWrapper | None = None


def install(wrapper: TurnWrapper) -> None:
    """Install the process-wide turn wrapper."""

    global _wrapper
    _wrapper = wrapper


def uninstall() -> None:
    """Remove the turn wrapper; handlers built afterwards are unwrapped."""

    global _wrapper
    _wrapper = None


def observe(name: str, handler: Handler) -> Handler:
    """Return ``handler`` wrapped for actor ``name`` when an observer is installed."""

    wrapper = _wrapper
    if wrapper is None:
        return handler
    return wrapper(name, handler)
