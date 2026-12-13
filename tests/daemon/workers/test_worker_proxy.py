"""The retired ``workerProxy`` setting and the ambient ``all_proxy`` fallback.

Decision record (owner 2026-11-27, provider-magpie design item 21; C2 2026-12-08):
- mobe no longer manages the upstream proxy of harness children.  The
  ``workerProxy.*`` settings, their per-launch read, the startup advisory, the
  ``status``/``ps`` block and the three ``WORKER_PROXY_*`` launch codes are
  deleted.  An old ``workerProxy`` section in settings.json is never read: it
  neither routes nor fails a launch, and no migration code touches it.
- The ambient proxy names and the ``all_proxy`` derivation stay as they were;
  they belong to the legacy unbound launch path and leave with it.  A bound
  launch already ignores the section (test_gateway_migration).

Every environment here is composed, never spawned: no network is touched.
"""

from __future__ import annotations
from tests.support.runtime._owned_applications import owned_applications as owned_applications

import importlib
import json
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.runtime.agent.home.environment import (
    NO_PROXY_ENVIRONMENT_NAMES,
    PROXY_ENVIRONMENT_NAMES,
    compose_worker_child_launch,
    derived_proxy_environment,
    whitelist_replacement_environment,
)
from mobe.core.app.application import compose_daemon_worker_launch
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import HarnessLaunchSpec
from mobe.core.runtime.harness.worker_channel import build_worker_channel

LEGACY_PROXY = "http://127.0.0.1:7896"
AMBIENT_PROXY = "http://10.9.9.9:3128"
KEEP_DIRECT = ".ts.net,code.example.com,127.0.0.1,localhost"
ALL_SIX_AMBIENT = {name: AMBIENT_PROXY for name in PROXY_ENVIRONMENT_NAMES}
ALL_NAMES = (*PROXY_ENVIRONMENT_NAMES, *NO_PROXY_ENVIRONMENT_NAMES)
WORKER_PROXY_KEYS = ("workerProxy.url", "workerProxy.vendors", "workerProxy.noProxy")


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return home


def _settings(home: Path, record: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(json.dumps(record), encoding="utf-8")


_OPEN_REGISTRIES: dict[Path, AgentRegistry] = {}


def _registry(tmp_path: Path) -> AgentRegistry:
    """One registry per test home: the agent is created once, closed after."""

    registry = _OPEN_REGISTRIES.get(tmp_path)
    if registry is None:
        registry = AgentRegistry(
            tmp_path / "state" / "agents.sqlite3",
            owner="new-owner",
            machine="proxy-node",
            mobe_home=_home(tmp_path),
        )
        registry.create("worker")
        _OPEN_REGISTRIES[tmp_path] = registry
    return registry


@pytest.fixture(autouse=True)
def _close_registries():
    yield
    while _OPEN_REGISTRIES:
        _OPEN_REGISTRIES.popitem()[1].close()


def _channel(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return build_worker_channel(
        actor="agent:proxy:node:worker",
        session_ref="sess-1",
        mobe_home=_home(tmp_path),
        state_dir=state,
        node_id="proxy-node",
        owner="new-owner",
    )


def _spec(harness: str, model_vendor: str | None) -> HarnessLaunchSpec:
    return HarnessLaunchSpec(
        harness=harness,
        name="worker",
        headless=True,
        model_provider=model_vendor,
    )


def _daemon_env(tmp_path: Path, spec: HarnessLaunchSpec, environ: dict) -> dict:
    """The environment the daemon's factory composes for one unbound launch."""

    launch = compose_daemon_worker_launch(
        registry=_registry(tmp_path),
        mobe_home=_home(tmp_path),
        spec=spec,
        channel=_channel(tmp_path),
        environ={"PATH": "/usr/bin:/bin", **environ},
    )
    return launch.environment.for_exec()


def _compose_env(tmp_path: Path, environ: dict) -> dict:
    return compose_worker_child_launch(
        registry=_registry(tmp_path),
        mobe_home=_home(tmp_path),
        channel=_channel(tmp_path),
        environ={"PATH": "/usr/bin:/bin", **environ},
        agent_name="worker",
    ).environment.for_exec()


def _whitelist_env(_tmp_path: Path, environ: dict) -> dict:
    return whitelist_replacement_environment({"PATH": "/usr/bin:/bin", **environ})


COMPOSITIONS = pytest.mark.parametrize(
    "compose", [_compose_env, _whitelist_env], ids=["compose", "whitelist"]
)


def _proxy_view(environment: dict) -> dict:
    return {name: environment[name] for name in ALL_NAMES if name in environment}


def test_an_http_all_proxy_alone_fills_the_four_scheme_names() -> None:
    assert derived_proxy_environment({"all_proxy": AMBIENT_PROXY}) == {
        "HTTPS_PROXY": AMBIENT_PROXY,
        "https_proxy": AMBIENT_PROXY,
        "HTTP_PROXY": AMBIENT_PROXY,
        "http_proxy": AMBIENT_PROXY,
    }
    assert derived_proxy_environment({"ALL_PROXY": AMBIENT_PROXY}) == {
        name: AMBIENT_PROXY
        for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
    }


def test_an_explicit_https_proxy_derives_nothing() -> None:
    assert (
        derived_proxy_environment(
            {"all_proxy": AMBIENT_PROXY, "https_proxy": "http://explicit:1"}
        )
        == {}
    )


@COMPOSITIONS
def test_a_socks_all_proxy_derives_nothing_but_passes_through(tmp_path, compose) -> None:
    socks = "socks5://127.0.0.1:7897"
    assert derived_proxy_environment({"all_proxy": socks}) == {}
    assert _proxy_view(compose(tmp_path, {"all_proxy": socks})) == {"all_proxy": socks}


@COMPOSITIONS
def test_incident_regression_all_proxy_alone_reaches_the_worker(tmp_path, compose) -> None:
    environment = compose(tmp_path, {"all_proxy": AMBIENT_PROXY})

    assert environment["HTTPS_PROXY"] == AMBIENT_PROXY
    assert environment["https_proxy"] == AMBIENT_PROXY
    assert environment["HTTP_PROXY"] == AMBIENT_PROXY
    assert environment["http_proxy"] == AMBIENT_PROXY
    assert environment["all_proxy"] == AMBIENT_PROXY


@COMPOSITIONS
def test_an_explicit_scheme_proxy_is_never_mixed_with_a_derived_one(
    tmp_path, compose
) -> None:
    environment = compose(
        tmp_path, {"all_proxy": AMBIENT_PROXY, "HTTPS_PROXY": "http://explicit:1"}
    )
    assert _proxy_view(environment) == {
        "all_proxy": AMBIENT_PROXY,
        "HTTPS_PROXY": "http://explicit:1",
    }


LEGACY_SECTIONS = pytest.mark.parametrize(
    "section",
    [
        {"url": LEGACY_PROXY},
        {"url": LEGACY_PROXY, "vendors": ["deepseek"], "noProxy": KEEP_DIRECT},
        {"url": "socks5://127.0.0.1:1"},
        {"vendors": "not-a-list", "url": LEGACY_PROXY},
        "not-an-object",
    ],
    ids=["url", "full", "bad-url", "bad-vendors", "not-object"],
)
LAUNCHES = pytest.mark.parametrize(
    ("harness", "vendor"),
    [("codex", None), ("claude", None), ("pi", "openai-codex"), ("pi", "deepseek"), ("pi", None)],
    ids=["codex", "claude", "pi-openai", "pi-deepseek", "pi-default"],
)
AMBIENTS = pytest.mark.parametrize(
    "ambient",
    [
        {},
        {"all_proxy": AMBIENT_PROXY},
        {**ALL_SIX_AMBIENT, "NO_PROXY": KEEP_DIRECT, "no_proxy": KEEP_DIRECT},
    ],
    ids=["none", "all-proxy", "all-six"],
)


@LEGACY_SECTIONS
@LAUNCHES
@AMBIENTS
def test_a_legacy_worker_proxy_section_changes_no_launch(
    tmp_path, section, harness, vendor, ambient
) -> None:
    spec = _spec(harness, vendor)
    _settings(_home(tmp_path), {"owner": "o"})
    expected = _daemon_env(tmp_path, spec, ambient)
    _settings(_home(tmp_path), {"owner": "o", "workerProxy": section})

    assert _daemon_env(tmp_path, spec, ambient) == expected


@pytest.mark.parametrize("key", WORKER_PROXY_KEYS)
def test_config_set_refuses_worker_proxy_keys(tmp_path, monkeypatch, key) -> None:
    from typer.testing import CliRunner

    import mobe.cli.runtime.entry as cli

    home = _home(tmp_path)
    _settings(home, {"owner": "o"})
    before = (home / "settings.json").read_bytes()
    monkeypatch.setenv("MOBE_HOME", str(home))

    result = CliRunner().invoke(cli.app, ["config", "set", key, LEGACY_PROXY, "--json"])

    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["code"] == "INVALID_CONFIGURATION"
    assert "unknown config key" in payload["error"]
    assert "workerProxy" not in payload["error"].split("supported:", 1)[1]
    assert (home / "settings.json").read_bytes() == before


def test_config_set_help_names_no_worker_proxy_key() -> None:
    from typer.testing import CliRunner

    import mobe.cli.runtime.entry as cli

    result = CliRunner().invoke(cli.app, ["config", "set", "--help"], env={"COLUMNS": "400"})

    assert result.exit_code == 0, result.output
    assert "workerProxy" not in result.output


def test_agent_start_declares_no_worker_proxy_code() -> None:
    spec = METHOD_REGISTRY.get("agent.start").spec  # type: ignore[union-attr]
    codes = {error.code for error in spec.errors}

    assert "HARNESS_CWD_MISSING" in codes
    assert not {code for code in codes if code.startswith("WORKER_PROXY_")}


def test_the_worker_proxy_surface_is_gone() -> None:
    import mobe.identity as identity

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.core.domain.cells.kinds.agent.state.worker_proxy")
    leftovers = sorted(
        name for name in dir(identity) if "worker_proxy" in name.lower() or "workerproxy" in name.lower()
    )
    assert leftovers == []
    assert "routed_proxy_environment" not in dir(
        importlib.import_module("mobe.core.runtime.agent.home.environment")
    )


@pytest.mark.parametrize(("method", "sibling"), [("ps", "forwarding"), ("ping", "forwarding")])
def test_ping_and_ps_carry_no_worker_proxy_block(tmp_path, method, sibling) -> None:
    from tests.daemon.delivery.origin.test_inbound_origin import _app

    app = _app(tmp_path)
    try:
        (app.mobe_home / "settings.json").write_text(
            json.dumps({"workerProxy": {"url": LEGACY_PROXY}}),
            encoding="utf-8",
        )
        payload = app.handle(method, {})
    finally:
        app._agent_session_domains.close(shutdown_hosts=False)
        app._inbox.close()

    assert sibling in payload
    assert "workerProxy" not in payload
