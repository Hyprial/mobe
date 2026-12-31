"""Exercise the real five-wheel verifier against small synthetic native archives."""

from hashlib import sha256
import io
import os
import zipfile

import pytest
import yaml

from scripts.ci.project_release import __main__ as cli
from scripts.ci.project_release import catalog, managed, packages, report, source
from scripts.ci.verify_tailcat_wheels import TARGETS, verify_wheel
from tests.tooling.ci.tailcat_wheel.test_verify import write_wheel

CONTROL = "a" * 40
SHA = "b" * 40
VERSION = "0.5.7+gbbbbbbb"


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.delenv("MOBE_TAILCAT_ALLOW_MISSING", raising=False)
    for key, value in {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/dev",
        "GITHUB_REPOSITORY": source.REPO,
        "GITHUB_SHA": CONTROL,
        "GITHUB_RUN_ID": "55",
        "GITHUB_RUN_ATTEMPT": "3",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "PRODUCT_SUITE": "3181",
        "PAIR_MANAGED": "true",
        "TARGET_SHA": SHA,
        "PRODUCT_MANIFEST": "",
    }.items():
        monkeypatch.setenv(key, value)
    info = {"version": "0.5.7", "gate": 123, "controller": CONTROL, "sha": SHA}
    job = {
        "name": "pair-admission",
        "run_id": 55,
        "run_attempt": 3,
        "head_sha": CONTROL,
        "conclusion": "success",
        "completed_at": "2026-12-10T09:00:00Z",
    }
    records, bodies = [], {}

    def upload(target, *, name=None, **options):
        index = list(TARGETS).index(target)
        path = write_wheel(
            tmp_path, target, version=VERSION, abi="cp312-abi3", **options
        )
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.write(path, path.name)
        data = out.getvalue()
        bodies[f"actions/artifacts/{index + 10}/zip"] = data
        records[:] = [row for row in records if row["id"] != index + 10]
        records.append(
            {
                "name": name
                if name is not None
                else "wheel-part-" + target.replace("/", "-"),
                "id": index + 10,
                "digest": "sha256:" + sha256(data).hexdigest(),
                "size_in_bytes": len(data),
                "created_at": "2026-12-10T09:05:00Z",
                "expired": False,
                "workflow_run": {"id": 55, "head_sha": job["head_sha"]},
            }
        )

    def api(path):
        attempt = os.environ["GITHUB_RUN_ATTEMPT"]
        return {
            f"actions/runs/55/attempts/{attempt}/jobs?per_page=100": {"jobs": [job]},
            "actions/runs/55/artifacts?per_page=100": {"artifacts": records},
        }[path]

    def choose(controller, sha):
        assert (controller, sha) == (CONTROL, SHA)
        return info

    monkeypatch.setattr(source, "api", api)
    monkeypatch.setattr(source, "request", lambda path: io.BytesIO(bodies[path]))
    monkeypatch.setattr(source, "select_target", choose)
    return job, records, bodies, upload


@pytest.fixture
def build(storage):
    *_, upload = storage
    for target in TARGETS:
        upload(target, commit=SHA)
    return storage


def plan(tmp_path):
    cli.plan(tmp_path)
    assert "build=false" in (tmp_path / "output").read_text()
    return cli.read(tmp_path / "report/identity.json")


def publish_diagnostic_parts(admission, upload):
    caller = ".github/workflows/project-release.yml"
    flow = yaml.load((catalog.ROOT / caller).read_text(), Loader=yaml.BaseLoader)
    assert "schedule" in flow["on"]
    call = flow["jobs"]["pair-build"]
    assert call["needs"] == "pair-admission"
    assert "github.event_name == 'schedule'" in call["if"]
    assert "needs.pair-admission.outputs.published == ''" in call["if"]
    assert call["with"] == {
        "source_sha": "${{ needs.pair-admission.outputs.sha }}",
        "track": "internal",
        "expected_version": "${{ needs.pair-admission.outputs.version }}",
    }
    callee = yaml.load(
        (catalog.ROOT / call["uses"]).read_text(), Loader=yaml.BaseLoader
    )
    assert set(call["with"]) <= set(callee["on"]["workflow_call"]["inputs"])
    build = callee["jobs"]["build"]
    (step,) = [
        s
        for s in build["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert "github.event_name == 'schedule'" in step["if"]
    assert (
        f"github.workflow_ref == '{source.REPO}/{caller}@refs/heads/dev'" in step["if"]
    )
    assert step["with"]["if-no-files-found"] == "error"
    assert step["with"]["path"] == "${{ runner.temp }}/wheels/*.whl"
    rows = build["strategy"]["matrix"]["include"]
    assert len(rows) == 5 and {r["target"] for r in rows} == set(TARGETS)
    for row in rows:
        name = step["with"]["name"].replace("${{ matrix.slug }}", row["slug"])
        upload(row["target"], name=name, commit=admission["sha"])


def test_scheduled_whole_run_uses_one_admitted_native_set(
    tmp_path, storage, monkeypatch
):
    job, records, _, upload = storage
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_SHA", SHA)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("MOBE_PRODUCT_DAILY_PAIR", "enabled")
    monkeypatch.setenv("MOBE_PRODUCT_PAIR_READY_AT", "1801000000")
    monkeypatch.setenv("TARGET_SHA", "")
    monkeypatch.delenv("PAIR_PUBLICATION", raising=False)
    monkeypatch.setenv("PRODUCT_SUITE", "all")
    monkeypatch.setattr(managed, "now", lambda: 1801000001)
    monkeypatch.setattr(source, "daily_manifest", lambda *args: {})
    job.update(head_sha=SHA, run_attempt=1)

    def select(control, target):
        assert control == target == SHA
        return {"version": "0.5.7", "gate": 123, "controller": control, "sha": target}

    monkeypatch.setattr(source, "select_target", select)
    managed.admit()
    admission = dict(
        line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines()
    )
    assert admission == {"sha": SHA, "version": VERSION}
    assert records == []
    publish_diagnostic_parts(admission, upload)
    assert len(records) == 5
    monkeypatch.setenv("TARGET_SHA", admission["sha"])
    info = plan(tmp_path)
    assert (
        info["suite"] == "all"
        and info["managed"]
        and info["sha"] == info["controller"] == SHA
    )
    assert info["parts"]["wheels"]["run"] == "55/1"
    assert len(info["parts"]["wheels"]["files"]) == 5
    assert set(info["parts"]["wheels"]["parts"]) == set(TARGETS)
    for target in ("darwin/arm64", "linux/amd64"):
        host = tmp_path / target
        host.mkdir(parents=True)
        packages.paired_wheel(host, info, target=target)
        (path,) = (host / "wheels").iterdir()
        verify_wheel(path, VERSION, target, SHA)
        assert catalog.digest(path) == info["parts"]["wheels"]["files"][path.name]


def test_reuses_one_verified_build_and_sends_each_host_its_native_wheel(
    tmp_path, build
):
    info = plan(tmp_path)
    assert info["track"] == "diagnostic" and info["managed"] is True
    assert info["package_version"] == VERSION
    wheels = info["parts"]["wheels"]
    assert wheels["run"] == "55/3" and wheels["controller"] == CONTROL
    assert len(wheels["files"]) == 5 and set(wheels["parts"]) == set(TARGETS)
    summary = "\n".join(report.package_links(info))
    for target, part in wheels["parts"].items():
        assert f"[{target}]" in summary
        assert f"runs/55/artifacts/{part['artifact']}" in summary
    for target in ("linux/amd64", "linux/arm64", "darwin/amd64", "darwin/arm64"):
        host = tmp_path / target
        host.mkdir(parents=True)
        packages.paired_wheel(host, info, target=target)
        (path,) = (host / "wheels").iterdir()
        verify_wheel(path, VERSION, target, SHA)
        assert catalog.digest(path) == wheels["files"][path.name]
    with pytest.raises(ValueError, match="source"):
        packages.paired_wheel(tmp_path, info)


@pytest.mark.parametrize(
    "bad",
    [
        "attempt",
        "controller",
        "run",
        "no_admission",
        "stale",
        "head",
        "duplicate",
        "missing",
        "digest",
        "swapped",
        "embedded_commit",
        "actor",
    ],
)
def test_no_handoff_for_partial_rerun_or_unverified_platform(tmp_path, build, bad):
    job, records, bodies, upload = build
    if bad == "attempt":
        job["run_attempt"] -= 1
    elif bad == "controller":
        job["head_sha"] = SHA
    elif bad == "run":
        job["run_id"] += 1
    elif bad == "no_admission":
        job["conclusion"] = "cancelled"
    elif bad == "stale":
        records[2]["created_at"] = "2026-12-10T08:59:59Z"
    elif bad == "head":
        records[2]["workflow_run"]["head_sha"] = SHA
    elif bad == "duplicate":
        records.append(records[2])
    elif bad == "missing":
        records.pop()
    elif bad == "digest":
        bodies["actions/artifacts/12/zip"] += b"changed"
    elif bad == "swapped":
        records[2]["name"], records[0]["name"] = records[0]["name"], records[2]["name"]
    elif bad == "embedded_commit":
        upload("linux/amd64", commit=SHA[:7] + "c" * 33)
    elif bad == "actor":
        upload("linux/amd64", commit=SHA, include_actor=False)
    with pytest.raises(ValueError):
        cli.plan(tmp_path)
    assert not (tmp_path / "output").exists()
    assert "parts" not in cli.read(tmp_path / "report/identity.json")


@pytest.mark.parametrize("fault", ["artifact", "digest", "wheel"])
def test_device_rejects_replacement_after_the_controller_checks(tmp_path, build, fault):
    info = plan(tmp_path)
    _, records, *_ = build
    target = "linux/amd64"
    if fault == "wheel":
        name = packages.native_wheel(info, target)["file"]
        info["parts"]["wheels"]["files"][name] = "0" * 64
    elif fault == "artifact":
        records[2]["id"] += 1
    else:
        records[2]["digest"] = "sha256:" + "0" * 64
    host = tmp_path / "host"
    host.mkdir()
    with pytest.raises(ValueError):
        packages.paired_wheel(host, info, target=target)


@pytest.mark.parametrize("track", ["internal", "stable"])
def test_pinned_package_uses_existing_verified_archive(
    tmp_path, build, monkeypatch, track
):
    info = plan(tmp_path)
    info["track"] = track
    if track == "stable":
        info["package_version"] = "0.5.7"
    path = write_wheel(
        tmp_path,
        "linux/arm64",
        version=info["package_version"],
        commit=SHA,
        abi="cp312-abi3",
    )
    value = catalog.digest(path)
    record = {"id": 101, "digest": "sha256:" + "c" * 64}
    info["parts"]["wheels"] = {
        "run": "81/2",
        "files": {path.name: value},
        "artifact": 101,
        "digest": record["digest"],
    }

    def attempt(key, ref, sha, mode):
        assert (key, ref, sha, mode) == ("wheels", "81/2", SHA, track)
        return {"id": 81, "run_attempt": 2}

    def artifact(run, name):
        assert run["id"] == 81 and name == f"mobe-wheels-{track}-{SHA}-2"
        return record

    def download(found, dest):
        assert found == record
        with zipfile.ZipFile(dest, "w") as file:
            file.write(path, path.name)

    monkeypatch.setattr(source, "attempt", attempt)
    monkeypatch.setattr(source, "artifact", artifact)
    monkeypatch.setattr(source, "download", download)
    host = tmp_path / "host"
    host.mkdir()
    packages.paired_wheel(host, info, target="linux/arm64")
    assert catalog.digest(host / "wheels" / path.name) == value
