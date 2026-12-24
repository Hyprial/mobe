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

import pytest

from tests.tooling.legal.notice_fixtures import CARGO_LOCKS, component, make_repo, write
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
    for artifact in notices.ARTIFACTS:
        selected = [c for c in manifest["components"] if artifact in c["artifacts"]]
        write(repo, f"packaging/legal/{artifact}/third-party-notices.md", notices.index_text(artifact, selected))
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


@pytest.mark.parametrize("bullet", [
    "- `third-party/cargo/serde/LICENSE`\n",
    "- `third-party/go/github.com__spf13__cobra/LICENSE`\n",
])
def test_an_index_missing_one_text_is_red(repo: Path, bullet: str) -> None:
    index = repo / "packaging/legal/wheel/third-party-notices.md"
    text = index.read_text()
    assert bullet in text
    index.write_text(text.replace(bullet, ""))
    assert notices.check_repo(repo) == [
        "packaging/legal/wheel/third-party-notices.md: does not match the manifest's components; "
        "rerun scripts/ci/third_party_notices.py"
    ]


NOTICE_ONLY = ["third-party/cargo/serde/NOTICE", "third-party/go/x/github.com__x__NOTICE.txt"]


@pytest.mark.parametrize(("field", "value", "message"), [
    ("license", "", "no license name recorded"),
    ("files", [], "no upstream license text recorded"),
    ("files", NOTICE_ONLY, "no upstream license text recorded"),
])
def test_the_check_refuses_a_component_without_a_license(repo: Path, field: str, value, message: str) -> None:
    manifest_path = repo / "packaging/legal/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    next(c for c in manifest["components"] if c["name"] == "serde")[field] = value
    manifest_path.write_text(json.dumps(manifest))
    assert f"serde 1.0.0: {message}" in notices.check_repo(repo)


@pytest.mark.parametrize(("license_name", "files", "message"), [
    ("", None, "no license name recorded"),
    ("MIT", {"third-party/go/x/NOTICE": "notice\n"}, "no upstream license text recorded"),
])
def test_the_generator_refuses_a_component_without_a_license(
    tmp_path: Path, license_name: str, files: dict | None, message: str
) -> None:
    components = make_repo(tmp_path)
    components.append(component("go", "example.test/x", "v1.0.0", notices.GO_SUM, license=license_name, texts=files))
    with pytest.raises(ValueError, match=message):
        notices.build_trees(tmp_path, components)


@pytest.mark.parametrize(("second", "refused"), [("first text\n", False), ("other text\n", True)])
def test_two_versions_of_a_go_module_must_share_their_texts(tmp_path: Path, second: str, refused: bool) -> None:
    components = make_repo(tmp_path)
    for version, text in (("v1.0.0", "first text\n"), ("v1.1.0", second)):
        texts = {"third-party/go/example.test__x/LICENSE": text}
        components.append(component("go", "example.test/x", version, notices.GO_SUM, texts=texts))
    if refused:
        with pytest.raises(ValueError, match="other bytes in another version"):
            notices.build_trees(tmp_path, components)
    else:
        notices.build_trees(tmp_path, components)
