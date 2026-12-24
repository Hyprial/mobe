"""One daemon text for a start that lacks the SDK, on every surface (#2237)."""

from __future__ import annotations

import pytest

from mobe.core.runtime.ports.interface import SdkNotDownloadedError
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix

_TEXT = f"{SdkNotDownloadedError.MARK}，请先运行：\n'/a b/uv' run --cache-dir '/{'long/' * 80}' --version"


def _start(app, lifecycle_host, tmp_path, error):
    launches = []

    def fail(spec):
        launches.append(spec)
        raise error

    lifecycle_host(fail)
    response = _wire_af_unix(
        app, "agent.start", {"name": "worker", "harness": "claude", "mode": "headless", "cwd": str(tmp_path)}
    )
    row, = _wire_af_unix(app, "agent.list", {})["result"]["agents"]
    return response["error"], row.get("startupFailure"), len(launches)


def test_the_start_answer_and_the_agent_list_show_the_same_text_after_one_launch(
    app, pinned_binary, lifecycle_host, tmp_path
):
    error, listed, launches = _start(app, lifecycle_host, tmp_path, SdkNotDownloadedError(_TEXT))
    assert (error["code"], error["message"]) == ("HARNESS_START_FAILED", _TEXT)
    assert (listed["code"], listed["message"]) == ("HARNESS_START_FAILED", _TEXT)
    assert launches == 1


@pytest.mark.parametrize("error", [
    TimeoutError("harness start did not complete within 60s"),
    RuntimeError(f"worker said: {SdkNotDownloadedError.MARK} secret=do-not-display"),
], ids=["timeout", "program-output"])
def test_other_failures_keep_their_retry_and_never_show_the_text(
    app, pinned_binary, lifecycle_host, tmp_path, error
):
    answered, listed, launches = _start(app, lifecycle_host, tmp_path, error)
    assert launches > 1
    assert not answered["message"].startswith(SdkNotDownloadedError.MARK)
    assert SdkNotDownloadedError.MARK not in str(listed)
