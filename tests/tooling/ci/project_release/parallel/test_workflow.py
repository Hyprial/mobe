"""Check fixture reuse and single-host reporting before device jobs."""

import hashlib
import os
import subprocess

import pytest
import yaml

from scripts.ci.project_release import catalog, fixtures


def test_full_run_reuses_the_installed_tools_and_rechecks_gateway(tmp_path):
    workflow = catalog.ROOT / ".github/workflows/project-release.yml"
    steps = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)["jobs"][
        "acceptance"
    ]["steps"]
    tools = tmp_path / "product-release/test-tools"
    tools.mkdir(parents=True)
    destination = tmp_path / "product-release/tools/bin"
    env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path)}
    for name in ("mobe-tailcat-labrelay", "magpie"):
        file = tools / name
        file.write_bytes(b"prepared")
        file.chmod(0o700)
        (script,) = [s["run"] for s in steps if name in s.get("run", "")]
        script = script.replace(
            fixtures.MAGPIE["arm64"][1], hashlib.sha256(b"prepared").hexdigest()
        )
        guarded = "go() { exit 8; }\ncurl() { exit 9; }\n" + script
        subprocess.run(["bash", "-ec", guarded], cwd=tmp_path, env=env, check=True)
        assert (destination / name).read_bytes() == b"prepared"
        if name == "magpie":
            file.write_bytes(b"corrupt")
            result = subprocess.run(["bash", "-ec", guarded], cwd=tmp_path, env=env)
            assert result.returncode != 0


def test_checkpoint_precedes_devices():
    workflow = catalog.ROOT / ".github/workflows/project-release.yml"
    jobs = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)["jobs"]
    steps = jobs["acceptance"]["steps"]
    (run,) = [s for s in steps if "scripts.ci.project_release run" in s.get("run", "")]
    (checkpoint,) = [
        s
        for s in steps
        if s.get("with", {}).get("name", "").startswith("product-single-")
    ]
    (handoff,) = [s for s in steps if s.get("id") == "devices"]
    assert steps.index(run) < steps.index(checkpoint) < steps.index(handoff)
    assert checkpoint["if"] == "always()"
    assert "steps.product.outcome == 'success'" in handoff["if"]
    assert "github.run_attempt" in checkpoint["with"]["name"]
    assert {
        line.split("/")[-1] for line in checkpoint["with"]["path"].splitlines()
    } == {"identity.json", "timings.json", "results.json", "product-cases.json"}
    assert "secrets." not in workflow.read_text()


@pytest.mark.parametrize("suite", ["3175", "3178", "3179", "3180"])
def test_unverified_hc_never_enters_the_test_tools(tmp_path, monkeypatch, capsys, suite):
    def failed_hc(args, **kwargs):
        (kwargs["cwd"] / "hc").write_bytes(b"unverified")
        raise subprocess.CalledProcessError(1, args, stderr=b"private")

    monkeypatch.setattr(fixtures.subprocess, "run", failed_hc)
    monkeypatch.setattr(fixtures, "_magpie", lambda path: path.write_bytes(b"ok"))
    monkeypatch.setattr(fixtures, "_relay", lambda path, work: path.write_bytes(b"relay"))
    fixtures.prepare(tmp_path, suite)
    expected = {"magpie"} if suite in {"3175", "3180"} else set()
    if suite == "3180":
        expected.add("mobe-tailcat-labrelay")
    assert {p.name for p in (tmp_path / "test-tools").iterdir()} == expected
    log = capsys.readouterr().out
    assert "Unavailable test tool hc" in log and "private" not in log
