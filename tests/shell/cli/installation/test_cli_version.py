"""`mobe version` reports local identity only and never probes the registry."""

from __future__ import annotations

import tomllib
from importlib.metadata import version as distribution_version
from pathlib import Path

import pytest

from mobe import __version__

import mobe.core.app.updates as updates
import mobe.cli.commands.meta.commands as _cli_owner_1
from tests.support.upgrade_channel import script_installation, wheel_name


def test_declared_distribution_and_runtime_versions_match() -> None:
    """Every place that states the version must state the same one.

    The declared version moved out of ``pyproject.toml`` into ``VERSION``
    (pyproject now marks it dynamic), so this reads the file the build reads.
    The check matters more after that move, not less: the number lives in one
    place and is copied into others, and a copy that drifts is exactly what
    "0.4.6 names 358 trees" looked like from the outside.
    """

    root = Path(__file__).resolve().parents[4]
    declared = (root / "VERSION").read_text(encoding="utf-8").strip()

    assert distribution_version("mobe") == declared
    assert __version__ == declared


def test_the_lockfile_does_not_restate_the_version() -> None:
    """⭐ uv records no version for a dynamic-version package -- keep it that way.

    ``uv lock`` replaced this project's ``version = "0.4.6"`` line with
    ``(dynamic)`` and dropped the key entirely. That is the point of the move,
    not an accident of it: a lockfile that restated the number would be a
    second place to change, and the whole defect being fixed is that one
    number lived in a place nobody had to update.

    So this asserts the ABSENCE, which needs its own positive control --
    otherwise a typo in the package name would produce the same pass. The
    control is that the entry is found at all, and that other packages in the
    same lockfile do carry versions, which proves the key is one this reader
    can see.
    """

    root = Path(__file__).resolve().parents[4]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))

    ours = [p for p in lock["package"] if p["name"] == "mobe"]
    assert len(ours) == 1, f"expected exactly one mobe entry, got {len(ours)}"
    assert "version" not in ours[0], (
        "uv.lock restates the version; with a dynamic version it must not, or "
        "VERSION stops being the only place the number lives"
    )

    # Positive control: this reader CAN see a `version` key when one is there.
    others_with_version = [p for p in lock["package"] if "version" in p]
    assert others_with_version, (
        "no package in uv.lock has a version key at all -- the assertion above "
        "would pass even if the key were simply unreadable"
    )


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(updates.CHANNEL_BASE_ENV, raising=False)


def _write_receipt(version: str, *, track: str = "nightly") -> None:
    updates.write_install_receipt(
        track=track,
        wheel_asset_name=wheel_name(version),
        wheel_sha256="a" * 64,
        installed_version=version,
    )


def test_version_reports_pep440_package_version_and_semver_local_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(
        updates,
        "read_installation",
        lambda: updates.Installation(version=__version__, url=None),
    )

    result = _cli_owner_1._version_result()

    assert result["packageVersion"] == __version__
    assert result["localVersion"] == _cli_owner_1._semantic_version(__version__)
    assert result["ok"] is True
    assert result["registry"] == "https://dl.hyprial.com"
    assert result["persistentUpdateSource"] == result["registry"]
    assert result["installOrigin"] is None
    assert result["installKind"] == updates.INSTALL_KIND_LOCAL
    assert result["track"] is None
    assert "dependencyLock" not in result
    assert "warning" not in result
    assert "latestVersion" not in result
    assert "upgradeAvailable" not in result
    assert "resolvedVersion" not in result
    assert "registryCheck" not in result


def test_version_fallback_uses_package_version_constant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(
        updates,
        "read_installation",
        lambda: updates.Installation(version=None, url=None),
    )

    result = _cli_owner_1._version_result()

    assert result["packageVersion"] == __version__
    assert result["localVersion"] == _cli_owner_1._semantic_version(__version__)


def test_version_reports_the_script_install_track_from_the_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolate(monkeypatch, tmp_path)
    installation = script_installation("0.5.5.6+g940c665")
    monkeypatch.setattr(updates, "read_installation", lambda: installation)
    _write_receipt("0.5.5.6+g940c665", track="nightly")

    result = _cli_owner_1._version_result()

    assert result["installKind"] == updates.INSTALL_KIND_SCRIPT
    assert result["track"] == "nightly"
    assert result["registry"] == "https://dl.hyprial.com/wheel/nightly"
    assert result["persistentUpdateSource"] == result["registry"]
    assert result["installOrigin"] == installation.url


def test_version_without_a_matching_receipt_is_a_developer_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file:// wheel whose receipt names another wheel is not a script install."""

    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(
        updates, "read_installation", lambda: script_installation("0.5.5.6+g940c665")
    )
    _write_receipt("0.5.5.5", track="stable")

    result = _cli_owner_1._version_result()

    assert result["installKind"] == updates.INSTALL_KIND_LOCAL
    assert result["track"] is None
    assert result["registry"] == "https://dl.hyprial.com"


@pytest.mark.parametrize(
    ("installation", "kind"),
    (
        (updates.Installation(version="0.5.5.5", url=None, from_package_index=True), updates.INSTALL_KIND_INDEX),
        (
            updates.Installation(version="0.5.5.5", url="https://github.com/Hyprial/mobe.git", vcs=True),
            updates.INSTALL_KIND_VCS,
        ),
        (
            updates.Installation(version="0.5.5.5", url="file:///src/mobe", editable=True),
            updates.INSTALL_KIND_LOCAL,
        ),
    ),
)
def test_version_reports_developer_install_kinds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    installation: updates.Installation,
    kind: str,
) -> None:
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(updates, "read_installation", lambda: installation)

    result = _cli_owner_1._version_result()

    assert result["installKind"] == kind
    assert result["track"] is None


def test_version_never_reads_the_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Mutation guard: the manifest must stay out of mobe version.

    Even with an unreachable channel configured, version must not touch the
    network.  If someone adds a manifest read here, this test goes red.
    """

    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv(updates.CHANNEL_BASE_ENV, "http://127.0.0.1:9")
    calls: list[tuple[object, ...]] = []

    def must_not_probe(*args: object, **kwargs: object) -> str:
        calls.append((args, kwargs))
        raise AssertionError("mobe version must not read the update channel")

    monkeypatch.setattr(updates, "resolve_channel_wheel", must_not_probe)
    monkeypatch.setattr(updates, "fetch_manifest", must_not_probe)
    monkeypatch.setattr(
        updates, "read_installation", lambda: script_installation("0.5.5.6+g940c665")
    )
    _write_receipt("0.5.5.6+g940c665")

    result = _cli_owner_1._version_result()

    assert calls == []
    assert result["ok"] is True
    assert result["registry"] == "http://127.0.0.1:9/wheel/nightly"
