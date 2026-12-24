"""Mutation tests for the E2E-013 gate-hardening probes (fix/gate-hardening-probes).

Each mutation pins one failure class the hardening was built for:

- program-cwd pid-reuse: a dead or re-owned pid is a PROBE failure
  (ProbeObservationError -> BLOCKED at the call site), never a product FAIL
  and never a silent pass;
- lark preflight needs_refresh: one side-effect-free read must be attempted
  to trigger the lazy refresh; a permanently invalid token still blocks;
- Lark read-back retry: transient failures are retried with logging and a
  success on a later attempt is green; exhaustion raises ReadbackExhausted
  so the caller can classify observation-layer vs delivery failure.

Retry safety invariant pinned by these tests: the retried operations are
pure reads; the send path (the action under test) is never retried.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[5]
RUN_013 = ROOT / "contract" / "e2e" / "run-all-harness-lifecycle.py"


def load_module(path: Path, name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


@pytest.fixture()
def run013():  # type: ignore[no-untyped-def]
    return load_module(RUN_013, "e2e013_runner_gate_hardening")


# -- ① program-cwd pid-reuse guard --------------------------------------------


def _program(run013, monkeypatch, *rows, command="claude", cwd=None) -> None:  # type: ignore[no-untyped-def]
    """The daemon answers with *rows* in turn; the last one stays."""

    answers = list(rows)
    monkeypatch.setattr(
        run013, "connector_row", lambda *_args: answers.pop(0) if len(answers) > 1 else answers[0]
    )
    monkeypatch.setattr(run013, "process_command", lambda _pid: command)

    def process_cwd(_pid: int) -> Path:
        if cwd is None:
            raise AssertionError("lsof exposed no cwd")
        return cwd

    monkeypatch.setattr(run013, "process_cwd", process_cwd)


RUNNING = {"running": True, "pid": 424242}


def test_a_live_program_answers_with_its_pid_and_folder(run013, monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    _program(run013, monkeypatch, RUNNING, cwd=tmp_path)
    assert run013.program_cwd(None, "claude", "worker") == (424242, tmp_path)


@pytest.mark.parametrize("rows", [({},), ({"running": False, "pid": None},)], ids=["no-row", "no-pid"])
def test_a_program_the_daemon_does_not_have_is_a_probe_error(run013, monkeypatch, tmp_path, rows) -> None:  # type: ignore[no-untyped-def]
    _program(run013, monkeypatch, *rows, cwd=tmp_path)
    with pytest.raises(run013.ProbeObservationError, match="exited before"):
        run013.program_cwd(None, "claude", "worker")


def test_a_dead_pid_is_a_probe_error_and_not_a_fail(run013, monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    _program(run013, monkeypatch, RUNNING, command=None, cwd=tmp_path)
    with pytest.raises(run013.ProbeObservationError, match="exited before"):
        run013.program_cwd(None, "claude", "worker")


def test_a_failing_lsof_is_a_probe_error(run013, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _program(run013, monkeypatch, RUNNING)
    with pytest.raises(run013.ProbeObservationError, match="lsof could not read"):
        run013.program_cwd(None, "claude", "worker")


@pytest.mark.parametrize(
    "after", [{}, {"running": False, "pid": 424242}, {"running": True, "pid": 7}], ids=["gone", "ended", "new-pid"]
)
def test_a_pid_that_changed_owner_is_a_probe_error(run013, monkeypatch, tmp_path, after) -> None:  # type: ignore[no-untyped-def]
    """run 971: the folder read belonged to an unrelated process that got the number."""

    _program(run013, monkeypatch, RUNNING, after, cwd=tmp_path)
    with pytest.raises(run013.ProbeObservationError, match="changed while"):
        run013.program_cwd(None, "claude", "worker")


# -- ② lark preflight needs_refresh self-heal ----------------------------------


def _auth_status(token_status: str) -> dict:
    return {
        "verified": True,
        "identities": {
            "user": {"status": "ready", "tokenStatus": token_status}
        },
    }


def test_lark_user_valid_immediately_no_refresh_read(run013, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    calls: list[tuple[str, ...]] = []

    def fake_lark_cli(*args: str, **kwargs: object) -> dict:
        calls.append(args)
        return _auth_status("valid")

    monkeypatch.setattr(run013, "lark_cli", fake_lark_cli)
    run013.verify_lark_user()
    assert len(calls) == 1  # only auth status; no refresh trigger


def test_lark_user_needs_refresh_triggers_one_read_then_passes(run013, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    calls: list[tuple[str, ...]] = []
    statuses = iter(["needs_refresh", "valid"])

    def fake_lark_cli(*args: str, **kwargs: object) -> dict:
        calls.append(args)
        if args[:2] == ("auth", "status"):
            return _auth_status(next(statuses))
        return {"ok": True}

    monkeypatch.setattr(run013, "lark_cli", fake_lark_cli)
    run013.verify_lark_user()
    assert [args[:2] for args in calls].count(("auth", "status")) == 2
    assert any("chat-list" in " ".join(args) for args in calls)


def test_lark_user_permanent_needs_refresh_still_blocked(run013, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Mutation: the refresh never heals -> the refusal must survive."""

    def fake_lark_cli(*args: str, **kwargs: object) -> dict:
        if args[:2] == ("auth", "status"):
            return _auth_status("needs_refresh")
        return {"ok": True}

    monkeypatch.setattr(run013, "lark_cli", fake_lark_cli)
    monkeypatch.setattr(
        run013, "_lark_reauth_check_summary", lambda: "reauth-summary-stub"
    )
    with pytest.raises(AssertionError, match="not ready"):
        run013.verify_lark_user()


def test_lark_user_ready_despite_lying_verified_field(run013, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """#141: top-level `verified` reflects the default/auto identity, not the
    user identity.  user.status='ready' + tokenStatus='valid' must pass even
    when `verified` is False/absent."""

    def fake_lark_cli(*args: str, **kwargs: object) -> dict:
        return {
            "verified": False,
            "identities": {
                "user": {"status": "ready", "tokenStatus": "valid"}
            },
        }

    monkeypatch.setattr(run013, "lark_cli", fake_lark_cli)
    run013.verify_lark_user()


# -- ③ read-back retry semantics ------------------------------------------------


def test_readback_succeeds_after_two_failures(run013, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(run013.time, "sleep", lambda seconds: None)
    attempts = iter(
        [AssertionError("blip 1"), OSError("blip 2"), {"ok": True, "data": 1}]
    )

    def read() -> dict:
        value = next(attempts)
        if isinstance(value, Exception):
            raise value
        return value

    assert run013.lark_read_with_retry("probe-read", read) == {"ok": True, "data": 1}
    out = capsys.readouterr().out
    assert out.count("[readback-retry]") == 2  # every failed attempt logged


def test_readback_exhaustion_raises_with_attempt_log(run013, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    """Mutation: permanent read failure -> ReadbackExhausted, never silent."""

    monkeypatch.setattr(run013.time, "sleep", lambda seconds: None)

    def read() -> dict:
        raise OSError("api down")

    with pytest.raises(run013.ReadbackExhausted, match="all 3 attempts"):
        run013.lark_read_with_retry("probe-read", read)
    out = capsys.readouterr().out
    assert out.count("[readback-retry]") == 3


def test_readback_first_try_success_has_no_retry_log(run013, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(run013.time, "sleep", lambda seconds: None)
    assert run013.lark_read_with_retry("probe-read", lambda: {"ok": True}) == {
        "ok": True
    }
    assert "[readback-retry]" not in capsys.readouterr().out


def test_readback_is_a_probe_observation_error(run013) -> None:  # type: ignore[no-untyped-def]
    """The caller maps this class to BLOCKED; it must be distinguishable."""

    assert issubclass(run013.ReadbackExhausted, run013.ProbeObservationError)


# -- ③ send-receipt classification helpers --------------------------------------


def test_attachment_send_receipt_requires_route_delivery(run013, tmp_path) -> None:  # type: ignore[no-untyped-def]
    source = tmp_path / "agent-image-nonce.png"
    source.write_bytes(b"png")
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        f'{{"resourceDeliveries": [{{"source": "{source}"}}]}}\n', encoding="utf-8"
    )
    assert run013.attachment_send_receipt(transcript, source) is True
    transcript.write_text(f'{{"note": "{source}"}}\n', encoding="utf-8")
    assert run013.attachment_send_receipt(transcript, source) is False
    assert run013.attachment_send_receipt(None, source) is False


def test_reply_send_receipt_requires_tool_and_marker(run013, tmp_path) -> None:  # type: ignore[no-untyped-def]
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        '{"tool": "harness_reply", "text": "E2E013_MARK nonce"}\n', encoding="utf-8"
    )
    assert run013.reply_send_receipt(transcript, "E2E013_MARK") is True
    transcript.write_text('{"text": "E2E013_MARK nonce"}\n', encoding="utf-8")
    assert run013.reply_send_receipt(transcript, "E2E013_MARK") is False
    transcript.write_text('{"tool": "harness_reply"}\n', encoding="utf-8")
    assert run013.reply_send_receipt(transcript, "E2E013_MARK") is False
    assert run013.reply_send_receipt(None, "E2E013_MARK") is False
