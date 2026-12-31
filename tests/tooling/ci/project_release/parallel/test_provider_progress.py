"""A stopped provider check may name a known stage, never return the child log."""

import json
import os
import runpy
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.ci.project_release import catalog, execute

DIRECTORY = "gui/tests/acceptance/product/agent-directory.mjs"
ORIGIN = "gui/tests/acceptance/product/service-origin.mjs"


def attempt(monkeypatch, tmp_path, log, *, code="F19.04", path=DIRECTORY, issue=3180, exit_code=1):
    case = catalog.Case(issue, code, "sample", path, ("action", "outcome", "recovery"))

    def run(command, *, stdout, env, **options):
        stdout.write(log)
        request = json.loads(env["MOBE_PRODUCT_REQUEST"])
        request["results"] = {code: dict.fromkeys(case.checks, "PASS")}
        del request["cases"]
        Path(env["MOBE_PRODUCT_RESULTS"]).write_text(json.dumps(request))
        if exit_code is None:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, exit_code)

    monkeypatch.setattr(execute.subprocess, "run", run)
    monkeypatch.setenv("PATH", os.defpath)
    return execute.run_file(path, [case], "a" * 40, "b" * 64, tmp_path)[code]


@pytest.mark.parametrize(
    ("code", "path", "last", "label"),
    [
        ("F19.04", DIRECTORY, "identities", "独立账号与组织"),
        ("F19.04", DIRECTORY, "targets", "组织名录同步"),
        ("F19.04", DIRECTORY, "observer", "未授权成员查看名录"),
        ("F19.06", ORIGIN, "provider-left", "提供者退出后原会话"),
        ("F19.06", ORIGIN, "cleanup", "隔离环境清理"),
    ],
)
@pytest.mark.parametrize("exit_code", [1, None])
def test_interruption_keeps_only_fixed_stage(monkeypatch, tmp_path, code, path, last, label, exit_code):
    log = (
        b"provider-check identities\n"
        + b"provider-check " + last.encode("ascii") + b"\r\n"
        + b"account, bearer, 127.0.0.1, private state and stack trace\n"
        + b"provider-check unknown-private-value\n"
    )
    result = attempt(monkeypatch, tmp_path, log, code=code, path=path, exit_code=exit_code)
    reason = "timeout" if exit_code is None else "exit 1"
    assert result == {"status": "BLOCKED", "reason": f"{reason} · {label}"}


@pytest.mark.parametrize(
    ("log", "change"),
    [
        (b"provider-check observer user:secret\n", {}),
        (b"file: provider-check observer\n", {}),
        (b"provider-check observer\x00\n", {}),
        (b"provider-check targets\n", {"path": "different.mjs"}),
        (b"provider-check observer\n", {"issue": 3179}),
        (b"provider-check observer\n", {"code": "F19.06"}),
        (b"provider-check observer\n", {"code": "F19.06", "path": ORIGIN}),
        (b"provider-check provider-left\n", {}),
        (b"not a stage\n", {}),
        (b"provider-check observer", {}),
        (b"provider-check observer\r\r\n", {}),
    ],
)
def test_other_paths_and_arbitrary_text_keep_generic_failure(monkeypatch, tmp_path, log, change):
    assert attempt(monkeypatch, tmp_path, log, **change) == {"status": "BLOCKED", "reason": "exit 1"}


def test_stage_cannot_change_verdict_or_bypass_skips(monkeypatch, tmp_path):
    log = b"provider-check targets\n"
    passed = attempt(monkeypatch, tmp_path, log, exit_code=0)
    assert passed["status"] == "PASS" and "reason" not in passed
    assert attempt(monkeypatch, tmp_path, log + b"SKIPPED\n", exit_code=0) == {
        "status": "BLOCKED",
        "reason": "skipped or not run",
    }


@pytest.mark.parametrize(
    ("entry", "missing"),
    [(DIRECTORY, None), (DIRECTORY, "b"), (DIRECTORY, "c"), (ORIGIN, None),
     ("service-reopen.mjs", None), ("providers.mjs", None)],
)
def test_directory_waits_for_both_org_targets_without_implying_delivery(monkeypatch, tmp_path, capsys, entry, missing):
    directory = entry == DIRECTORY
    name = "project-helper" if directory else "shared-desk"
    org = "group-1"
    calls = []
    seen = {"b": 0, "c": 0}

    def device(key):
        def request(method, payload):
            calls.append((key, method))
            if method == "agent.create":
                assert payload == {"name": name}
                return {"agent": {"uri": "agent/" + key, "agentId": key, "owner": key}}
            if method == "org.use":
                assert payload == {"org": org}
                return {"current": org}
            assert method == "targets"
            seen[key] += 1
            if not directory:
                return {"targets": [
                    {"targetUri": "agent/" + owner, "displayName": name, "deliverable": True}
                    for owner in "abc"
                ]}
            assert ("b", "org.use") in calls and ("c", "org.use") in calls
            row = {"targetUri": "agent/a", "agentId": "a", "displayName": name, "orgs": [org], "deliverable": key == "b"}
            if key == missing or key == "c" and seen[key] == 1:
                row["orgs"] = ["other"]
            if key == "c" and seen[key] == 2:
                row["agentId"] = "other"
            return {"targets": [row]}

        return SimpleNamespace(request=request, root=tmp_path / key)

    lab = SimpleNamespace(
        a=device("a"), b=device("b"), c=device("c"),
        phase_expose=lambda **kw: None, _device_target=lambda key: key,
        _grant=lambda *args, **kw: {"grant": {"grantId": "grant"}},
        bob_mapping_port=1, carol_mapping_port=2,
    )
    fixture = SimpleNamespace(ORG=org, ROOT=tmp_path, Unavailable=RuntimeError, members=lambda: nullcontext(lab))
    monkeypatch.setitem(sys.modules, "_local_members", fixture)
    driver = runpy.run_path("contract/e2e/product/_service_people.py")
    monkeypatch.setattr(driver["time"], "sleep", lambda seconds: None)

    def view(command, **kwargs):
        assert command == ["node", entry, "view"]
        assert json.loads(kwargs["input"])["org"] == org
        assert seen == ({"b": 3, "c": 3} if directory else {"b": 1, "c": 0})
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(driver["subprocess"], "run", view)
    if missing:
        with pytest.raises(RuntimeError, match="directory targets did not converge"):
            driver["main"](Path(entry))
        assert seen == {"b": 45, "c": 45}
        assert capsys.readouterr().out.splitlines()[-1] == "provider-check targets"
        return
    assert driver["main"](Path(entry)) == 0
    phases = capsys.readouterr().out.splitlines()
    if directory or entry == ORIGIN:
        assert phases == ["provider-check " + part for part in ("identities", "exposure", "targets", "browser", "cleanup")]
    else:
        assert not phases
        assert calls[-1] == ("b", "org.use")


@pytest.mark.parametrize(
    ("path", "code", "marker", "label"),
    [
        (DIRECTORY, "F19.04", "targets", "组织名录同步"),
        (ORIGIN, "F19.06", "provider-left", "提供者退出后原会话"),
        (ORIGIN, "F19.06", "cleanup", "隔离环境清理"),
    ],
)
def test_provider_stage_survives_a_real_nonzero_child(monkeypatch, tmp_path, path, code, marker, label):
    child = """
import sys
print("provider-check identities", flush=True)
print("redacted example from child", file=sys.stderr, flush=True)
print("provider-check", sys.argv[1], flush=True)
sys.stderr.write("provider-check browser")
sys.exit(7)
"""
    launch = subprocess.run

    def forward(command, **options):
        assert command == ["node", path]
        return launch([sys.executable, "-I", "-S", "-c", child, marker], **options)

    monkeypatch.setattr(execute.subprocess, "run", forward)
    case = catalog.Case(3180, code, "sample", path, ("action", "outcome", "recovery"))
    result = execute.run_file(path, [case], "a" * 40, "b" * 64, tmp_path)
    assert result[code] == {"status": "BLOCKED", "reason": f"exit 7 · {label}"}
