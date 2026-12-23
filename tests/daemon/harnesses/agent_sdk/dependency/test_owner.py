"""The SDK download has one owner per daemon and never outlives it (#2237)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness import agent_sdk
from mobe.core.edge.adapters.harness.agent_sdk import dependency
from mobe.core.edge.adapters.harness.agent_sdk.interface import (
    AgentSdkDependency,
    AgentSdkDependencyFailed,
    AgentSdkDependencyPending,
)
from mobe.kernel import Logger
from tests.daemon.harnesses.agent_sdk.dependency.support import (
    DISK_FULL,
    FakeUv,
    process_is_gone,
    wait_for,
)


_FIRST_PAUSE = 30.0
_SECOND_PAUSE = 120.0
_ROUND = 2 * 60 * 60.0


class _Log:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, object]]] = []

    def __call__(self, _level: str, _component: str, event: str, /, **fields: object) -> None:
        self.rows.append((event.removeprefix("daemon.agent_sdk."), fields))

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


def _ended(owner: AgentSdkDependency, wait_seconds: float = 0.0) -> str:
    with pytest.raises(AgentSdkDependencyFailed) as raised:
        owner.prepare(wait_seconds)
    assert raised.value.permanent_start_failure is True
    assert raised.value.start_precondition_failure is True
    assert not getattr(raised.value, "start_deferred", False)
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
        threading.Thread(target=lambda: results.append(owner.prepare(20.0))) for _ in range(2)
    ]
    for caller in callers:
        caller.start()
    wait_for(uv.downloads, "the download")
    assert "完成后自动启动" in _pending(owner)
    uv.finish_downloads()
    for caller in callers:
        caller.join(20.0)

    assert results == [True] * 2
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
    assert "，第 1 次未成功，30 秒后重试：网络错误" in text
    assert not any(hidden in text for hidden in ("失败", "secret", "files.example"))
    clock.offset += _FIRST_PAUSE - 5.0
    assert "秒后重试" in _pending(owner, 20.0)
    assert len(uv.downloads()) == 1

    clock.offset += 5.0
    assert "，第 2 次未成功，120 秒后重试：" in _pending(owner, 20.0)
    assert len(uv.downloads()) == 2
    failed = log.named("download_failed")
    assert [row["retryAfterSeconds"] for row in failed] == [_FIRST_PAUSE, _SECOND_PAUSE]
    assert "files.example" in str(failed) and "secret" not in str(failed)

    uv.finish_downloads()
    clock.offset += _SECOND_PAUSE
    assert owner.prepare(20.0) is True


def _spend_round(uv: FakeUv, owner: AgentSdkDependency, clock: _Clock) -> str:
    """Let every attempt of the running round fail and return the last text."""

    uv.finish_downloads(broken=True)
    for pause in (_FIRST_PAUSE, _SECOND_PAUSE):
        assert "秒后重试" in _pending(owner, 20.0)
        clock.offset += pause
    return _ended(owner, 20.0)


def test_a_round_ends_after_three_attempts(uv: FakeUv, owners) -> None:
    log, clock = _Log(), _Clock()
    owner = AgentSdkDependency(uv.cache, log=log, clock=clock)
    owners.append(owner)

    text = _spend_round(uv, owner, clock)
    assert text.endswith("失败，请手动启动：网络错误")
    assert not any(hidden in text for hidden in ("重试", "secret", "files.example"))

    uv.finish_downloads()
    for _ in range(5):
        clock.offset += _ROUND
        assert _ended(owner) == _ended(owner, 20.0) == text
    assert len(uv.downloads()) == 3
    assert len(uv.preparations(offline=True)) == 1
    failed = log.named("download_failed")
    assert [row["retryAfterSeconds"] for row in failed] == [_FIRST_PAUSE, _SECOND_PAUSE, None]
    assert len(log.rows) == 6


def test_a_renewed_round_has_every_attempt_again(uv: FakeUv, owners) -> None:
    clock = _Clock()
    owner = AgentSdkDependency(uv.cache, log=_Log(), clock=clock)
    owners.append(owner)
    _spend_round(uv, owner, clock)

    owner.renew()
    assert "请手动启动" in _spend_round(uv, owner, clock)
    assert len(uv.downloads()) == 6
    assert len(uv.preparations(offline=True)) == 2

    owner.renew()
    uv.finish_downloads()
    assert owner.prepare(20.0) is True
    assert len(uv.downloads()) == 7


def test_a_running_round_is_joined_not_renewed(uv: FakeUv, owners) -> None:
    clock = _Clock()
    owner = AgentSdkDependency(uv.cache, log=_Log(), clock=clock)
    owners.append(owner)
    _pending(owner)
    wait_for(uv.downloads, "the download")
    owner.renew()
    assert "正在下载" in _pending(owner)

    uv.finish_downloads(broken=True)
    assert "30 秒后重试" in _pending(owner, 20.0)
    owner.renew()
    assert "秒后重试" in _pending(owner)
    assert len(uv.downloads()) == 1
    clock.offset += _FIRST_PAUSE
    assert "120 秒后重试" in _pending(owner, 20.0)
    owner.renew()
    clock.offset += _SECOND_PAUSE
    assert "请手动启动" in _ended(owner, 20.0)
    assert len(uv.downloads()) == 3


def test_a_round_ends_two_hours_after_it_began(uv: FakeUv, owners) -> None:
    clock = _Clock()
    owner = AgentSdkDependency(uv.cache, log=_Log(), clock=clock)
    owners.append(owner)
    uv.finish_downloads(broken=True)
    assert "30 秒后重试" in _pending(owner, 20.0)

    clock.offset += _ROUND
    text = _ended(owner)
    assert text.endswith("失败，请手动启动：网络错误")
    assert len(uv.downloads()) == 1


def test_a_round_that_ran_out_unnoticed_is_renewed(uv: FakeUv, owners) -> None:
    clock = _Clock()
    owner = AgentSdkDependency(uv.cache, log=_Log(), clock=clock)
    owners.append(owner)
    uv.finish_downloads(broken=True)
    _pending(owner, 20.0)
    clock.offset += _ROUND

    owner.renew()
    assert "30 秒后重试" in _pending(owner, 20.0)
    assert len(uv.preparations(offline=True)) == 2


def test_a_running_download_gets_only_the_rest_of_the_round(uv: FakeUv, owners) -> None:
    clock = _Clock()
    owner = AgentSdkDependency(uv.cache, log=_Log(), clock=clock)
    owners.append(owner)
    uv.finish_downloads(broken=True)
    _pending(owner, 20.0)
    (uv.control / "release").unlink()
    clock.offset += _ROUND - 3.0

    started = time.monotonic()
    text = _ended(owner, 20.0)
    assert time.monotonic() - started < 5.0
    assert text.endswith("失败，请手动启动：下载超时")
    assert len(uv.downloads()) == 2


def _uv_error(*causes: str) -> str:
    return "\n  cause: ".join(("error: Failed to fetch: https://index.example/simple/x/", *causes))


_CONNECT = (
    "error sending request for url (https://index.example/simple/x/)",
    "client error (Connect)",
)


@pytest.mark.parametrize(
    ("text", "label"),
    [
        (DISK_FULL, "磁盘空间不足"),
        ("error: x\n  cause: failed to write: Disk quota exceeded (os error 122)", "磁盘空间不足"),
        (
            "error: x\n  cause: There is not enough space on the disk. (os error 112)",
            "磁盘空间不足",
        ),
        (
            "error: Could not acquire lock\n  cause: Could not create temporary file\n"
            '  cause: Permission denied (os error 13) at path "/ro/cache/.tmpsVC9uk"',
            "没有权限",
        ),
        (
            "error: Failed to initialize cache at `/ro/cache`\n"
            "  cause: failed to create directory `/ro/cache`: Read-only file system (os error 30)",
            "没有权限",
        ),
        ("error: x\n  cause: Access is denied. (os error 5)", "没有权限"),
        (
            _uv_error(*_CONNECT, "invalid peer certificate: UnknownIssuer")
            + "\n\nhint: Consider enabling use of system TLS certificates",
            "证书校验失败",
        ),
        (_uv_error(*_CONNECT, "tunnel error: proxy authorization required"), "代理拒绝访问"),
        (
            _uv_error(
                "HTTP status client error (407 Proxy Authentication Required)"
                " for url (http://index.example/simple/x/)"
            ),
            "代理拒绝访问",
        ),
    ],
)
def test_an_error_no_retry_can_mend_ends_the_round_at_once(
    uv: FakeUv, owners, text: str, label: str
) -> None:
    log = _Log()
    owner = AgentSdkDependency(uv.cache, log=log)
    owners.append(owner)
    uv.finish_downloads(broken=True, text=text)

    message = _ended(owner, 20.0)
    assert message.endswith(f"失败，请手动启动：{label}")
    assert len(uv.downloads()) == 1
    [failed] = log.named("download_failed")
    assert failed["retryAfterSeconds"] is None


@pytest.mark.parametrize(
    "text",
    [
        _uv_error(*_CONNECT, "tcp connect error", "Connection refused (os error 111)"),
        _uv_error(*_CONNECT, "tcp connect error", "Permission denied (os error 13)"),
        _uv_error(*_CONNECT, "dns error", "failed to lookup address information"),
        _uv_error(*_CONNECT, "tunnel error: unsuccessful"),
        _uv_error("HTTP status server error (503 Service Unavailable) for url (https://x/)"),
        _uv_error("HTTP status server error (503) for url (https://x/invalid peer certificate:)"),
        "error: No solution found when resolving `--with` dependencies\n\n"
        "hint: An index (http://x/simple) returned a 403 Forbidden error.",
        "warning: Failed to write cache: Permission denied (os error 13)\n"
        + _uv_error(*_CONNECT, "operation timed out"),
        "No space left on device (os error 28)",
        "error: x\n  cause: Host is down (os error 112)",
        "error: x\n  cause: Input/output error (os error 5)",
    ],
)
def test_an_error_that_is_not_recognised_is_tried_again(uv: FakeUv, owners, text: str) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    uv.finish_downloads(broken=True, text=text)

    message = _pending(owner, 20.0)
    assert "，第 1 次未成功，30 秒后重试：" in message
    assert message.endswith(("：网络错误", "：未知原因"))


@pytest.mark.parametrize(
    ("printed", "logged"),
    [
        ("https://user:secret@files.example:8443/private/pkg.whl?token=abc#top", "https://files.example"),
        ("for url (https://files.example/private/), then", "for url (https://files.example), then"),
        ("`http://proxy.example:3128` refused", "`http://proxy.example` refused"),
        ("http://[::1]:3141/simple", "http://[::1]"),
        ("/srv/people/alice/.cache/uv", "~/.cache/uv"),
        ("`/home/bob/.cache/uv` and /Users/bob/uv", "`~/.cache/uv` and ~/uv"),
        ("/root/.cache/uv", "~/.cache/uv"),
        (r"C:\Users\Bob Smith\AppData\uv", r"~\AppData\uv"),
        ("/srv/people/alicette/uv", "/srv/people/alicette/uv"),
        ("password=hunter2", "password=[REDACTED]"),
    ],
)
def test_the_log_names_the_host_but_neither_paths_of_urls_nor_a_home(
    uv: FakeUv, owners, monkeypatch: pytest.MonkeyPatch, printed: str, logged: str
) -> None:
    monkeypatch.setenv("HOME", "/srv/people/alice")
    log = _Log()
    owner = AgentSdkDependency(uv.cache, log=log)
    owners.append(owner)
    uv.finish_downloads(broken=True, text=f"error: {printed}")

    _pending(owner, 20.0)
    [failed] = log.named("download_failed")
    assert failed["reason"] == f"未知原因：error: {logged}"


def test_the_cut_of_a_long_log_line_leaves_no_part_of_a_home(
    uv: FakeUv, owners
) -> None:
    log = _Log()
    owner = AgentSdkDependency(uv.cache, log=log)
    owners.append(owner)
    uv.finish_downloads(broken=True, text="error: " + "/home/somebody/x " * 60)

    _pending(owner, 20.0)
    [failed] = log.named("download_failed")
    assert "somebody" not in str(failed["reason"]) and str(failed["reason"]).endswith("~/x")


@pytest.mark.parametrize("last", ["same", "network"])
def test_a_round_ends_at_once_only_if_no_configuration_can_work(
    uv: FakeUv, owners, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    configured = tmp_path / "user" / ".config" / "uv"
    configured.mkdir(parents=True)
    (configured / "uv.toml").touch()
    reasons = iter(
        ["error: not cached"] * 2 + [DISK_FULL, DISK_FULL if last == "same" else "connection reset"]
    )

    async def fail(*_args: object) -> str:
        return next(reasons)

    monkeypatch.setattr(AgentSdkDependency, "_run_child", fail)
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    (_ended if last == "same" else _pending)(owner, 20.0)


def test_a_download_over_its_limit_is_stopped_and_reported(uv: FakeUv, owners) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log(), download_limit_seconds=0.5)
    owners.append(owner)

    assert "30 秒后重试：下载超时" in _pending(owner, 20.0)
    wait_for(lambda: all(map(process_is_gone, uv.downloads())), "the child to end")


@pytest.mark.parametrize("step", ["check", "download"])
def test_both_configurations_share_one_limit(
    uv: FakeUv, owners, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    configured = tmp_path / "user" / ".config" / "uv"
    configured.mkdir(parents=True)
    (configured / "uv.toml").touch()
    limits: list[float] = []

    async def slow_failure(_self, _command, _environment, _group, limit: float) -> str:
        limits.append(limit)
        await asyncio.sleep(0.6)
        return "refused"

    monkeypatch.setattr(AgentSdkDependency, "_run_child", slow_failure)
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    failure = owner._first_success((step,), owner._environments(), 1.0)
    assert (failure.reason, failure.detail) == ("未知原因", "refused")
    assert limits == [pytest.approx(1.0, abs=0.1), pytest.approx(0.4, abs=0.2)]


def test_a_stuck_download_with_two_configurations_ends_at_one_limit(
    uv: FakeUv, owners, tmp_path: Path
) -> None:
    configured = tmp_path / "user" / ".config" / "uv"
    configured.mkdir(parents=True)
    (configured / "uv.toml").touch()
    uv.hold_checks()
    owner = AgentSdkDependency(
        uv.cache, log=_Log(), check_limit_seconds=1.0, download_limit_seconds=1.5
    )
    owners.append(owner)

    started = time.monotonic()
    assert "30 秒后重试：下载超时" in _pending(owner, 20.0)
    elapsed = time.monotonic() - started
    assert 2.5 <= elapsed < 4.0
    assert len(uv.preparations(offline=True)) == 1
    assert len(uv.preparations(offline=False)) == 1


def test_only_two_starts_await_a_download(uv: FakeUv, owners) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    uv.hold_checks()
    ready: list[bool] = []
    refused: list[AgentSdkDependencyPending] = []

    def start() -> None:
        try:
            ready.append(owner.prepare(20.0))
        except AgentSdkDependencyPending as error:
            refused.append(error)

    callers = [threading.Thread(target=start) for _ in range(4)]
    for caller in callers:
        caller.start()
    time.sleep(0.3)
    assert refused == []
    uv.release_checks()
    wait_for(lambda: len(refused) == 2, "the starts that do not wait")
    assert {str(error).rsplit("，", 1)[1] for error in refused} == {"完成后自动启动"}
    assert {error.first_start_message.rsplit("，", 1)[1] for error in refused} == {
        "完成后请再次启动"
    }
    uv.finish_downloads()
    for caller in callers:
        caller.join(20.0)
    assert ready == [True, True]


def test_automatic_starts_share_one_short_wait_for_a_stuck_check(uv: FakeUv, owners) -> None:
    uv.fill_cache()
    uv.hold_checks()
    owner = AgentSdkDependency(uv.cache, log=_Log(), automatic_check_wait_seconds=0.3)
    owners.append(owner)

    started = time.monotonic()
    assert _pending(owner).startswith("正在检查依赖 claude-agent-sdk")
    first = time.monotonic() - started
    for _ in range(4):
        _pending(owner)
    assert 0.3 <= first < 2.0
    assert time.monotonic() - started - first < 0.2

    explicit: list[bool] = []
    caller = threading.Thread(target=lambda: explicit.append(owner.prepare(0.1)))
    caller.start()
    caller.join(0.5)
    assert caller.is_alive()
    uv.release_checks()
    caller.join(20.0)

    assert explicit == [True]
    assert len(uv.preparations(offline=True)) == 1
    assert uv.downloads() == []


@pytest.mark.parametrize("before", [0, 1], ids=["check", "download"])
def test_an_unexpected_error_ends_one_step_only(
    uv: FakeUv, owners, monkeypatch: pytest.MonkeyPatch, before: int
) -> None:
    log, clock, created = _Log(), _Clock(), []
    create = dependency.create_owned_process_group

    def refuse(**options: object):
        created.append(options)
        if len(created) == before + 1:
            raise OSError("no process group")
        return create(**options)

    monkeypatch.setattr(dependency, "create_owned_process_group", refuse)
    owner = AgentSdkDependency(uv.cache, log=log, clock=clock)
    owners.append(owner)

    uv.finish_downloads()
    if before:
        assert "30 秒后重试：未知原因" in _pending(owner, 20.0)
        clock.offset += _FIRST_PAUSE
    assert owner.prepare(20.0) is True
    assert [row["reason"] for row in log.named("download_failed")] == [
        "未知原因：OSError: no process group"
    ] * before
    assert len(uv.downloads()) == 1


def test_a_first_start_is_told_to_start_again(uv: FakeUv, owners) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    with pytest.raises(AgentSdkDependencyPending) as downloading:
        owner.prepare(0.0)
    uv.finish_downloads(broken=True)
    with pytest.raises(AgentSdkDependencyPending) as failed:
        owner.prepare(20.0)

    assert str(downloading.value).endswith("，完成后自动启动")
    assert downloading.value.first_start_message.endswith("，下载在后台继续，完成后请再次启动")
    assert "未成功，30 秒后重试：" in str(failed.value)
    assert "未成功，请在 30 秒后再次启动：" in failed.value.first_start_message


def test_a_caller_is_asked_before_a_download_runs_for_it(uv: FakeUv, owners) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    asked: list[int] = []

    def answer(allowed: bool):
        def ask(reason: str) -> bool:
            assert reason == "上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动"
            asked.append(len(uv.downloads()))
            return allowed

        return ask

    for _ in range(2):
        with pytest.raises(AgentSdkDependencyPending, match="正在下载依赖"):
            owner.prepare(20.0, answer(False))
    assert uv.downloads() == []
    with pytest.raises(AgentSdkDependencyPending):
        owner.prepare(0.0, answer(True))
    wait_for(uv.downloads, "the download")
    with pytest.raises(AgentSdkDependencyPending):
        owner.prepare(0.0, answer(True))
    assert asked == [0, 0, 0, 1]
    uv.finish_downloads()
    assert owner.prepare(20.0, answer(True)) is True
    assert owner.prepare(20.0, answer(True)) is False
    assert len(asked) == 5


def test_nobody_is_asked_without_a_download(uv: FakeUv, owners) -> None:
    uv.fill_cache()
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)

    assert owner.prepare(0.0, lambda _reason: pytest.fail("no download is needed")) is True


def test_nobody_is_asked_after_the_round_ended(uv: FakeUv, owners) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    uv.finish_downloads(broken=True, text=DISK_FULL)
    _ended(owner, 20.0)

    with pytest.raises(AgentSdkDependencyFailed):
        owner.prepare(20.0, lambda _reason: pytest.fail("nothing is downloaded"))


_SECRETS = (
    "error: Failed to fetch: `https://user:secret@files.example/secret.whl`\n"
    "  cause: proxy http://user:secret@proxy.example:3128 answered\n"
    "  cause: token=secret in `/home/secret/.cache/uv` and C:\\Users\\secret\\uv\n"
    "  cause: "
)


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        ("No space left on device (os error 28)", "磁盘空间不足"),
        ("Permission denied (os error 13)", "没有权限"),
        ("invalid peer certificate: UnknownIssuer", "证书校验失败"),
        ("tunnel error: proxy authorization required", "代理拒绝访问"),
        ("tcp connect error", "网络错误"),
    ],
)
def test_a_reason_for_users_holds_nothing_uv_printed(
    uv: FakeUv, owners, cause: str, reason: str
) -> None:
    log = _Log()
    owner = AgentSdkDependency(uv.cache, log=log)
    owners.append(owner)
    uv.finish_downloads(broken=True, text=_SECRETS + cause)

    with pytest.raises((AgentSdkDependencyPending, AgentSdkDependencyFailed)) as raised:
        owner.prepare(20.0)
    assert str(raised.value).rsplit("：", 1)[1] == reason
    shown = f"{raised.value}{vars(raised.value)}"
    assert not any(part in shown for part in ("secret", "example", "://", "/home", "Users"))
    assert "user:secret@" not in str(log.rows)


@pytest.mark.parametrize("text", ["error: secret at /home/secret", "secret", ""])
def test_an_unknown_error_is_not_quoted(uv: FakeUv, owners, text: str) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    owners.append(owner)
    uv.finish_downloads(broken=True, text=text)
    assert _pending(owner, 20.0).endswith("秒后重试：未知原因")


def test_event_names_survive_the_daemon_log(uv: FakeUv, tmp_path: Path) -> None:
    logger, clock = Logger.daemon(tmp_path / "state", name="node-1"), _Clock()

    def log(level: str, component: str, event: str, /, **fields: object) -> None:
        logger.bind(component=component).log(level, event, **fields)

    owner = AgentSdkDependency(uv.cache, log=log, clock=clock)
    uv.finish_downloads(broken=True)
    _pending(owner, 20.0)
    uv.finish_downloads()
    clock.offset += _FIRST_PAUSE
    assert owner.prepare(20.0) is True
    assert owner.close()
    (uv.cache / "sdk").unlink()
    (uv.control / "release").unlink()
    interrupted = AgentSdkDependency(uv.cache, log=log)
    _pending(interrupted)
    assert interrupted.close()

    rows = [json.loads(line) for line in logger.path.read_text("utf-8").splitlines()]
    assert [row["event"] for row in rows] == [
        f"daemon.agent_sdk.download_{outcome}"
        for outcome in ("started", "failed", "started", "finished", "started", "stopped")
    ]
    assert "connection reset" in rows[1]["reason"]


def test_close_returns_in_time_when_the_child_does_not_end(uv: FakeUv) -> None:
    owner = AgentSdkDependency(uv.cache, log=_Log())
    _pending(owner)
    wait_for(uv.downloads, "the download")
    group, release = owner._group, threading.Event()
    owner._group = SimpleNamespace(force_close=lambda: release.wait(20.0))
    try:
        started = time.monotonic()
        assert owner.close(0.2) is False
        assert owner.close(0.2) is False
        assert time.monotonic() - started < 1.5
    finally:
        release.set()
        owner._group = group
        assert owner.close()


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
