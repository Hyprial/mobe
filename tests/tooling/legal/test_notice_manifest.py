"""Offline verification of the generated third-party notice bundle.

Generation happens on a networked development machine; CI only verifies.  The
tests here pin the offline half: lockfile hashes, the component set each
lockfile implies, the Apache-2.0 NOTICE rule, and the per-artifact trees
(``packaging/legal/wheel`` vs ``packaging/legal/dmg``).  No network and no
cargo/go/npm toolchain: collectors are replaced by tiny text files.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.tooling.legal.notice_fixtures import CARGO_LOCKS, write
import third_party_notices as notices


def test_a_complete_repo_passes(repo: Path) -> None:
    assert notices.check_repo(repo) == []


def test_dev_only_npm_packages_are_not_required(repo: Path) -> None:
    assert "vite" not in (repo / "packaging/legal/wheel/third-party-notices.md").read_text()
    assert notices.check_repo(repo) == []


def test_lockfile_change_without_regeneration_is_red(repo: Path) -> None:
    write(repo, CARGO_LOCKS[0], '[[package]]\nname = "serde"\nversion = "1.0.1"\n')
    errors = notices.check_repo(repo)
    assert any(CARGO_LOCKS[0] in error for error in errors)


def test_missing_component_is_named(repo: Path) -> None:
    manifest_path = repo / "packaging/legal/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["components"] = [c for c in manifest["components"] if c["name"] != "serde"]
    manifest_path.write_text(json.dumps(manifest))
    assert any("serde" in error for error in notices.check_repo(repo))


def test_extra_component_is_red(repo: Path) -> None:
    manifest_path = repo / "packaging/legal/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["components"].append(
        {
            "ecosystem": "cargo",
            "name": "unlocked",
            "version": "9.9.9",
            "license": "MIT",
            "notice": "absent-upstream",
            "artifacts": ["wheel"],
            "files": [],
            "source_lock": CARGO_LOCKS[0],
        }
    )
    manifest_path.write_text(json.dumps(manifest))
    assert any("unlocked" in error for error in notices.check_repo(repo))


def test_apache_notice_present_requires_a_notice_file(repo: Path) -> None:
    manifest_path = repo / "packaging/legal/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    target = next(c for c in manifest["components"] if c["name"] == "serde")
    target["license"] = "MIT OR Apache-2.0"
    target["notice"] = "present"
    manifest_path.write_text(json.dumps(manifest))
    assert any("NOTICE" in error for error in notices.check_repo(repo))


def test_apache_absent_upstream_is_an_explicit_decision(repo: Path) -> None:
    manifest_path = repo / "packaging/legal/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    target = next(c for c in manifest["components"] if c["name"] == "serde")
    target["license"] = "Apache-2.0"
    target["notice"] = "absent-upstream"
    manifest_path.write_text(json.dumps(manifest))
    assert notices.check_repo(repo) == []


def test_a_missing_text_file_is_red(repo: Path) -> None:
    (repo / "packaging/legal/wheel/third-party/cargo/serde/LICENSE").unlink()
    assert any("serde" in error for error in notices.check_repo(repo))


def test_dmg_tree_carries_only_shell_components(repo: Path) -> None:
    assert not (repo / "packaging/legal/dmg/third-party/cargo/serde").exists()
    assert (repo / "packaging/legal/dmg/third-party/cargo/tauri/LICENSE").is_file()
    assert (repo / "packaging/legal/dmg/third-party/vendored/Geist/OFL.txt").is_file()
    index = (repo / "packaging/legal/dmg/third-party-notices.md").read_text()
    assert "serde" not in index
    assert "tauri 2.0.0" in index


def test_a_deeper_text_file_would_miss_the_wheel_glob(repo: Path) -> None:
    deep = repo / "packaging/legal/wheel/third-party/cargo/serde/nested/LICENSE"
    deep.parent.mkdir(parents=True)
    deep.write_text("nested\n")
    assert any("third-party/<ecosystem>/<component>/<file>" in error for error in notices.check_repo(repo))


def test_safe_name_keeps_every_component_at_one_path_segment() -> None:
    assert notices.safe_name("@scope/pkg") == "@scope__pkg"
    assert notices.safe_name("github.com/spf13/cobra") == "github.com__spf13__cobra"
