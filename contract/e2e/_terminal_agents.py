# Decisions (#2464, 2026-12-25):
# - Every Agent program runs in a terminal of the daemon's private hc, and a terminal start refuses a key that was
#   entered directly. So the scripted model is reached the way a user reaches one: through a Magpie.
# - The Magpie under test is named by MOBE_E2E_MAGPIE and never looked up on PATH (see _model_gateway_fixture.py).
# - HOME and the XDG folders are the scenario's own, so no program reads a real sign-in or real settings.
# - Nothing waits for a program to become ready. The daemon types its line once the program can take it, so a message
#   sent right after the start is part of what is checked.
# - The real model is DeepSeek. Its key comes only from the environment, leaves the environment before the daemon
#   starts, and goes to the isolated Magpie on standard input, so no Agent and no command line ever has it. Without a
#   key a run is BLOCKED; it never falls back to the scripted model.
# - Both models are offered under two names, because a check that changes the model needs a second one.
"""Real Claude, Codex and Pi Agents in terminals, answering through a model behind an isolated Magpie."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon, desired_state_document, free_tcp_endpoint  # noqa: E402
from _fake_provider import FakeProvider  # noqa: E402
from _model_gateway_fixture import (  # noqa: E402
    MODEL,
    UPSTREAM,
    IsolatedMagpie,
    ModelPrerequisite,
    guard_role,
    magpie_binary,
)

HARNESSES = ("pi", "codex", "claude")
DEEPSEEK_KEY = "DEEPSEEK_API_KEY"
DEEPSEEK_MODEL = "deepseek-flash"
SCRIPTED = f"{UPSTREAM}/{MODEL}"
MODEL_LIST_TIMEOUT_SECONDS = 60.0
REPLY_TIMEOUT_SECONDS = 180.0
START_TIMEOUT_SECONDS = 90.0
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_FOREIGN_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "CODEX_", "OPENAI_", "PI_")


def loopback_no_proxy(environ: dict[str, str]) -> dict[str, str]:
    """Bypass any inherited proxy for loopback hosts, and only for them."""

    inherited = environ.get("NO_PROXY") or environ.get("no_proxy") or ""
    entries = [entry.strip() for entry in inherited.split(",") if entry.strip()]
    merged = ",".join([*_LOOPBACK_HOSTS, *(e for e in entries if e not in _LOOPBACK_HOSTS)])
    return {"NO_PROXY": merged, "no_proxy": merged}


def missing_programs(harnesses: tuple[str, ...] = HARNESSES) -> list[str]:
    return [name for name in harnesses if shutil.which(name) is None]


def git_workspace(path: Path) -> None:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, stdin=subprocess.DEVNULL, capture_output=True)


def stage_private_hc(daemon: IsolatedDaemon) -> bool:
    """Copy the pinned hc from PATH into the daemon's home; without it the daemon downloads its own."""

    from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

    version = load_bundled_hc_lock().version
    hc = shutil.which("hc", path=daemon.env["PATH"])
    if hc is None:
        return False
    found = subprocess.run([hc, "--version"], env=daemon.env, capture_output=True, text=True, timeout=10, check=False)
    if found.stdout.strip() != f"hc {version}":
        return False
    executable = installed_hc_executable(version, Path(daemon.env["MOBE_HOME"]))
    executable.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    shutil.copy2(hc, executable)
    return True


class GatewayModel:
    """A Magpie in front of one model. Create it before the daemon starts; use it as a context manager."""

    is_real = True
    name = SCRIPTED
    other_name = f"{UPSTREAM}-other/{MODEL}"

    def __init__(self, daemon: IsolatedDaemon) -> None:
        binary = magpie_binary()
        daemon.env.pop(DEEPSEEK_KEY, None)
        user = daemon.root / "user"
        for name in [name for name in daemon.env if name.startswith(_FOREIGN_PREFIXES)]:
            del daemon.env[name]
        daemon.env.update(
            HOME=str(user),
            XDG_CONFIG_HOME=str(user / ".config"),
            XDG_CACHE_HOME=str(user / ".cache"),
            XDG_DATA_HOME=str(user / ".local/share"),
            XDG_STATE_HOME=str(user / ".local/state"),
            **loopback_no_proxy(daemon.env),
        )
        guard_role(daemon.env, daemon.root, binary, int(free_tcp_endpoint().rsplit(":", 1)[1]))
        self._magpie = IsolatedMagpie(binary, daemon.env, daemon.root / "magpie-serve.log")

    def _add(self, provider: str) -> bool:
        raise NotImplementedError

    def __enter__(self) -> GatewayModel:
        try:
            self._magpie.start()
            for name in (self.name, self.other_name):
                if not self._add(name.partition("/")[0]):
                    raise ModelPrerequisite(f"the isolated Magpie did not add {name}")
            self._await_models()
        except BaseException:
            self._magpie.stop()
            raise
        return self

    def _await_models(self) -> None:
        deadline = time.monotonic() + MODEL_LIST_TIMEOUT_SECONDS
        while missing := {self.name, self.other_name} - set(self._magpie.models()):
            if time.monotonic() >= deadline:
                raise ModelPrerequisite(f"the isolated Magpie does not offer {', '.join(sorted(missing))}")
            time.sleep(0.5)

    def __exit__(self, *_exc: object) -> None:
        self._magpie.stop()


class ScriptedModel(GatewayModel):
    """The model is a script in this process, so its answers prove the wiring and nothing about a real model."""

    is_real = False

    def __init__(self, daemon: IsolatedDaemon, provider: FakeProvider) -> None:
        super().__init__(daemon)
        self.provider = provider

    def _add(self, provider: str) -> bool:
        return self._magpie.cli(
            "provider", "add", provider, f"url={self.provider.openai_base_url}", "key=scripted-model-has-no-key",
            f"models={MODEL}",
        ).returncode == 0


class DeepSeekModel(GatewayModel):
    name = f"e2e/{DEEPSEEK_MODEL}"
    other_name = f"e2e-other/{DEEPSEEK_MODEL}"

    def __init__(self, daemon: IsolatedDaemon) -> None:
        self._key = os.environ.get(DEEPSEEK_KEY, "").strip()
        if not self._key:
            raise ModelPrerequisite(f"{DEEPSEEK_KEY} is not set; --scripted-model runs without a key")
        super().__init__(daemon)

    def _add(self, provider: str) -> bool:
        """The answer is dropped, because it could show the key."""

        return subprocess.run(
            [self._magpie.binary, "provider", "add", "deepseek", "-", f"id={provider}"], env=self._magpie.env,
            input=self._key + "\n", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, timeout=60,
            check=False,
        ).returncode == 0

    def _await_models(self) -> None:
        super()._await_models()
        status, _text = self._magpie.chat(self.name, "Reply with OK.", timeout=60)
        if status != 200:
            raise ModelPrerequisite(f"{self.name} did not answer through the isolated Magpie: HTTP {status}")


@contextmanager
def model_under_test(daemon: IsolatedDaemon, *, scripted: bool) -> Iterator[GatewayModel]:
    """DeepSeek, or with *scripted* a script that answers every message, also in a long conversation."""

    if not scripted:
        with DeepSeekModel(daemon) as model:
            yield model
        return
    from mobe.core.app.terminals.notices import NOTICE

    with FakeProvider(reply="OK", reply_to_harness_requests=True, typed_line=NOTICE) as provider:
        with ScriptedModel(daemon, provider) as model:
            yield model


def configure_model(daemon: IsolatedDaemon, harness: str, name: str, model: str) -> None:
    """Save which program and which model the Agent uses from its next start on."""

    status = daemon.request("agent.model.status", {"name": name})
    revision = (status.get("binding") or {}).get("bindingRevision", 0)
    daemon.command(
        "agent", "model", "configure", name, "--harness", harness, "--model", model,
        "--binding-revision", str(revision), "--cell-revision", str(status["cell"]["revision"]),
        "--operation-id", f"e2e-{name}-{revision}", "--json",
    )


def launch(
    daemon: IsolatedDaemon, harness: str, name: str, workspace: Path, *, nickname: str | None = None,
    args: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Start the Agent in a terminal and return the daemon's answer."""

    started = daemon.command(
        "agent", "start", harness, "--name", name, *(("--nickname", nickname) if nickname else ()),
        "--cwd", str(workspace), "--json", *(("--", *args) if args else ()), timeout=START_TIMEOUT_SECONDS,
    )
    if started.get("ok") is not True or started.get("running") is not True:
        raise AssertionError(f"{harness} did not start: {started!r}")
    return started


def start_agent(daemon: IsolatedDaemon, harness: str, name: str, workspace: Path, model: str = SCRIPTED) -> None:
    """Create an Agent, connect it to *model* and start it in a terminal."""

    git_workspace(workspace)
    daemon.command("agent", "create", "--name", name, "--preferred-harness", harness, "--json")
    configure_model(daemon, harness, name, model)
    launch(daemon, harness, name, workspace)


def agent_row(daemon: IsolatedDaemon, name: str) -> dict[str, Any]:
    rows = [row for row in daemon.ps().get("agents", []) if isinstance(row, dict) and row.get("actor") == name]
    if len(rows) != 1:
        raise AssertionError(f"expected one Agent {name!r}: {rows!r}")
    return rows[0]


def connector_row(daemon: IsolatedDaemon, harness: str, name: str) -> dict[str, Any]:
    """The Agent's program as the daemon sees it (``running``, ``pid``); empty when it has none."""

    for row in daemon.ps().get("connectors", []):
        if isinstance(row, dict) and (row.get("runtime"), row.get("name")) == (harness, name):
            return row
    return {}


def desired_row(daemon: IsolatedDaemon, harness: str, name: str) -> dict[str, Any]:
    """What the daemon would start again, with the program's own session in ``sessionRef``; empty when stopped."""

    for row in desired_state_document(daemon.root).get("providers", []):
        if isinstance(row, dict) and (row.get("provider"), row.get("name")) == (harness, name):
            return row
    return {}


def wait_until(predicate: Callable[[], Any], description: str, *, timeout: float = REPLY_TIMEOUT_SECONDS) -> Any:
    started = time.monotonic()
    last: Any = None
    while time.monotonic() - started < timeout:
        last = predicate()
        if last:
            return last
        time.sleep(0.25)
    elapsed = time.monotonic() - started
    raise AssertionError(f"timed out after {elapsed:.2f}s (budget {timeout:.2f}s): {description}; last={last!r}")


def worker_log_tail(daemon: IsolatedDaemon, name: str, limit: int = 6) -> list[Any]:
    """The daemon's own records of this Agent's start and end; they are gone when the temporary root is."""

    logs = Path(daemon.root) / "state" / "logs" / "workers"
    records: list[Any] = []
    for path in sorted(logs.glob(f"*{name}*.jsonl")) if logs.is_dir() else ():
        for line in path.read_text(errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if str(record.get("event", "")).startswith(("worker.exited", "worker.readiness", "worker.start")):
                records.append(record)
    return records[-limit:]


def stop_agents(daemon: IsolatedDaemon) -> None:
    if os.path.exists(daemon.root / "state" / "daemon.sock"):
        daemon.command("agent", "stop", "--all", "--json", exits=(0, 1), timeout=60)


__all__ = [
    "HARNESSES",
    "REPLY_TIMEOUT_SECONDS",
    "GatewayModel",
    "ModelPrerequisite",
    "ScriptedModel",
    "agent_row",
    "configure_model",
    "connector_row",
    "desired_row",
    "git_workspace",
    "launch",
    "loopback_no_proxy",
    "missing_programs",
    "model_under_test",
    "stage_private_hc",
    "start_agent",
    "stop_agents",
    "wait_until",
    "worker_log_tail",
]
