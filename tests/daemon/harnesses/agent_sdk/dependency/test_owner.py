"""The SDK download has one owner per daemon and never outlives it (#2237)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness import agent_sdk
from mobe.core.edge.adapters.harness.agent_sdk.dependency import RETRY_CAP_SECONDS
from mobe.core.edge.adapters.harness.agent_sdk.interface import (
    AgentSdkDependency,
    AgentSdkDependencyPending,
)
from tests.daemon.harnesses.agent_sdk.dependency.support import (
    FakeUv,
    process_is_gone,
    wait_for,
)


class _Log:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, object]]] = []

    def __call__(self, _level: str, _component: str, event: str, /, **fields: object) -> None:
        self.rows.append((event.removeprefix("agent_sdk.dependency."), fields))

    def named(self, event: str) -> list[dict[str, object]]:
        return [fields for name, fields in self.rows if name == event]


class _Clock:
    """Real time plus an offset the test moves to pass a retry pause."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


@pytest.fixture(name="uv")
def _uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeUv:
    return FakeUv(tmp_path, monkeypatch)


@pytest.fixture(name="owners")
def _owners():
    created: list[AgentSdkDependency] = []
    yield created
    for owner in created:
        assert owner.close()


def _pending(owner: AgentSdkDependency, wait_seconds: float = 0.0) -> str:
    with pytest.raises(AgentSdkDependencyPending) as raised:
        owner.prepare(wait_seconds)
    assert raised.value.start_deferred is True
    assert raised.value.start_precondition_failure is True
    return str(raised.value)


def test_ready_cache_is_checked_offline_once_and_never_downloaded(uv: FakeUv, owners) -> None:
    uv.fill_cache()
    log = _Log()
    owner = AgentSdkDependency(uv.cache, log=log)
    owners.append(owner)

    assert owner.prepare(0.0) is True
    assert owner.prepare(0.0) is False
    assert owner.prepare(30.0) is False

    assert len(uv.preparations(offline=True)) == 1
    assert uv.preparations(offline=False) == []
    assert log.rows == []


def test_check_and_download_resolve_what_the_worker_resolves(uv: FakeUv) -> None:
    worker = agent_sdk.sdk_worker_command(cache_dir=uv.cache)
    program = ("-c", "import claude_agent_sdk")
    download = agent_sdk.sdk_worker_command(cache_dir=uv.cache, program=program)
    check = agent_sdk.sdk_worker_command(cache_dir=uv.cache, program=program, offline=True)

    assert download == (*worker[:-1], *program)
    assert tuple(item for item in check if item != "--offline") == download


def test_a_removed_cache_is_checked_again(uv: FakeUv, owners) -> None:
    uv.fill_cache()
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    owner.prepare(0.0)

    (uv.cache / "sdk").unlink()
    uv.cache.rmdir()

    assert "正在下载依赖 claude-agent-sdk" in _pending(owner)
    assert len(uv.preparations(offline=True)) == 2


def test_all_callers_share_one_download(uv: FakeUv, owners) -> None:
    log = _Log()
    owner = AgentSdkDependency(uv.cache, log=log)
    owners.append(owner)
    results: list[bool] = []
    callers = [
        threading.Thread(target=lambda: results.append(owner.prepare(20.0))) for _ in range(4)
    ]
    for caller in callers:
        caller.start()
    wait_for(uv.downloads, "the download")
    assert "完成后自动启动" in _pending(owner)
    uv.finish_downloads()
    for caller in callers:
        caller.join(20.0)

    assert results == [True] * 4
    assert len(uv.downloads()) == 1
    [started] = log.named("download_started")
    [finished] = log.named("download_finished")
    assert started["version"] == finished["version"] == agent_sdk.AGENT_SDK_VERSION
    assert finished["elapsedMs"] >= 0


def test_a_failed_download_pauses_then_is_retried(uv: FakeUv, owners) -> None:
    log, clock = _Log(), _Clock()
    owner = AgentSdkDependency(uv.cache, log=log, clock=clock)
    owners.append(owner)
    uv.finish_downloads(broken=True)

    text = _pending(owner, 20.0)
    assert "失败" in text and "connection reset" in text
    assert "secret" not in text
    assert "秒后重试" in _pending(owner)
    assert len(uv.downloads()) == 1

    clock.offset += RETRY_CAP_SECONDS
    _pending(owner, 20.0)
    assert len(uv.downloads()) == 2
    failed = log.named("download_failed")
    assert [row["retryAfterSeconds"] for row in failed] == [5.0, 10.0]
    assert "secret" not in str(failed)

    uv.finish_downloads()
    clock.offset += RETRY_CAP_SECONDS
    assert owner.prepare(20.0) is True


def test_a_download_over_its_limit_is_stopped_and_reported(uv: FakeUv, owners) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log(), download_limit_seconds=0.5)
    owners.append(owner)

    assert "0.5 秒内没有完成" in _pending(owner, 20.0)
    wait_for(lambda: all(map(process_is_gone, uv.downloads())), "the child to end")


def test_close_stops_the_download_and_wakes_waiting_starts(uv: FakeUv) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    texts: list[str] = []
    waiting = threading.Thread(target=lambda: texts.append(_pending(owner, 600.0)))
    waiting.start()
    wait_for(uv.downloads, "the download")

    started = time.monotonic()
    assert owner.close()
    assert time.monotonic() - started < 5.0

    waiting.join(5.0)
    assert not waiting.is_alive()
    assert "daemon 正在停止" in texts[0]
    [child] = uv.downloads()
    assert process_is_gone(child)
    assert "daemon 正在停止" in _pending(owner)
    assert len(uv.downloads()) == 1


def test_bundled_bootstrap_never_calls_uv(
    uv: FakeUv, owners, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bootstrap = tmp_path / "bootstrap.py"
    bootstrap.touch()
    monkeypatch.setenv("MOBE_BUNDLED_SDK_BOOTSTRAP", str(bootstrap))
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)

    assert owner.prepare(0.0) is False
    assert uv.calls() == []


def test_missing_uv_stays_an_ordinary_start_failure(
    uv: FakeUv, owners, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)

    with pytest.raises(RuntimeError, match="uv is required") as raised:
        owner.prepare(0.0)
    assert not isinstance(raised.value, AgentSdkDependencyPending)


def test_child_environment_carries_the_network_but_no_identity(
    uv: FakeUv, owners, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv.fill_cache()
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("SSL_CERT_FILE", "/ca.pem")
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "MOBE_AGENT", "UV_INDEX_URL"):
        monkeypatch.setenv(name, "private")
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    owner.prepare(0.0)

    [call] = uv.calls()
    environment = call["env"]
    assert environment["HTTPS_PROXY"] == "http://127.0.0.1:9"
    assert environment["SSL_CERT_FILE"] == "/ca.pem"
    assert environment["XDG_CONFIG_HOME"] == str(uv.cache.parent.parent / "config")
    assert "private" not in environment.values()


def test_user_uv_configuration_is_the_second_choice(uv: FakeUv, owners, tmp_path: Path) -> None:
    configured = tmp_path / "user" / ".config" / "uv"
    configured.mkdir(parents=True)
    (configured / "uv.toml").touch()
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    uv.finish_downloads(broken=True)

    _pending(owner, 20.0)

    private = str(uv.cache.parent.parent / "config")
    assert [call["env"]["XDG_CONFIG_HOME"] for call in uv.preparations(offline=False)] == [
        private,
        str(configured.parent),
    ]
