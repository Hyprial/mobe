"""Offline unit tests for E2E-034 redacted unexpected-error tokens.

Decision record (E2E-034 unexpected-error token redaction, 2026-12-11):
- Split into tests/integration/e2e/harness/diagnostics/e2e034/test_unexpected_tokens.py
  so every test file stays well under the 1000-line structural limit while
  tests/integration/e2e/harness/diagnostics/ stays at its 7-file direct limit.
- Verifies all 15 OSError path roles, filename2 fallback, errno=none for missing errno
  vs errno=[redacted] for unknown/invalid errno values, tb.tb_lineno reporting on
  where= and at= (including two-helper nesting vs single-entry omission), and redaction
  of hostile function names or out-of-range line numbers.
"""

from __future__ import annotations

import errno
import re
import runpy
import types
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)

ROOT = Path(__file__).resolve().parents[6]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
UNEXPECTED_MOD = ROOT / "contract/e2e/_org_network_membership_unexpected.py"


@pytest.fixture(scope="module")
def runner() -> dict[str, Any]:
    return runpy.run_path(str(RUNNER))


def _load_unexpected() -> dict[str, Any]:
    return runpy.run_path(str(UNEXPECTED_MOD))


@pytest.mark.parametrize(
    ("role_name", "path_builder"),
    [
        ("sidecar-binary", lambda ctx: ctx["sidecar"]),
        ("labrelay-binary", lambda ctx: ctx["labrelay"]),
        ("mobe-binary", lambda ctx: ctx["mobe"]),
        ("evidence-dir", lambda ctx: ctx["artifacts"] / "e2e-034-evidence-20261211.json"),
        ("daemon-socket", lambda ctx: ctx["run_root"] / "shared-a" / "state" / "daemon.sock"),
        ("sidecar-address", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "state" / "tailcat" / "address"),
        ("membership-store", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "tailnet" / "membership.json"),
        ("node-id", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "node-id"),
        ("echo-socket", lambda ctx: ctx["run_root"] / "echo-probe-a-to-b" / "echo-bridge.sock"),
        ("probe-context", lambda ctx: ctx["run_root"] / "shared-a" / "probe-context-7.md"),
        ("daemon-home", lambda ctx: ctx["run_root"] / "shared-a" / "home" / "profile.json"),
        ("daemon-state", lambda ctx: ctx["run_root"] / "shared-a" / "state" / "daemon-launch.log"),
        ("run-root", lambda ctx: ctx["run_root"] / "echo-probe-a-to-b"),
        ("none", lambda _ctx: None),
        ("other", lambda ctx: ctx["outside"]),
    ],
)
def test_unexpected_oserror_role_classification_covers_every_role_without_leaking_path(
    runner: dict[str, Any],
    tmp_path: Path,
    role_name: str,
    path_builder: Any,
) -> None:
    unexpected = _load_unexpected()
    PathContext = unexpected["PathContext"]
    format_detail = unexpected["format_unexpected_error_detail"]
    SegmentVerdict = runner["SegmentVerdict"]
    format_result_line = runner["format_result_line"]

    locations = {
        "sidecar": tmp_path / "bins-unique" / "mobe-tailcat",
        "labrelay": tmp_path / "bins-unique" / "mobe-tailcat-labrelay",
        "mobe": tmp_path / "bins-unique" / "mobe-exe",
        "artifacts": tmp_path / "evidence-unique",
        "run_root": tmp_path / "mobe-e2e-034-unique",
        "outside": tmp_path / "unrelated-unique" / "secret-file.dat",
    }
    ctx = PathContext(
        sidecar_binary=locations["sidecar"],
        labrelay_binary=locations["labrelay"],
        mobe_binary=locations["mobe"],
        evidence_dir=locations["artifacts"],
        run_root=locations["run_root"],
    )
    target_path = path_builder(locations)
    err = (
        FileNotFoundError(errno.ENOENT, "No such file or directory")
        if target_path is None
        else FileNotFoundError(errno.ENOENT, "No such file or directory", str(target_path))
    )

    detail = format_detail(err, ctx)
    assert detail == f"errno=ENOENT role={role_name} where=outside-runner"
    assert "\n" not in detail
    assert len(detail.split(" ")) == 3

    verdict = SegmentVerdict(
        "N1b",
        "FAIL",
        step="execution",
        item="unexpected",
        code=runner["unexpected_error_code"](err),
        detail=detail,
    )
    line = format_result_line(verdict)
    assert f"errno=ENOENT role={role_name} where=outside-runner" in line
    assert str(tmp_path) not in line
    for unique_segment in ("bins-unique", "evidence-unique", "mobe-e2e-034-unique", "unrelated-unique", "secret-file.dat"):
        assert unique_segment not in line
    if target_path is not None:
        assert str(target_path) not in line


def test_unexpected_oserror_filename2_and_missing_or_unknown_errno_redaction(tmp_path: Path) -> None:
    unexpected = _load_unexpected()
    PathContext = unexpected["PathContext"]
    format_detail = unexpected["format_unexpected_error_detail"]
    sanitize_errno = unexpected["sanitize_errno"]

    run_root = tmp_path / "run-root"
    outside = tmp_path / "outside" / "src.tmp"
    dest = run_root / "shared-a" / "home" / "node-id"
    ctx = PathContext(run_root=run_root)

    err_fn2 = OSError(errno.EXDEV, "Invalid cross-device link", str(outside), None, str(dest))
    detail_fn2 = format_detail(err_fn2, ctx)
    assert detail_fn2 == "errno=EXDEV role=node-id where=outside-runner"
    assert str(outside) not in detail_fn2 and str(dest) not in detail_fn2

    assert sanitize_errno(None) == "none"
    assert sanitize_errno(errno.ENOENT) == "ENOENT"
    for invalid_errno in (999999, True, False, "ENOENT", object()):
        assert sanitize_errno(invalid_errno) == "[redacted]"

    err_missing_errno = OSError("plain os error without errno")
    assert format_detail(err_missing_errno, ctx) == "errno=none role=none where=outside-runner"

    err_timeout = TimeoutError()
    assert format_detail(err_timeout, ctx) == "errno=none role=none where=outside-runner"

    err_url = urllib.error.URLError("connection failed")
    assert format_detail(err_url, ctx) == "errno=none role=none where=outside-runner"

    err_unknown_errno = OSError(999999, "unknown errno", str(dest))
    assert format_detail(err_unknown_errno, ctx) == "errno=[redacted] role=node-id where=outside-runner"


def test_where_and_at_tokens_report_tb_lineno_handle_nesting_and_redact_hostile_names(
    runner: dict[str, Any],
    tmp_path: Path,
) -> None:
    unexpected = _load_unexpected()
    extract_where = unexpected["extract_where_token"]
    extract_at = unexpected["extract_at_token"]
    format_detail = unexpected["format_unexpected_error_detail"]

    try:
        raise RuntimeError("raised in test module")
    except RuntimeError as outside_err:
        assert extract_where(outside_err) == "outside-runner"
        assert extract_at(outside_err) is None
        assert format_detail(outside_err) == "where=outside-runner"

    unraised = RuntimeError("never raised")
    assert extract_where(unraised) == "outside-runner"
    assert extract_at(unraised) is None

    fake_e2e_dir = tmp_path / "contract" / "e2e"
    fake_e2e_dir.mkdir(parents=True)

    single_source = (
        "def single_step():\n"
        "    try:\n"
        "        raise ValueError('boom')\n"
        "    except ValueError as err:\n"
        "        return err\n"
    )
    single_ns: dict[str, Any] = {}
    exec(compile(single_source, str(fake_e2e_dir / "single_mod.py"), "exec"), single_ns)
    single_err = single_ns["single_step"]()
    assert extract_where(single_err) == "single_mod.single_step:3"
    assert extract_at(single_err) is None
    assert format_detail(single_err) == "where=single_mod.single_step:3"

    nested_source = (
        "def inner_helper():\n"
        "    raise FileNotFoundError(2, 'missing')\n"
        "\n"
        "def mid_helper():\n"
        "    inner_helper()\n"
        "\n"
        "def outer_step():\n"
        "    try:\n"
        "        mid_helper()\n"
        "    except Exception as err:\n"
        "        return err\n"
    )
    nested_ns: dict[str, Any] = {}
    exec(compile(nested_source, str(fake_e2e_dir / "nested_mod.py"), "exec"), nested_ns)
    nested_err = nested_ns["outer_step"]()
    assert extract_where(nested_err) == "nested_mod.inner_helper:2"
    assert extract_at(nested_err) == "nested_mod.outer_step:9"
    assert format_detail(nested_err) == (
        "errno=ENOENT role=none where=nested_mod.inner_helper:2 at=nested_mod.outer_step:9"
    )

    assert_no_peer = runner["assert_no_peer_state"]

    class _BoomDaemon:
        def __init__(self) -> None:
            self.root = Path("/nonexistent-path")

        def ps(self) -> dict[str, Any]:
            raise RuntimeError("ps boom")

    probes_globals = assert_no_peer.__globals__
    orig_req = probes_globals["daemon_request"]

    def _validated_org_list(_daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        assert_valid_daemon_request_params(method, params)
        return {"orgs": []}

    probes_globals["daemon_request"] = _validated_org_list
    try:
        try:
            assert_no_peer(_BoomDaemon(), step="step1", item="device-a")
        except RuntimeError as runner_err:
            where_token = extract_where(runner_err)
            assert re.fullmatch(
                r"_org_network_membership_probes\.assert_no_peer_state:[0-9]+", where_token
            )
            assert extract_at(runner_err) is None
            assert format_detail(runner_err) == f"where={where_token}"
    finally:
        probes_globals["daemon_request"] = orig_req

    for hostile_name in (
        "bad name with spaces",
        "path/with/slashes",
        "email@example.invalid",
        "x" * 100,
        "non_ascii_\u00e9",
    ):
        source = "def target():\n    raise ValueError('hostile')\n"
        compiled = compile(source, str(ROOT / "contract/e2e/fake_runner_helper.py"), "exec")
        ns: dict[str, Any] = {}
        exec(compiled, ns)
        fn = ns["target"]
        renamed_code = fn.__code__.replace(co_qualname=hostile_name)
        renamed_fn = types.FunctionType(renamed_code, ns)
        try:
            renamed_fn()
        except ValueError as hostile_err:
            assert extract_where(hostile_err) == "[redacted]"
            assert format_detail(hostile_err) == "where=[redacted]"

    outer_hostile_source = (
        "def inner_clean():\n"
        "    raise RuntimeError('inner')\n"
        "\n"
        "def outer_hostile():\n"
        "    try:\n"
        "        inner_clean()\n"
        "    except RuntimeError as err:\n"
        "        return err\n"
    )
    outer_ns: dict[str, Any] = {}
    exec(compile(outer_hostile_source, str(fake_e2e_dir / "hostile_outer.py"), "exec"), outer_ns)
    renamed_outer = types.FunctionType(
        outer_ns["outer_hostile"].__code__.replace(co_qualname="bad outer/name"),
        outer_ns,
    )
    outer_err = renamed_outer()
    assert extract_where(outer_err) == "hostile_outer.inner_clean:2"
    assert extract_at(outer_err) == "[redacted]"
    assert format_detail(outer_err) == "where=hostile_outer.inner_clean:2 at=[redacted]"

    format_loc = unexpected["_format_location"]
    for bad_lineno in (0, -5, 1_000_000, True, "12", None):
        fake_tb = SimpleNamespace(
            tb_lineno=bad_lineno,
            tb_frame=SimpleNamespace(
                f_code=SimpleNamespace(
                    co_filename=str(fake_e2e_dir / "valid_mod.py"),
                    co_qualname="valid_fn",
                    co_name="valid_fn",
                )
            ),
        )
        assert format_loc(fake_tb) == "[redacted]"
