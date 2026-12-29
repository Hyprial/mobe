"""Drive a credential-free replying worker with E2E-031's actual session and delivery markers."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _fake_codex_member import install_fake_codex, start_arguments
from _group_conversation.cli import delivered_turn, worker_session


def cli(*args: str, **extra: str) -> dict:
    result = subprocess.run(
        [str(Path(sys.executable).with_name("mobe")), *args], env={**os.environ, **extra},
        check=False, capture_output=True, timeout=60, text=True,
    )
    response = json.loads(result.stdout)
    if result.returncode or not response.get("ok"):
        raise RuntimeError(f"{args[:2]} unsuccessful: {response.get('code')}")
    return response


def run(root: Path, action: str, name: str, *params: str) -> dict:
    if (root / "home").resolve() != Path(os.environ["MOBE_HOME"]).resolve():
        raise RuntimeError("unexpected worker home")
    if action == "install":
        install_fake_codex(root, os.environ, member_turns=root / "member-turns")
        return {}
    if action == "start":
        cwd = root / "workspace"
        cwd.mkdir(mode=0o700)
        cli("agent", "create", "--name", name, "--config", str(root / "personality"), "--json")
        if cli(*start_arguments(name, cwd)).get("running") is not True:
            raise RuntimeError("member not running")
        return {}
    if action == "stop":
        cli("agent", "stop", name, "--json")
        return {}
    if action != "reply":
        raise ValueError(action)
    actor, mid, answer = params
    daemon = SimpleNamespace(root=root)
    session = worker_session(daemon, actor)
    marker = delivered_turn(daemon, session, mid)
    try:
        result = cli("message", "reply", mid, "--from", actor, "--summary", answer, answer, "--json",
                     MOBE_WORKER_ACTOR=actor, MOBE_WORKER_SESSION_REF=session)
        if not result.get("replied"):
            raise RuntimeError("reply not confirmed")
        return {"id": result["replyMessageId"], "original": result["messageId"], "ack": result["acknowledged"]}
    finally:
        marker.unlink(missing_ok=True)


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1]), *sys.argv[2:])))
