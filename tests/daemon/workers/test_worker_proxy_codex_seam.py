"""The codex app-server seam, asserted on the env a spawned codex child receives.

Decision record (owner 2026-11-27, provider-magpie design item 21; C2 2026-12-08):
- ``workerProxy`` is retired.  A home that still carries the section must hand
  the codex child exactly the daemon's ambient proxy names, for every vendor,
  while the client's provider delta (the resolved DeepSeek key) still reaches
  the child.  Checked on the environment the real spawn path hands to a real
  child, never an intermediate return value; the daemon environment carries
  all eight proxy names so "unchanged" cannot pass because nothing was set.
"""

from __future__ import annotations
from mobe.core.app.application.wiring.delivery_hooks import recorded_codex_versions

import asyncio
import json
import stat
import sys
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.runtime.agent.home.environment import (
    NO_PROXY_ENVIRONMENT_NAMES,
    PROXY_ENVIRONMENT_NAMES,
)
from mobe.core.app.application import compose_daemon_worker_launch
from mobe.kernel import HarnessLaunchSpec
from mobe.core.edge.adapters.harness.codex.client import CodexAppServerClient
from mobe.core.runtime.harness.worker_channel import build_worker_channel

LEGACY_PROXY = "http://127.0.0.1:7896"
AMBIENT_PROXY = "http://10.9.9.9:3128"
KEEP_DIRECT = ".ts.net,code.example.com,127.0.0.1,localhost"
ALL_EIGHT = (*PROXY_ENVIRONMENT_NAMES, *NO_PROXY_ENVIRONMENT_NAMES)
HOME_KEY = "SENTINEL-SEAM-KEY"

AMBIENT = {
    **{name: AMBIENT_PROXY for name in PROXY_ENVIRONMENT_NAMES},
    **{name: "ambient.example" for name in NO_PROXY_ENVIRONMENT_NAMES},
}


def _env_dumping_codex(dump: Path) -> str:
    return (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(dump)!r}, 'w', encoding='utf-8') as handle:\n"
        "    json.dump(dict(os.environ), handle)\n"
        "sys.exit(3)\n"
    )


@pytest.fixture
def seam(tmp_path: Path):
    home = tmp_path / "mobe-home"
    home.mkdir()
    (home / "settings.json").write_text(
        json.dumps({"workerProxy": {"url": LEGACY_PROXY, "noProxy": KEEP_DIRECT}}),
        encoding="utf-8",
    )
    user_home = tmp_path / "user-home"
    auth = user_home / ".pi" / "agent" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(
        json.dumps({"deepseek": {"type": "api_key", "key": HOME_KEY}}),
        encoding="utf-8",
    )
    state = tmp_path / "state"
    state.mkdir()
    dump = tmp_path / "child-env.json"
    fake = tmp_path / "codex"
    fake.write_text(_env_dumping_codex(dump), encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    registry = AgentRegistry(
        state / "agents.sqlite3",
        owner="new-owner",
        machine="seam-node",
        mobe_home=home,
    )
    registry.create("worker")
    channel = build_worker_channel(
        actor="agent:seam:node:worker",
        session_ref="sess-1",
        mobe_home=home,
        state_dir=state,
        node_id="seam-node",
        owner="new-owner",
    )
    daemon_environ = {"PATH": "/usr/bin:/bin", "HOME": str(user_home), **AMBIENT}

    def child_env(model_vendor: str | None) -> tuple[dict, dict]:
        spec = HarnessLaunchSpec(
            harness="codex", name="worker", headless=True, model_provider=model_vendor
        )
        launch = compose_daemon_worker_launch(
            registry=registry,
            mobe_home=home,
            spec=spec,
            channel=channel,
            environ=daemon_environ,
        )
        client = CodexAppServerClient(
            spec, command=(str(fake),), complete_launch=launch, 
        recorded_codex_versions=recorded_codex_versions)
        dump.unlink(missing_ok=True)

        async def spawn() -> None:
            try:
                await client.__aenter__()
            except Exception:  # noqa: BLE001 - the fake child exits at once
                pass
            finally:
                process = client._process
                if process is not None and process.returncode is None:
                    process.kill()
                    await process.wait()

        asyncio.run(spawn())
        assert dump.exists(), "the codex child was never spawned"
        return json.loads(dump.read_text(encoding="utf-8")), launch.environment.for_exec()

    yield child_env
    registry.close()


@pytest.mark.parametrize("vendor", ["deepseek", "openai"])
def test_seam_legacy_section_leaves_the_ambient_proxy_view(seam, vendor) -> None:
    child, launch = seam(vendor)
    assert len(ALL_EIGHT) == 8 and all(AMBIENT.get(name) for name in ALL_EIGHT)
    assert {n: child.get(n) for n in ALL_EIGHT} == AMBIENT
    assert {n: launch.get(n) for n in ALL_EIGHT} == AMBIENT


def test_seam_provider_delta_still_reaches_the_deepseek_child(seam) -> None:
    child, launch = seam("deepseek")
    assert "DEEPSEEK_API_KEY" not in launch
    assert child["DEEPSEEK_API_KEY"] == HOME_KEY


def test_seam_openai_child_gets_no_deepseek_key(seam) -> None:
    child, _launch = seam("openai")
    assert "DEEPSEEK_API_KEY" not in child
