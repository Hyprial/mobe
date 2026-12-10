"""The installer receipt is the single source of truth for the update track."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

import mobe.core.app.updates as updates

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "install.sh").is_file())


def _env(tmp_path: Path) -> dict[str, str]:
    return {"XDG_CONFIG_HOME": str(tmp_path / "config")}


def _install(track: str = "nightly", **overrides: Any) -> dict[str, Any]:
    install = {
        "track": track,
        "method": "wheel",
        "installed_at": "2026-12-10T00:00:00Z",
        "selected_version": "0.5.5.6+g940c665",
        "installed_version": "0.5.5.6+g940c665",
        "wheel_version": "0.5.5.6+g940c665",
        "wheel_asset_name": "mobe-0.5.5.6+g940c665-cp312-abi3-manylinux_2_17_x86_64.whl",
        "wheel_sha256": "AB" * 32,
        "wheel_sha256_index": "ab" * 32,
        "wheel_sha256_match": "true",
        "digest_verification": "pass",
        "degraded": "false",
    }
    install.update(overrides)
    return install


def _write(tmp_path: Path, record: Any) -> Path:
    path = tmp_path / "config" / "mobe" / "install.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_receipt_lives_where_the_installers_write_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert updates.receipt_path(_env(tmp_path)) == tmp_path / "config" / "mobe" / "install.json"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert updates.receipt_path({}) == tmp_path / "home" / ".config" / "mobe" / "install.json"


def test_a_valid_receipt_is_read_with_a_lowercase_digest(tmp_path: Path) -> None:
    _write(tmp_path, {"schema": 1, "install": _install()})
    receipt = updates.read_install_receipt(_env(tmp_path))
    assert receipt is not None
    assert receipt.track == "nightly"
    assert receipt.wheel_sha256 == "ab" * 32
    assert receipt.installed_version == "0.5.5.6+g940c665"


@pytest.mark.parametrize(
    "record",
    (
        "not json",
        [],
        {"schema": 2, "install": _install()},
        {"schema": 1, "install": _install(method="git")},
        {"schema": 1, "install": _install(track="beta")},
        {"schema": 1, "install": _install(wheel_sha256="")},
        {"schema": 1, "install": _install(installed_version=None)},
        {"schema": 1},
    ),
)
def test_anything_but_a_schema_1_wheel_receipt_reads_as_none(tmp_path: Path, record: Any) -> None:
    path = tmp_path / "config" / "mobe" / "install.json"
    path.parent.mkdir(parents=True)
    path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
    assert updates.read_install_receipt(_env(tmp_path)) is None


def test_a_missing_receipt_reads_as_none(tmp_path: Path) -> None:
    assert updates.read_install_receipt(_env(tmp_path)) is None


def test_the_upgrade_receipt_has_exactly_the_install_sh_schema(tmp_path: Path) -> None:
    template = re.search(r"printf '(\{\"schema\":1,.*?\})\\n'", (ROOT / "install.sh").read_text())
    assert template is not None
    installer_keys = re.findall(r'"([a-z0-9_]+)":', template.group(1))
    updates.write_install_receipt(
        track="stable",
        wheel_asset_name="mobe-0.5.5.7-py3-none-win_amd64.whl",
        wheel_sha256="CD" * 32,
        installed_version="0.5.5.7",
        environ=_env(tmp_path),
    )
    path = updates.receipt_path(_env(tmp_path))
    written = json.loads(path.read_text(encoding="utf-8"))
    assert ["schema", "install", *written["install"]] == installer_keys
    assert written["install"]["wheel_sha256"] == "cd" * 32
    assert written["install"]["method"] == "wheel"
    assert [item.name for item in path.parent.iterdir()] == ["install.json"]


def test_changing_the_track_rewrites_only_the_track(tmp_path: Path) -> None:
    original = _install()
    _write(tmp_path, {"schema": 1, "install": original, "extra": {"kept": True}})
    updated = updates.write_receipt_track("stable", _env(tmp_path))
    assert updated.track == "stable"
    written = json.loads(updates.receipt_path(_env(tmp_path)).read_text(encoding="utf-8"))
    assert written["install"] == {**original, "track": "stable"}
    assert written["extra"] == {"kept": True}


def test_changing_the_track_needs_a_receipt_and_a_known_track(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no installer receipt"):
        updates.write_receipt_track("stable", _env(tmp_path))
    _write(tmp_path, {"schema": 1, "install": _install()})
    with pytest.raises(ValueError, match="updateTrack must be one of"):
        updates.write_receipt_track("beta", _env(tmp_path))
    assert updates.read_install_receipt(_env(tmp_path)).track == "nightly"  # type: ignore[union-attr]
