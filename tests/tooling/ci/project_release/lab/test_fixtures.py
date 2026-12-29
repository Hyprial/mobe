"""The lab owns only temporary synthetic identities and product-facing state."""

from pathlib import Path
import json

import pytest

from scripts.ci.project_release.lab import fixtures

SESSION = "a" * 64


def test_vendor_pins_loopback_and_sends_only_member_credentials(tmp_path):
    data = dict(
        origin="https://127.0.0.1:45321",
        accounts=[
            {
                "email": "creator@example.com",
                "username": "owner",
                "password": "sender-value",
            },
            {
                "email": "tester-2@example.com",
                "username": "member",
                "password": "member-value",
            },
        ],
    )
    public = fixtures.bootstrap(data, "test cert")
    assert "sender-value" not in json.dumps(public)
    assert public["port"] == 45321
    assert "member-value" in json.dumps(public)
    assert "origin" not in public


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com",
        "http://127.0.0.1:8051",
        "https://127.0.0.1:8001/p",
        "https://other.invalid:8041",
        "https://127.0.0.1:22",
    ],
)
def test_no_external_login(origin):
    with pytest.raises(ValueError):
        fixtures.bootstrap({"origin": origin, "accounts": [{}, {}]}, "mock")


def test_exclusive_short_roots_and_cleanup_even_on_error(tmp_path):
    with pytest.raises(InterruptedError):
        with fixtures.roots(tmp_path, SESSION, "A", set()) as (base, manifest):
            assert base.parent == Path("/tmp").resolve()
            assert len(base.name.removeprefix("mobe-lab-")) == 24
            assert {p.name for p in base.iterdir()} == {"sender", "member"}
            assert len(str(base / "member/state/daemon.sock").encode()) < 104
            assert not base.stat().st_mode & 0o077
            assert manifest == tmp_path / "device-lab" / SESSION / "A" / "scope.json"
            assert not manifest.exists()
            assert json.loads((base / "sender/scope.json").read_text()) == dict(
                actor="sender", session=SESSION, role="A"
            )
            manifest.write_text("private")
            raise InterruptedError()
    assert not base.exists() and not manifest.exists()


def test_actor_not_reused_and_no_foreign_removal(tmp_path):
    with fixtures.roots(tmp_path, SESSION, "B", set()) as (base, _):
        assert {p.name for p in base.iterdir()} == {"member"}
        with pytest.raises(FileExistsError):
            with fixtures.roots(tmp_path, SESSION, "B", set()):
                pytest.fail("reused fixture")
        assert base.is_dir()


@pytest.mark.parametrize("wrong", ["../", "A/../../x", "unknown"])
def test_reject_invalid_role(tmp_path, wrong):
    with pytest.raises(ValueError):
        with fixtures.roots(tmp_path, SESSION, wrong, set()):
            pytest.fail("accepted unexpected role")


def test_reject_unsafe_parent(tmp_path):
    elsewhere = tmp_path / "unrelated"
    elsewhere.mkdir()
    (tmp_path / "device-lab").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError):
        with fixtures.roots(tmp_path, SESSION, "A", set()):
            pytest.fail("accepted symlink")
    assert not list(elsewhere.iterdir())


def test_mismatches_fail_closed():
    valid = (
        {"owner": "owner", "deviceId": "s"},
        {"owner": "viewer", "deviceId": "a"},
        {"owner": "viewer", "deviceId": "b"},
    )
    fixtures.verify_devices(*valid)
    for faulty in (
        valid[1],
        {"owner": "owner", "deviceId": "b"},
        {"owner": "other", "deviceId": "b"},
        {"owner": "viewer", "deviceId": ""},
    ):
        with pytest.raises(ValueError):
            fixtures.verify_devices(*valid[:2], faulty)


def test_empty_group_allows_membership_notices_but_no_user_messages():
    from scripts.ci.project_release.lab import rooms

    assert rooms.empty([{"messageClass": "system"}])
    assert rooms.empty([])
    assert not rooms.empty([{"messageClass": "system"}, {"messageClass": "user"}])
    assert not rooms.empty([{}])
