"""Run the real ``mobe`` CLI while recording who opens the login credential.

The recorder is an audit hook, installed before any product import. It appends
one JSON line per open, rename or link of the credential to a file that is already open, and never raises: a
broad ``except`` in the daemon could swallow an error, but not a record. When
the probe file appears, a thread of this script opens the credential itself,
which gives the test an open that belongs to neither named entry.

The built-in issuer must be HTTPS, so this script replaces that one address with
the test's loopback issuer. The credential service itself is the real one.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
import threading
import time

SECRETS = os.path.realpath(os.path.join(os.environ["MOBE_HOME"], "secrets"))
RECORD = os.open(os.environ["FENCE_RECORD"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
PROBE = os.environ["FENCE_PROBE"]


def _is_the_credential(argument: object) -> bool:
    """In the secrets directory, or a relative path that may start from a directory descriptor."""

    if not isinstance(argument, (str, bytes, os.PathLike)):
        return False
    given = os.fsdecode(argument)
    path = os.path.realpath(given)
    inside = os.path.dirname(path) == SECRETS or not os.path.isabs(given)
    return inside and os.path.basename(path).startswith("login.json")


def record_open(event: str, arguments: tuple) -> None:
    if event not in {"open", "sqlite3.connect", "os.rename", "os.link"}:
        return
    named = [item for item in arguments[:2] if _is_the_credential(item)]
    if not named:
        return
    path = os.fsdecode(named[0])
    frame, stack = sys._getframe(1), []
    while frame is not None:
        stack.append(f"{frame.f_globals.get('__name__', '')}:{frame.f_code.co_qualname}")
        frame = frame.f_back
    os.write(RECORD, (json.dumps({"path": os.path.basename(path), "stack": stack}) + "\n").encode())


def use_the_loopback_issuer() -> None:
    from dataclasses import replace

    from mobe.core.app.configuration import network_profile

    network_profile.DEFAULT_PROFILE = replace(
        network_profile.DEFAULT_PROFILE,
        issuer=os.environ["FENCE_ISSUER"],
        client_id=os.environ["FENCE_CLIENT_ID"],
    )


def open_as_a_third_party() -> None:
    while not os.path.exists(PROBE):
        time.sleep(0.05)
    with open(os.path.join(SECRETS, "login.json"), encoding="utf-8") as credential:
        credential.read()
    os.rename(PROBE, PROBE + ".done")


if __name__ == "__main__":
    sys.addaudithook(record_open)
    threading.Thread(target=open_as_a_third_party, daemon=True).start()
    use_the_loopback_issuer()
    runpy.run_module("mobe.cli", run_name="__main__", alter_sys=True)
