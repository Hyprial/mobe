"""What a start that waits for the SDK, or lacks it, says on every surface (#2237)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.runtime.ports.interface import SdkDownloadPending, SdkNotDownloadedError
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix

_TEXT = f"{SdkNotDownloadedError.MARK}：下载超时。请检查网络后手动启动"


def _start(app, lifecycle_host, tmp_path, error):
    launches = []

    def fail(spec):
        launches.append(spec)
        raise error

    lifecycle_host(fail)
    response = _wire_af_unix(
        app, "agent.start", {"name": "worker", "harness": "claude", "mode": "headless", "cwd": str(tmp_path)}
    )
    return response, len(launches)


def _listed(app):
    row, = _wire_af_unix(app, "agent.list", {})["result"]["agents"]
    return row.get("startupFailure")


def test_the_start_answer_and_the_agent_list_show_the_same_text_after_one_launch(
    app, pinned_binary, lifecycle_host, tmp_path
):
    response, launches = _start(app, lifecycle_host, tmp_path, SdkNotDownloadedError(_TEXT))
    listed = _listed(app)
    assert (response["error"]["code"], response["error"]["message"]) == ("HARNESS_START_FAILED", _TEXT)
    assert (listed["code"], listed["message"]) == ("HARNESS_START_FAILED", _TEXT)
    assert launches == 1


def test_a_start_that_waits_for_the_download_is_accepted_and_says_so(
    app, pinned_binary, lifecycle_host, tmp_path
):
    pending = SdkDownloadPending(SimpleNamespace(running=True, failure=None))
    response, launches = _start(app, lifecycle_host, tmp_path, pending)
    assert "error" not in response, response
    assert response["result"]["readiness"] == "unconfirmed"
    assert str(pending) in response["result"]["warnings"]
    assert _listed(app)["message"] == str(pending)
    assert launches == 1


def test_the_page_knows_the_marks_of_both_texts():
    page = Path(__file__).parents[6] / "gui/src/features/agents/impl/api/agent-writes.ts"
    source = page.read_text(encoding="utf-8")
    for error in (SdkDownloadPending, SdkNotDownloadedError):
        assert f"message.startsWith('{error.MARK}')" in source


@pytest.mark.parametrize("error", [
    TimeoutError("harness start did not complete within 60s"),
    RuntimeError(f"worker said: {SdkNotDownloadedError.MARK} secret=do-not-display"),
], ids=["timeout", "program-output"])
def test_other_failures_keep_their_retry_and_never_show_the_text(
    app, pinned_binary, lifecycle_host, tmp_path, error
):
    response, launches = _start(app, lifecycle_host, tmp_path, error)
    assert launches > 1
    assert not response["error"]["message"].startswith(SdkNotDownloadedError.MARK)
    assert SdkNotDownloadedError.MARK not in str(_listed(app))
