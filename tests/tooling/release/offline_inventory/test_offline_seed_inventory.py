"""The signed inventory binds the expanded wheel, its rebuilt bytes and the target."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[4] / "packaging/clients/offline_seed/inventory.py"
COMMIT = "a" * 40
NAME = "mobe-0.5.6-cp312-abi3-macosx_13_0_arm64.whl"


@pytest.fixture
def inventory(monkeypatch):
    spec = importlib.util.spec_from_file_location("inventory", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def rebuild(expanded, output):
        output.write_bytes((expanded / "native").read_bytes())
        return hashlib.sha256(output.read_bytes()).hexdigest()

    monkeypatch.setattr(module, "_rebuild", rebuild)
    monkeypatch.setattr(module.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(module.sys, "platform", "darwin")
    return module


@pytest.fixture
def seed(tmp_path):
    root = tmp_path / "seed with spaces"
    for name in ("python/bin/python3.12", "uv", "inventory.py", "wheels.py", f"wheels/{NAME}/native"):
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"original")
        path.chmod(0o755)
    inputs = dict(sourceCommit=COMMIT, target="aarch64-apple-darwin", track="stable", pythonVersion="3.12.16", uvVersion="0.11.7", wheel=NAME)
    (root / "inputs.json").write_text(json.dumps(inputs))
    return root


def test_digest_changes_on_signing_and_covers_rebuilt_wheel(seed, inventory, tmp_path):
    before = inventory.seal(seed, COMMIT)
    (seed / "wheels" / NAME / "native").write_bytes(b"signed")
    after = inventory.seal(seed, COMMIT)
    assert before != after
    assert inventory.seal(seed, COMMIT) == after
    with pytest.raises(ValueError):
        inventory.verify(seed, COMMIT, before)
    inventory.verify(seed, COMMIT, after)
    target = tmp_path / "wheelhouse"
    inventory.materialize(seed, target)
    assert (target / NAME).read_bytes() == b"signed"
    assert (target / "SHA256SUMS").read_text() == f"{hashlib.sha256(b'signed').hexdigest()}  {NAME}\n"
    assert after == hashlib.sha256((seed / "SHA256SUMS").read_bytes()).hexdigest()


@pytest.mark.parametrize("change", ["replace", "extra", "missing", "symlink", "directory", "sums", "mode", "escape"])
def test_tree_changes_are_rejected(seed, inventory, change):
    digest = inventory.seal(seed, COMMIT)
    path = seed / "uv"
    if change == "replace":
        path.write_bytes(b"new")
    elif change == "extra":
        (seed / "unlisted").touch()
    elif change == "missing":
        path.unlink()
    elif change == "symlink":
        path.unlink()
        path.symlink_to(seed / "inventory.py")
    elif change == "directory":
        (seed / "extra").mkdir()
    elif change == "sums":
        (seed / "SHA256SUMS").write_text("")
    elif change == "mode":
        path.chmod(0o644)
    else:
        (seed / "extra").symlink_to(seed.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        inventory.verify(seed, COMMIT, digest)


def test_wrong_requested_commit_and_resource_target(seed, inventory):
    digest = inventory.seal(seed, COMMIT)
    with pytest.raises(ValueError):
        inventory.verify(seed, "c" * 40, digest)
    path = seed / "inputs.json"
    inputs = json.loads(path.read_text())
    inputs["target"] = "x86_64-apple-darwin"
    path.write_text(json.dumps(inputs))
    with pytest.raises(ValueError):
        inventory.seal(seed, COMMIT)


def test_wrong_host_does_not_materialize(seed, inventory, tmp_path, monkeypatch):
    inventory.seal(seed, COMMIT)
    monkeypatch.setattr(inventory.platform, "machine", lambda: "x86_64")
    with pytest.raises(ValueError):
        inventory.materialize(seed, tmp_path / "output")
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("track", ["stable", "nightly", "internal"])
def test_the_sealed_manifest_names_the_seed_track(seed, inventory, track):
    path = seed / "inputs.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "track": track}))
    inventory.seal(seed, COMMIT)
    assert json.loads((seed / "manifest.json").read_text())["track"] == track
    assert inventory.track(seed) == track


@pytest.mark.parametrize("track", [None, "", "beta", "Stable"])
def test_a_seed_without_a_known_track_is_refused(seed, inventory, track):
    path = seed / "inputs.json"
    inputs = {key: value for key, value in json.loads(path.read_text()).items() if key != "track"}
    if track is not None:
        inputs["track"] = track
    path.write_text(json.dumps(inputs))
    with pytest.raises(ValueError, match="track"):
        inventory.seal(seed, COMMIT)


def test_a_track_changed_after_sealing_fails_verification(seed, inventory):
    digest = inventory.seal(seed, COMMIT)
    manifest = seed / "manifest.json"
    manifest.write_text(manifest.read_text().replace('"track": "stable"', '"track": "internal"'))
    with pytest.raises(ValueError):
        inventory.verify(seed, COMMIT, digest)
    with pytest.raises(ValueError):
        inventory.track(seed)
