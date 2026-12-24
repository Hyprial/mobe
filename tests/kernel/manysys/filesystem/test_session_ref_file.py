"""The session file a terminal Agent hands to its own ``mobe`` commands (#2726).

These run on the real filesystem. Windows decides access from the owner and
access list, so the shared case grants Everyone read access with icacls there
and uses group and other mode bits on POSIX.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from mobe.kernel import read_worker_session_claim, write_private_file_atomic

ACTOR = "agent:owner:node:worker"


class Unverified(Exception):
    pass


@pytest.fixture
def session_file(tmp_path, monkeypatch):
    path = tmp_path / "launch" / "session-ref"
    write_private_file_atomic(path, b"session-one", exclusive=True)
    monkeypatch.setenv("MOBE_WORKER_ACTOR", ACTOR)
    monkeypatch.delenv("MOBE_WORKER_SESSION_REF", raising=False)
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF_FILE", str(path))
    return path


def claim():
    return read_worker_session_claim(lambda actor, ref: (actor, ref), Unverified)


def share_with_everyone(path: Path) -> None:
    if os.name == "nt":
        subprocess.run(["icacls", str(path), "/grant", "*S-1-1-0:(R)"], check=True, capture_output=True)
    else:
        path.chmod(0o644)


def test_a_private_session_file_is_accepted(session_file):
    assert claim() == (ACTOR, "session-one")


def test_a_session_file_everyone_can_read_is_refused(session_file):
    assert claim() == (ACTOR, "session-one")
    share_with_everyone(session_file)
    assert session_file.read_bytes() == b"session-one"
    with pytest.raises(Unverified, match="unsafe-acl" if os.name == "nt" else "mode 0600"):
        claim()


def test_a_symlink_to_a_private_session_file_is_refused(session_file, monkeypatch):
    link = session_file.with_name("link")
    link.symlink_to(session_file)
    assert link.read_bytes() == b"session-one"
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF_FILE", str(link))
    with pytest.raises(Unverified, match="unreadable or unsafe"):
        claim()


@pytest.mark.parametrize("content", [b"", b"two refs", b"\xff\xfe", b"x" * 4097],
                         ids=["empty", "two", "not-text", "too-large"])
def test_a_private_file_without_one_session_ref_is_refused(session_file, content):
    write_private_file_atomic(session_file, content)
    with pytest.raises(Unverified, match="unreadable or unsafe"):
        claim()
