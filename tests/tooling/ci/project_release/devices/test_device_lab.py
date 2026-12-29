"""The 64-character session identifies a scope, never a daemon home."""

import json
import os

import pytest

from scripts.ci.project_release import catalog, device_lab, execute
from tests.tooling.ci.project_release.devices.samples import provisioned


def test_missing_device_scope_never_launches_a_test(tmp_path, monkeypatch):
    case = next(c for c in catalog.load("3181") if c.code == "F27.02")
    monkeypatch.setattr(execute.subprocess, "run", lambda *a, **kw: pytest.fail("ran"))
    job = {"role": "B", "session": "a" * 64}
    row = execute.run_file("adapter.py", [case], "b" * 40, "c" * 64, tmp_path, pair=job)
    assert row[case.code] == {"status": "BLOCKED", "reason": "device"}


@pytest.mark.parametrize("role", ["A", "B"])
def test_socket_does_not_inherit_the_long_package_path(tmp_path, role):
    work = tmp_path / ("x" * 150)
    work.mkdir()
    job = {"role": role, "session": "c" * 64}
    with provisioned(work, job) as (root, meta):
        assert len(os.fsencode(meta / "member/state/daemon.sock")) >= 104
        assert device_lab.locate(work, job, "F27.02") == root
        assert root.resolve() == root
        assert (root / "sender").exists() == (role == "A")
        endpoint = root / "member/state/daemon.sock"
        assert endpoint.is_socket() and len(os.fsencode(endpoint)) < 104
    assert not root.exists()


@pytest.mark.parametrize(
    "bad",
    [
        "wrong-role",
        "old-session",
        "wrong-actor",
        "traversal",
        "same-group",
        "world-readable",
        "other-owner",
        "alias",
        "missing-backend",
        "hidden-sender",
    ],
)
def test_reject_unscoped_device_directory(tmp_path, monkeypatch, bad):
    job = {"role": "B", "session": "a" * 64}
    with provisioned(tmp_path, job) as (root, meta):
        scope = meta / "scope.json"
        data = json.loads(scope.read_text())
        member = root / "member"
        if bad == "wrong-role":
            data["role"] = "A"
        elif bad == "old-session":
            data["session"] = "b" * 64
        elif bad == "wrong-actor":
            (member / "scope.json").write_text(json.dumps({**job, "actor": "sender"}))
        elif bad == "traversal":
            data["labId"] = "../../other"
        elif bad == "same-group":
            data["groups"] = ["one", "one"]
        elif bad == "world-readable":
            member.chmod(0o755)
        elif bad == "other-owner":
            monkeypatch.setattr(os, "getuid", lambda: -1)
        elif bad == "alias":
            (member / "home").rename(member / "original")
            (member / "home").symlink_to(member / "original", target_is_directory=True)
        elif bad == "missing-backend":
            (member / "state").rename(member / "saved")
            (member / "state").mkdir(mode=0o700)
        elif bad == "hidden-sender":
            (root / "sender").mkdir(mode=0o700)
        scope.write_text(json.dumps(data))
        with pytest.raises((ValueError, OSError)):
            device_lab.locate(tmp_path, job, "F26.04")
