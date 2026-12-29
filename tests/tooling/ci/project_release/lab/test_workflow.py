"""The opt-in device setup does not change publishing, the gate or account permissions."""

import zipfile

import pytest
import yaml

from scripts.ci.project_release import catalog, paired, source
from scripts.ci.project_release.lab import entry
from tests.tooling.ci.project_release.devices.test_device_jobs import identity


def test_public_identity_is_bound_to_the_attempt_and_not_a_credential(
    monkeypatch, tmp_path
):
    info = identity()
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:5443")
    jobs = {}
    for role in paired.ROLES:
        work = tmp_path / role / "product-release"
        work.mkdir(parents=True)
        jobs[role] = work
        entry.register(work, info, role)

    def artifact(run, name):
        assert run == {"id": 55}
        assert name == "lab-public-55-3-B"
        return {"size_in_bytes": 780}

    monkeypatch.setattr(source, "artifact", artifact)

    def download(ref, archive):
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.write(entry.folder(jobs["B"]) / "identity.pem", "identity.pem")

    monkeypatch.setattr(source, "download", download)
    entry.fetch_peer(jobs["A"], info, "A")
    entry.trust(jobs["A"], info, "A")
    assert not (entry.folder(jobs["A"]) / "key.pem").exists()
    assert not list(jobs["A"].rglob("*.pem"))


@pytest.mark.parametrize("fault", ["oversize", "extra", "badfile", "badcert"])
def test_unexpected_peer_archive_cannot_publish_a_peer_cert(
    tmp_path, monkeypatch, fault
):
    work = tmp_path / "product-release"
    work.mkdir()
    entry.folder(work).mkdir()
    monkeypatch.setattr(
        source,
        "artifact",
        lambda *_: {"size_in_bytes": 9000 if fault == "oversize" else 123},
    )

    def archive(info, path):
        with zipfile.ZipFile(path, "w") as out:
            out.writestr(
                "anything" if fault == "badfile" else "identity.pem",
                b"a" * 5000 if fault == "badcert" else b"short",
            )
            if fault == "extra":
                out.writestr("other", b"junk")

    monkeypatch.setattr(source, "download", archive)
    with pytest.raises(ValueError):
        entry.fetch_peer(work, identity(), "A")
    assert not (entry.folder(work) / "peer.pem").exists()


def test_only_pair_jobs_request_our_public_fixture():
    data = (catalog.ROOT / ".github/workflows/project-release.yml").read_text()
    flow = yaml.load(data, Loader=yaml.BaseLoader)
    assert flow["permissions"] == {"actions": "read", "contents": "read"}
    assert "secrets." not in data and "staging" not in data
    devices = flow["jobs"]["devices"]
    assert devices["env"][entry.ENDPOINT] == "${{ vars.MOBE_PRODUCT_LAB_ENDPOINT }}"
    for name in ("acceptance", "aggregate"):
        assert entry.ENDPOINT not in str(flow["jobs"][name])
    items = devices["steps"]
    (upload,) = [
        s for s in items if s.get("with", {}).get("name", "").startswith("lab-public-")
    ]
    assert upload["with"]["path"].endswith("/lab-identity/identity.pem")
    assert "key.pem" not in upload["with"]["path"]
    assert upload["if"] == "steps.lab.outputs.active == 'true'"
    (build,) = [s for s in items if "cmd/mobe-tailcat-labrelay" in s.get("run", "")]
    assert devices["env"]["PAIR_ROLE"] == "${{ matrix.role }}"
    assert "env.PAIR_ROLE == 'A'" in build["if"]
    assert upload["with"]["name"].endswith("-${{ env.PAIR_ROLE }}")
    (wait,) = [s for s in items if "device_jobs wait" in s.get("run", "")]
    (run,) = [s for s in items if "device_jobs run" in s.get("run", "")]
    assert (
        items.index(build) < items.index(upload) < items.index(wait) < items.index(run)
    )
    assert "GH_TOKEN" in wait["env"] and "env" not in run
    assert ".venv/bin/python" in run["run"]
    assert "if" not in run


@pytest.mark.parametrize("configured,expected", [(True, True), (False, False)])
def test_register_and_wait_use_the_same_plan(
    tmp_path, monkeypatch, configured, expected
):
    import sys
    from scripts.ci.project_release import device_jobs
    from tests.tooling.ci.project_release.devices.test_device_jobs import inventory

    inventory(monkeypatch, registered=False)
    info = identity()
    work = tmp_path / "product-release"
    work.mkdir()
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("PAIR_ROLE", "B")
    monkeypatch.setenv(entry.ENDPOINT, "lab.invalid:9876" if configured else "")
    output = tmp_path / "outputs"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(device_jobs, "read_plan", lambda _: {"identity": info})
    calls = []
    monkeypatch.setattr(
        device_jobs, "rendezvous", lambda data, *, lab: calls.append(("barrier", lab))
    )
    monkeypatch.setattr(
        entry, "fetch_peer", lambda root, meta, side: calls.append(("fetch", side))
    )
    for step in ["register", "wait"]:
        monkeypatch.setattr(sys, "argv", ["device_jobs", step])
        assert device_jobs.main() == 0
    assert output.read_text() == ("active=true\n" if expected else "")
    assert calls == (
        [("barrier", True), ("fetch", "B")] if expected else [("barrier", False)]
    )
    assert (entry.folder(work) / "identity.pem").exists() == expected


def test_local_key_is_discarded_even_on_bad_public_identity(tmp_path):
    work = tmp_path / "product-release"
    store = entry.folder(work)
    store.mkdir()
    (store / "key.pem").write_text("placeholder")
    (store / "peer.pem").write_text("not a cert")
    (store / "identity.pem").write_text("not a cert")
    with pytest.raises(ValueError):
        entry.trust(work, identity(), "A")
    assert not (store / "key.pem").exists()
