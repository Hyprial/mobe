"""Fixture-crate tests for Rust Zenoh dependency and source boundaries."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from scripts.ci import check_rust_zenoh_deps as gate

from .support import write

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(gate.__file__).resolve().parents[2]


def violations(fixture: str) -> list[str]:
    report = gate.check(FIXTURES / fixture, loader=gate.manifest_inventory)
    return [row["kind"] for row in report["violations"]]


def test_clean_fixture_allows_private_zenoh_and_diagnostic_unstable_apis() -> None:
    assert violations("clean") == []


def test_only_mobe_transport_may_depend_on_zenoh() -> None:
    assert violations("foreign_dependency") == ["foreign-zenoh-dependency"]


def test_mobe_transport_requires_the_exact_pinned_version() -> None:
    assert violations("wrong_version") == ["zenoh-version"]


def test_public_item_signatures_must_not_leak_zenoh_types() -> None:
    assert violations("public_signature") == ["public-zenoh-signature"]


def test_unstable_apis_are_confined_to_diagnostics() -> None:
    assert violations("unstable_api") == ["unstable-api-outside-diagnostics"]


def test_unstable_listener_calls_outside_diagnostics_fail() -> None:
    source = (
        "fn watch(session: &zenoh::Session) {\n"
        "    session.info().transport_events_listener();\n"
        "    session.info().link_events_listener();\n"
        "}\n"
    )
    report = gate.source_violations("src/lib.rs", source)
    assert [row["kind"] for row in report] == ["unstable-api-outside-diagnostics"]
    assert set(report[0]["subjects"]) == {"transport_events_listener", "link_events_listener"}


def test_fully_qualified_zenoh_event_paths_outside_diagnostics_fail() -> None:
    source = "fn inspect(event: &zenoh::info::TransportEvent) {}\n"
    report = gate.source_violations("src/lib.rs", source)
    assert [row["kind"] for row in report] == ["unstable-api-outside-diagnostics"]
    assert report[0]["subjects"] == ["TransportEvent"]


def test_multiline_public_signature_and_comment_controls() -> None:
    leaked = "pub fn session(\n    &self,\n) -> Result<zenoh::Session, Error> {\n    todo!()\n}\n"
    assert [row["kind"] for row in gate.source_violations("src/lib.rs", leaked)] == ["public-zenoh-signature"]
    safe = (
        "pub struct Transport { session: zenoh::Session }\n"
        "fn private() -> zenoh::Session { todo!() }\n"
        "const TEXT: &str = \"link_events_listener\";\n"
        "pub fn documented() {}\n"
    )
    assert gate.source_violations("src/lib.rs", safe) == []


def test_public_trait_and_enum_signatures_are_checked_without_rejecting_private_bodies() -> None:
    trait = "pub trait Api { fn session(&self) -> zenoh::Session; }\n"
    enum = "pub enum Event { Session(zenoh::Session) }\n"
    for source in (trait, enum):
        assert [row["kind"] for row in gate.source_violations("src/lib.rs", source)] == ["public-zenoh-signature"]
    private_body = (
        "pub trait Api { fn session(&self) { "
        "let value: Option<zenoh::Session> = None; } }\n"
    )
    assert gate.source_violations("src/lib.rs", private_body) == []


def test_absent_transport_crate_passes(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "other-crate"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    report = gate.check(tmp_path, loader=gate.manifest_inventory)
    assert report["status"] == "PASS", json.dumps(report, indent=2)
    assert report["sources"] == 0


def test_s1_transport_crate_passes_on_the_current_tree() -> None:
    assert (ROOT / "crates/mobe-transport").is_dir()
    report = gate.check(ROOT, loader=gate.manifest_inventory)
    assert report["status"] == "PASS", json.dumps(report, indent=2)
    assert report["sources"] > 0


def test_offline_cargo_failure_falls_back_to_no_deps_then_toml() -> None:
    calls: list[list[str]] = []

    def unavailable(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="offline")

    packages = gate.load_metadata(FIXTURES / "clean", runner=unavailable)
    assert [package["name"] for package in packages] == ["mobe-transport"]
    assert len(calls) == 2
    assert "--locked" in calls[0] and "--offline" in calls[0]
    assert "--no-deps" not in calls[0]
    assert "--no-deps" in calls[1]
    assert "--locked" in calls[1] and "--offline" in calls[1]


def test_successful_cargo_metadata_uses_workspace_members_only() -> None:
    manifest = FIXTURES / "clean/Cargo.toml"
    document = {
        "workspace_members": ["transport"],
        "packages": [
            {
                "id": "transport",
                "name": "mobe-transport",
                "manifest_path": str(manifest),
                "dependencies": [{"name": "zenoh", "req": "=1.9.0"}],
            },
            {
                "id": "transitive",
                "name": "transitive",
                "manifest_path": "/transitive/Cargo.toml",
                "dependencies": [{"name": "zenoh", "req": "1.0.0"}],
            },
        ],
    }

    def success(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(document), stderr="")

    packages = gate.load_metadata(FIXTURES / "clean", runner=success)
    assert [package["name"] for package in packages] == ["mobe-transport"]
    assert packages[0]["dependencies"][0]["req"] == "=1.9.0"


def test_gate_wires_all_three_checks_into_the_static_job() -> None:
    workflow = (ROOT / ".github/workflows/gate.yml").read_text(encoding="utf-8")
    static = workflow.split("\n  pytest:\n", 1)[0]
    for command in (
        "gen_transport_families.py --check",
        "check_no_python_zenoh.py",
        "check_rust_zenoh_deps.py",
    ):
        assert command in static
    assert static.index("check_windows_portability") < static.index("gen_transport_families.py --check")
    assert static.index("gen_transport_families.py --check") < static.index("Install the locked environment")
    assert 'check_no_python_zenoh.py \\\n            --base-ref "${ZENOH_BASE_SHA}"' in static
    assert "github.event.pull_request.base.sha || github.event.before" in static


def test_restricted_visibility_is_not_public_api() -> None:
    restricted = (
        "pub(crate) fn sample(sample: zenoh::sample::Sample) {}\n"
        "pub(crate) struct Native {\n    pub(crate) session: zenoh::Session,\n}\n"
        "pub(super) fn open() -> zenoh::Session { todo!() }\n"
        "pub(in crate::session) fn close(session: zenoh::Session) {}\n"
    )
    assert gate.source_violations("src/lanes.rs", restricted) == []
    exported_field = "pub struct Native {\n    pub session: zenoh::Session,\n}\n"
    assert [row["kind"] for row in gate.source_violations("src/lib.rs", exported_field)] == ["public-zenoh-signature"]


@pytest.mark.parametrize(
    "source",
    [
        "pub struct S { pub id: u64, session: zenoh::Session }\n",
        "pub struct S {\n    pub map: HashMap<String, fn(u8) -> u8>,\n    session: zenoh::Session,\n}\n",
        "pub struct S(pub u64, zenoh::Session);\n",
        "pub struct S<T>(zenoh::Session, T) where T: Send;\n",
        "pub struct S { pub union: u64, session: zenoh::Session }\n",
        "pub struct S { pub id: u64 }\nstruct P { session: zenoh::Session }\n",
    ],
)
def test_a_private_field_beside_a_public_one_is_not_public_api(source: str) -> None:
    assert gate.source_violations("src/lib.rs", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "pub struct S { pub id: u64, pub session: zenoh::Session }\n",
        "pub struct S { pub map: HashMap<fn(u8) -> u8, zenoh::Session>, id: u64 }\n",
        "pub struct S(u64, pub zenoh::Session);\n",
        "pub struct S(pub (u64, zenoh::Session));\n",
        "pub struct S<F: Fn(zenoh::Session)>(F);\n",
        "pub struct S<F> where F: Fn(zenoh::Session) { call: F }\n",
        "pub struct S<T>(T) where T: Into<zenoh::Session>;\n",
        "pub use zenoh::Session;\n",
    ],
)
def test_a_public_field_or_bound_with_a_zenoh_type_is_public_api(source: str) -> None:
    assert [row["kind"] for row in gate.source_violations("src/lib.rs", source)] == ["public-zenoh-signature"]


def test_the_manifest_fallback_follows_path_dependencies_as_cargo_does(tmp_path: Path) -> None:
    write(tmp_path, "Cargo.toml", '[workspace]\nmembers = ["app"]\nexclude = ["left-out"]\n\n[workspace.dependencies]\nshared = { path = "shared" }\n')
    write(tmp_path, "app/Cargo.toml", '[package]\nname = "app"\n\n[dependencies]\nshared.workspace = true\n\n[target.\'cfg(unix)\'.dependencies]\nleft-out = { path = "../left-out" }\n')
    write(tmp_path, "shared/Cargo.toml", '[package]\nname = "shared"\n\n[build-dependencies]\ndeep = { path = "../deep" }\n')
    write(tmp_path, "deep/Cargo.toml", '[package]\nname = "deep"\n\n[dependencies]\nzenoh = "=1.9.0"\napp = { path = "../app" }\n')
    write(tmp_path, "left-out/Cargo.toml", '[package]\nname = "left-out"\n\n[dependencies]\nzenoh = "=1.9.0"\n')
    report = gate.check(tmp_path, loader=gate.manifest_inventory)
    assert report["packages"] == 3
    assert [(row["kind"], row["package"]) for row in report["violations"]] == [("foreign-zenoh-dependency", "deep")]


def test_transport_crate_workflow_runs_once_per_commit() -> None:
    workflow = (ROOT / ".github/workflows/transport-crate.yml").read_text(encoding="utf-8")
    triggers = workflow.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
    push, pull_request = triggers.split("  pull_request:\n", 1)
    assert "    branches: [dev]\n" in push
    assert "branches" not in pull_request
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in workflow
