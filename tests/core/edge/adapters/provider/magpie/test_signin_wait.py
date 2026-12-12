"""``MagpieAccounts.status`` with a wait: the daemon parks, the client does not poll.

The wait answers at a terminal state, when the verification URL or user code
differs from the first read of this wait, or when the wait runs out; a cancelled
request ends it at once.
"""

import threading
import time

import pytest

from mobe.core.edge.adapters.provider.magpie import accounts as accounts_module
from mobe.core.edge.adapters.provider.magpie.accounts import MagpieAccounts
from mobe.core.edge.adapters.provider.magpie.grants import MagpieMutationPolicy
from mobe.kernel import RequestCancellation, request_cancellation

URL = "https://example.test/device"


def row(state, **extra):
    return {"id": "flow-1", "state": state, **extra}


class Reads:
    """Answer each ``signin/flow-1`` read from a queue; the last answer repeats."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.paths = []

    def request(self, path, body=None):
        assert body is None
        self.paths.append(path)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@pytest.fixture(autouse=True)
def short_slice(monkeypatch):
    monkeypatch.setattr(accounts_module, "_WAIT_SLICE_SECONDS", 0.01)


@pytest.fixture
def policy(tmp_path):
    return MagpieMutationPolicy(tmp_path / "state" / "gateway-ledger.json")


def test_without_a_wait_one_read_answers(policy):
    reads = Reads(row("installing"), row("waiting", url=URL))

    assert MagpieAccounts(reads, policy=policy).status("flow-1") == {"operationId": "flow-1", "state": "installing"}
    assert reads.paths == ["signin/flow-1"]


def test_a_flow_that_starts_installing_answers_when_the_url_appears(policy):
    reads = Reads(row("installing"), row("installing"), row("waiting", url=URL, code="AB-CD"))

    flow = MagpieAccounts(reads, policy=policy).status("flow-1", wait_seconds=5)

    assert flow == {"operationId": "flow-1", "state": "waiting", "verificationUrl": URL, "userCode": "AB-CD"}
    assert len(reads.paths) == 3


def test_a_waiting_flow_answers_at_its_terminal_state(policy):
    reads = Reads(row("waiting", url=URL), row("waiting", url=URL), row("done"))

    assert MagpieAccounts(reads, policy=policy).status("flow-1", wait_seconds=5) == {"operationId": "flow-1", "state": "done"}
    assert len(reads.paths) == 3


def test_a_terminal_flow_answers_at_once(policy):
    reads = Reads(row("failed"))

    assert MagpieAccounts(reads, policy=policy).status("flow-1", wait_seconds=5)["state"] == "failed"
    assert reads.paths == ["signin/flow-1"]


def test_a_changed_user_code_answers_while_still_waiting(policy):
    reads = Reads(row("waiting", url=URL, code="AB-CD"), row("waiting", url=URL, code="EF-GH"))

    flow = MagpieAccounts(reads, policy=policy).status("flow-1", wait_seconds=5)

    assert (flow["state"], flow["userCode"]) == ("waiting", "EF-GH")
    assert len(reads.paths) == 2


def test_an_unchanged_flow_answers_when_the_wait_runs_out(policy):
    reads = Reads(row("waiting", url=URL))
    started = time.monotonic()

    flow = MagpieAccounts(reads, policy=policy).status("flow-1", wait_seconds=0.1)

    assert time.monotonic() - started >= 0.1
    assert flow["state"] == "waiting"
    assert len(reads.paths) > 1


def test_a_cancelled_request_ends_the_wait(policy):
    reads = Reads(row("waiting", url=URL))
    cancellation = RequestCancellation()
    threading.Timer(0.05, cancellation.cancel).start()
    started = time.monotonic()

    with request_cancellation(cancellation):
        flow = MagpieAccounts(reads, policy=policy).status("flow-1", wait_seconds=30)

    assert time.monotonic() - started < 5
    assert flow["state"] == "waiting"
