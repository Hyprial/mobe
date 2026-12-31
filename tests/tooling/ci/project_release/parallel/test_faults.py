"""Keep the verified handoff strict and retain evidence from other workers."""

from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace

import pytest
import yaml

from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release import catalog, execute


def acceptance():
    workflow = catalog.ROOT / ".github/workflows/project-release.yml"
    return yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)["jobs"]["acceptance"]


def test_failed_diagnostic_upload_warns_but_does_not_break_the_plan():
    steps = acceptance()["steps"]
    (upload,) = [
        s
        for s in steps
        if s.get("with", {}).get("name", "").startswith("product-single-")
    ]
    assert upload.get("continue-on-error") == "true"
    assert upload["if"] == "always()"
    assert [s for s in steps if "continue-on-error" in s] == [upload]
    (warning,) = [s for s in steps if "steps.single.outcome" in s.get("if", "")]
    assert upload["id"] == "single"
    assert warning["if"] == "always() && steps.single.outcome == 'failure'"
    assert "::warning::" in warning["run"]
    (stage,) = [s for s in steps if s.get("id") == "devices"]
    assert steps.index(upload) < steps.index(warning) < steps.index(stage)
    assert stage["if"] == "success() && steps.product.outcome == 'success'"


def test_runner_or_verified_handoff_failure_cannot_start_device_jobs():
    job = acceptance()
    steps = {step["id"]: step for step in job["steps"] if "id" in step}
    assert "continue-on-error" not in job
    for name in ("product", "devices", "handoff"):
        assert "continue-on-error" not in steps[name]
    assert (
        steps["devices"].get("if") == "success() && steps.product.outcome == 'success'"
    )
    assert steps["handoff"]["if"] == (
        "success() && steps.devices.outcome == 'success' && steps.devices.outputs.digest != ''"
    )
    assert steps["handoff"]["with"]["if-no-files-found"] == "error"
    assert "steps.handoff.outputs.artifact-id" in job["outputs"]["plan"]
    assert any(
        s.get("if") == "always() && steps.handoff.outcome != 'success'"
        and "scripts.ci.project_release report" in s.get("run", "")
        for s in job["steps"]
    )


@pytest.mark.parametrize("fault", ["creation", "cleanup", "cleanup-after-fail"])
def test_storage_failure_drains_late_failure_without_completing_batch(
    fault, tmp_path, monkeypatch, capsys
):
    cases = [
        catalog.Case(3181, f"F24.0{i}", "sample", f"test-{i}.py", ("action",))
        for i in range(1, 6)
    ]
    report = tmp_path / "report"
    report.mkdir()
    (tmp_path / "finished").write_text("stale")
    cli.save(
        report / "identity.json",
        {
            "catalog": catalog.digest(catalog.SOURCE),
            "sha": "b" * 40,
            "batch": "a" * 64,
            "suite": "3181",
        },
    )
    monkeypatch.setattr(catalog, "load", lambda _: cases)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    first_recorded = threading.Event()
    real_checkpoint = execute._checkpoint
    real_worker = execute.run_file

    def checkpoint(folder, name, value):
        real_checkpoint(folder, name, value)
        if name == "results.json" and "F24.01" in value:
            first_recorded.set()

    @contextmanager
    def broken_home(**kwargs):
        if fault == "creation":
            raise PermissionError("private path")
        with tempfile.TemporaryDirectory(dir=tmp_path, **kwargs) as directory:
            yield directory
        raise PermissionError("private path")

    def respond(args, **kwargs):
        job = json.loads(kwargs["env"]["MOBE_PRODUCT_REQUEST"])
        job.pop("cases")
        value = "FAIL" if fault == "cleanup-after-fail" else "PASS"
        job["results"] = {"F24.01": {"action": value}}
        Path(kwargs["env"]["MOBE_PRODUCT_RESULTS"]).write_text(json.dumps(job))
        return SimpleNamespace(returncode=0)

    def worker(path, items, *args):
        if path == "test-1.py":
            return real_worker(path, items, *args)
        assert first_recorded.wait(timeout=5)
        status = "FAIL" if path == "test-2.py" else "PASS"
        return {items[0].code: {"status": status, "checks": {"action": status}}}

    monkeypatch.setattr(execute, "_checkpoint", checkpoint)
    monkeypatch.setattr(
        execute, "tempfile", SimpleNamespace(TemporaryDirectory=broken_home)
    )
    monkeypatch.setattr(execute.subprocess, "run", respond)
    monkeypatch.setattr(execute, "run_file", worker)
    with pytest.raises(OSError):
        cli.run(tmp_path)
    assert not (tmp_path / "finished").exists()
    results = cli.read(report / "results.json")
    assert list(results) == [c.code for c in cases[:4]]
    if fault == "cleanup-after-fail":
        assert results["F24.01"]["checks"] == {"action": "FAIL"}
        assert results["F24.01"]["status"] == "FAIL"
    else:
        assert results["F24.01"]["status"] == "BLOCKED"
    assert [v["status"] for v in list(results.values())[1:]] == ["FAIL", "PASS", "PASS"]
    timings = cli.read(report / "timings.json")
    assert timings["total"] == 5 and len(timings["scripts"]) == 4
    assert cli.summarize(tmp_path) == 1
    verdict = cli.read(report / "verdict.json")
    assert "流程未完整执行" in verdict["blockers"]
    assert verdict["cases"]["F24.02"]["status"] == "FAIL"
    assert verdict["cases"]["F24.05"]["status"] == "NOT_RUN"
    assert "private path" not in capsys.readouterr().out + json.dumps(verdict)
