# Decision notes (S8b, 2026-12-07, t1rd ruling A applied to the remaining runners):
# - A runner that needs an agent's own verified session (MOBE_WORKER_ACTOR /
#   MOBE_WORKER_SESSION_REF) gets it the way production does: the daemon
#   starts the agent as a headless member and mints the pair.  The retired
#   ``session.register`` is not a replacement surface.
# - The deterministic fake Codex normally completes immediately. A runner
#   may keep a turn open until the CLI acts. The runner's own CLI turn
#   under the minted pair is what reads, replies and acknowledges.
# - The pair is read from a recording wrapper the daemon launches as
#   ``codex``; nothing reads the daemon's private session store.
# - A start is refused without a native Codex login, so each created agent logs
#   in with the public command from a synthetic file under the daemon root.
"""A daemon-started fake Codex member whose minted session a runner can act under."""

from __future__ import annotations

import os
import shlex
import sys
import time
from collections.abc import MutableMapping
from pathlib import Path

FAKE_CODEX = Path(__file__).resolve().parents[2] / "tests/fixtures/harnesses/fake_codex_app_server.py"
MEMBER_START_TIMEOUT = 90.0


def install_fake_codex(
    root: Path, environment: MutableMapping[str, str], *, member_turns: Path | None = None,
) -> Path:
    """Put a recording fake ``codex`` first on *environment*'s PATH; return the personality.

    Call before the daemon starts, because it launches members with its own
    PATH.  The wrapper records the pair the daemon minted for each carrier
    under ``<root>/worker-sessions``.  The personality is credential-free and
    names a model, which resuming a Codex thread after a restart requires;
    pass it to ``agent create --config``.
    """

    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    binary = root / "bin"
    binary.mkdir(mode=0o700)
    records = root / "worker-sessions"
    records.mkdir(mode=0o700)
    wrapper = binary / "codex"
    settings = ""
    if member_turns is not None:
        member_turns.mkdir(mode=0o700)
        settings = f"export FAKE_CODEX_MODE=member-commands FAKE_CODEX_RELEASE={shlex.quote(str(member_turns))}\n"
    wrapper.write_text(
        "#!/bin/sh\n"
        + settings
        + "printf '%s %s\\n' \"$MOBE_WORKER_ACTOR\" \"$MOBE_WORKER_SESSION_REF\" > "
        + shlex.quote(str(records)) + "/$$\n"
        "exec " + shlex.quote(sys.executable) + " " + shlex.quote(str(FAKE_CODEX))
        + ' "$@"\n'
    )
    wrapper.chmod(0o700)
    environment.update(
        PATH=str(binary) + os.pathsep + environment.get("PATH", ""),
        CODEX_HOME=str(root / "codex-home"),
        FAKE_CODEX_MODE="complete",
    )
    personality = root / "personality"
    config = personality / "native" / "codex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('cli_auth_credentials_store = "ephemeral"\nmodel = "fixture"\n')
    config.chmod(0o600)
    (root / "codex-login").mkdir(mode=0o700, exist_ok=True)
    credential = root / "codex-login" / "auth.json"
    credential.write_text('{"OPENAI_API_KEY": "synthetic"}\n')
    credential.chmod(0o600)
    return personality


def login_arguments(name: str, root: Path) -> tuple[str, ...]:
    """The public CLI login of one created agent with the synthetic credential."""

    return ("agent", "provider", "login", "codex", "--actor", name,
            "--source", str(root / "codex-login" / "auth.json"), "--json")


def start_arguments(name: str, cwd: Path) -> tuple[str, ...]:
    """The public CLI start of one created agent as a fake Codex member."""

    return ("agent", "start", "codex", "--name", name, "--cwd", str(cwd), "--json")


def minted_session(root: Path, actor: str, *, after: float = 0.0,
                   timeout: float = MEMBER_START_TIMEOUT) -> str:
    """The newest session ref the daemon minted for a carrier of *actor* after *after*."""

    records = root / "worker-sessions"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = None
        for record in sorted(records.iterdir(), key=lambda item: item.stat().st_mtime):
            owner_actor, _, ref = record.read_text().strip().partition(" ")
            if owner_actor == actor and ref and record.stat().st_mtime > after:
                found = ref
        if found:
            return found
        time.sleep(0.2)
    raise AssertionError(f"no minted worker session for {actor} after {after}")


__all__ = [
    "FAKE_CODEX",
    "MEMBER_START_TIMEOUT",
    "install_fake_codex",
    "login_arguments",
    "minted_session",
    "start_arguments",
]
