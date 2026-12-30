"""The loopback check keeps the job's proxy and bypasses it only for loopback.

Regression for runs 2026-10-30..11-06: the runner blanked every proxy name, so
the real Claude worker's cold ``uv run --with claude-agent-sdk`` resolve had no
route out of the CI container and hung in ``sdk-ready`` until the 60 s start
budget killed it (run 50549). These tests start no program.

2026-12-25: the scripted model may only be on this machine. Both of its names
are checked before a program starts, and a host that Magpie asked for fails the
run (the Magpie here is a stand-in that only writes its provider file).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest


RUNNER = Path(__file__).resolve().parents[4] / "contract/e2e/_terminal_agents.py"


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Any:
    spec = importlib.util.spec_from_file_location("loopback_proxy_route", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec.loader.exec_module(module)
    return module


def test_proxy_names_are_not_overridden(runner: Any) -> None:
    route = runner.loopback_no_proxy({"HTTPS_PROXY": "http://proxy:7896"})
    assert set(route) == {"NO_PROXY", "no_proxy"}


def test_loopback_hosts_lead_and_inherited_entries_survive(runner: Any) -> None:
    route = runner.loopback_no_proxy(
        {"NO_PROXY": "localhost, tailscale,.ts.net,127.0.0.1", "no_proxy": "ignored"}
    )
    assert route["NO_PROXY"] == "127.0.0.1,localhost,::1,tailscale,.ts.net"
    assert route["no_proxy"] == route["NO_PROXY"]


def test_lowercase_no_proxy_is_read_when_uppercase_is_absent(runner: Any) -> None:
    route = runner.loopback_no_proxy({"no_proxy": "forgejo"})
    assert route["NO_PROXY"] == "127.0.0.1,localhost,::1,forgejo"


def test_no_inherited_entries_still_bypasses_loopback(runner: Any) -> None:
    assert runner.loopback_no_proxy({})["NO_PROXY"] == "127.0.0.1,localhost,::1"


def test_the_scripted_model_applies_the_route_and_drops_foreign_settings(
    runner: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "magpie_binary", lambda: "/opt/magpie")
    daemon = SimpleNamespace(root=tmp_path, env={
        "PATH": "/usr/bin", "HTTPS_PROXY": "http://proxy:7896", "NO_PROXY": "forgejo",
        "ANTHROPIC_API_KEY": "real", "CLAUDE_CONFIG_DIR": "/real", "XDG_RUNTIME_DIR": "/run/user/1",
    })
    runner.ScriptedModel(daemon, SimpleNamespace()).__exit__(None)
    assert daemon.env["HTTPS_PROXY"] == "http://proxy:7896"
    assert daemon.env["NO_PROXY"] == "127.0.0.1,localhost,::1,forgejo"
    assert daemon.env["HOME"] == str(tmp_path / "user")
    assert daemon.env["XDG_RUNTIME_DIR"] == "/run/user/1"
    assert not {"ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR"} & set(daemon.env)


@pytest.fixture
def scripted(runner: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Build a scripted model over a stand-in Magpie; *stored* changes what that Magpie writes for a provider."""

    monkeypatch.setattr(runner, "magpie_binary", lambda: "/opt/magpie")

    def build(*, presets: str = "", stored: dict[str, Any] | None = None) -> Any:
        rows: list[dict[str, Any]] = []

        keys: list[str] = []

        class Magpie(runner.IsolatedMagpie):
            def start(self, timeout: float = 30) -> dict[str, Any]:
                return {}

            def models(self) -> list[str]:
                return [f"{row['id']}/{runner.MODEL}" for row in rows]

            def cli(self, *args: str) -> Any:
                if args[0] == "presets":
                    known = "anthropic deepseek openai openrouter synthetic " + presets
                    text = "".join(f"magpie provider add {name}\n" for name in known.split())
                    return SimpleNamespace(returncode=0, stdout=text)
                key = next(arg for arg in args if arg.startswith("key="))
                if key in keys:
                    return SimpleNamespace(returncode=1, stdout="", stderr="already added with that key")
                keys.append(key)
                rows.append({"id": args[2], "chat": args[3].removeprefix("url="), **(stored or {})})
                target = Path(self.env["XDG_CONFIG_HOME"]) / "magpie/providers.json"
                target.write_text(json.dumps({"providers": rows}), encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="")

        monkeypatch.setattr(runner, "IsolatedMagpie", Magpie)
        daemon = SimpleNamespace(root=tmp_path, env={"PATH": "/usr/bin"})
        provider = SimpleNamespace(port=4711, openai_base_url="http://127.0.0.1:4711/v1")
        return runner.ScriptedModel(daemon, provider)

    return build


def test_both_names_of_the_scripted_model_are_expected_on_its_port(scripted: Any) -> None:
    with scripted() as model:
        names = {name.partition("/")[0] for name in (model.name, model.other_name)}
        assert model._magpie.ports == dict.fromkeys(names, 4711)
        model._magpie.require_safe()


@pytest.mark.parametrize("suffix", ["", "-other"])
def test_a_name_that_is_a_preset_is_refused(runner: Any, scripted: Any, suffix: str) -> None:
    with pytest.raises(runner.UnsafeProvider, match="is a Magpie preset"):
        with scripted(presets=runner.UPSTREAM + suffix):
            raise AssertionError("a preset was offered as the scripted model")


@pytest.mark.parametrize("stored", [
    {"anthropic": "https://api.example.com"}, {"chat": "http://127.0.0.1:4712/v1"}, {"preset": "openai"},
], ids=["another-host", "another-port", "a-preset"])
def test_a_stored_address_that_is_not_the_script_is_refused(
    runner: Any, scripted: Any, stored: dict[str, Any]
) -> None:
    with pytest.raises(runner.UnsafeProvider):
        with scripted(stored=stored):
            raise AssertionError("the model was offered with an address outside")


def test_a_host_that_magpie_asked_for_fails_the_run(runner: Any, scripted: Any) -> None:
    with pytest.raises(runner.UnsafeProvider, match="api.example.com"):
        with scripted() as model:
            model._magpie.proxy.hosts.update({"models.dev", "api.example.com"})
