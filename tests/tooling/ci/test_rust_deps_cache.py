"""The Rust dependency cache of gate.yml: who writes it, its key and its content."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
SPEC = importlib.util.spec_from_file_location("rust_deps_cache", ROOT / "scripts/ci/rust_deps_cache.py")
CACHE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CACHE)

SHA = "55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
RESTORE = f"actions/cache/restore@{SHA}"
SAVE = f"actions/cache/save@{SHA}"
DEV_PUSH = ("github.event_name == 'push'", "github.ref == 'refs/heads/dev'")
KINDS = {
    "pytest": {"abi3": "crates/target"},
    "gui-unit": {"abi3": "crates/target"},
    "native-conformance": {"free-threaded": "crates/target-ft", "abi3": "crates/target"},
}


def workflows() -> dict[str, dict]:
    return {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(WORKFLOWS.glob("*.yml"))}


def key_of(kind: str) -> str:
    return (
        "rust-deps-v1-${{ runner.os }}-${{ runner.arch }}-rust${{ env.RUST_VERSION }}-"
        + kind
        + "-${{ hashFiles('crates/Cargo.lock', 'scripts/build/build_native_engine.sh') }}"
    )


def paths_of(target: str) -> list[str]:
    return [f"{target}/release/{folder}" for folder in (".fingerprint", "build", "deps")]


def conjuncts(step: dict) -> list[str]:
    return step.get("if", "").split(" && ")


def job_offenders(name: str, steps: list[dict]) -> list[str]:
    found = []
    runs = [step.get("run", "") for step in steps]
    builds = [index for index, run in enumerate(runs) if "build_native_engine.sh" in run]
    restores = {
        step["id"]: (index, step) for index, step in enumerate(steps) if step.get("uses") == RESTORE
    }
    kinds = {}
    for ident, (index, step) in restores.items():
        settings = step["with"]
        if set(settings) != {"path", "key"}:
            found.append(f"{name}/{ident}: restore takes only path and key, got {sorted(settings)}")
        kind = next((kind for kind in KINDS.get(name, {}) if settings.get("key") == key_of(kind)), None)
        if kind is None:
            found.append(f"{name}/{ident}: key is not target, Rust version, kind, lock file and build script: {settings.get('key')}")
            continue
        kinds[kind] = ident
        target = KINDS[name][kind]
        if settings["path"].split() != paths_of(target):
            found.append(f"{name}/{ident}: restores more or other than the dependency directories")
        hit = f"${{{{ steps.{ident}.outputs.cache-hit }}}}"
        cold = [
            at
            for at, other in enumerate(steps)
            for variable, value in other.get("env", {}).items()
            if value == hit
            and any(
                line.endswith(f'rust_deps_cache.py discard {target} --hit "${{{variable}}}"')
                for line in runs[at].splitlines()
            )
        ]
        if not (builds and cold and index < cold[0] < builds[0]):
            found.append(f"{name}/{ident}: no discard of {target} by its own hit between the restore and the build")
    if set(kinds) != set(KINDS.get(name, {})):
        found.append(f"{name}: restores {sorted(kinds)}, expected {sorted(KINDS.get(name, {}))}")
    for index, step in enumerate(steps):
        if step.get("uses") != SAVE:
            continue
        label = f"{name}/{step.get('name')}"
        if "||" in step.get("if", "") or not set(DEV_PUSH) <= set(conjuncts(step)):
            found.append(f"{label}: a save must require a push to dev")
        ident = next((i for i in restores if step["with"].get("key") == f"${{{{ steps.{i}.outputs.cache-primary-key }}}}"), None)
        if ident is None:
            found.append(f"{label}: saves under a key that no restore of this job computed")
            continue
        restored = restores[ident][1]["with"]
        if set(step["with"]) != {"path", "key"} or step["with"]["path"] != restored["path"]:
            found.append(f"{label}: saves other paths than it restores")
        target = restored["path"].split()[0].split("/release/")[0]
        before = steps[index - 1]
        if not before.get("run", "").endswith(f"rust_deps_cache.py prune {target}") or before.get("if") != step.get("if"):
            found.append(f"{label}: our own crates are not removed from {target} right before the save")
        verdicts = [at for at, run in enumerate(runs) if "native_conformance.py verify" in run]
        if not (verdicts and verdicts[-1] < index - 1):
            found.append(f"{label}: the cache is pruned or saved before the tests have their verdict")
    return found


def offenders(documents: dict[str, dict]) -> list[str]:
    found = []
    writers = []
    for file, document in documents.items():
        for name, job in document["jobs"].items():
            steps = job.get("steps") or []
            for step in steps:
                uses = str(step.get("uses", ""))
                if "cache" not in uses.split("@")[0]:
                    continue
                if file != "gate.yml":
                    found.append(f"{file}/{name}: {uses}: only gate.yml has a build cache")
                elif uses not in (RESTORE, SAVE):
                    found.append(f"{file}/{name}: {uses}: only the pinned restore and save are allowed")
                elif uses == SAVE:
                    writers.append((name, step["with"].get("key")))
            if file == "gate.yml":
                found.extend(job_offenders(name, steps))
    expected = [
        ("native-conformance", "${{ steps.rust_deps.outputs.cache-primary-key }}"),
        ("native-conformance", "${{ steps.rust_deps_ft.outputs.cache-primary-key }}"),
    ]
    if sorted(writers) != expected:
        found.append(f"gate.yml: one writer per kind expected, got {sorted(writers)}")
    return found


def test_the_workflows_keep_every_cache_rule():
    assert offenders(workflows()) == []


def steps(documents: dict, job: str) -> list[dict]:
    return documents["gate.yml"]["jobs"][job]["steps"]


def using(documents: dict, job: str, uses: str) -> dict:
    return next(step for step in steps(documents, job) if step.get("uses") == uses)


def pruning(documents: dict, target: str) -> dict:
    entries = steps(documents, "native-conformance")
    return next(step for step in entries if step.get("run", "").endswith(f"rust_deps_cache.py prune {target}"))


def swap_hits(documents: dict) -> None:
    step = next(step for step in steps(documents, "native-conformance") if "HIT_FT" in step.get("env", {}))
    env = step["env"]
    env["HIT"], env["HIT_FT"] = env["HIT_FT"], env["HIT"]


def save_before_the_tests(documents: dict) -> None:
    entries = steps(documents, "native-conformance")
    index = entries.index(using(documents, "native-conformance", SAVE))
    pair = entries[index - 1 : index + 1]
    del entries[index - 1 : index + 1]
    tests = next(at for at, step in enumerate(entries) if "conformance/actor_engine" in step.get("run", ""))
    entries[tests:tests] = pair


def drop(documents: dict, job: str, fragment: str) -> None:
    entries = steps(documents, job)
    entries.remove(next(step for step in entries if fragment in step.get("run", "")))


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda d: using(d, "native-conformance", SAVE).update({"if": "steps.scope.outputs.selected == 'true'"}), "must require a push to dev"),
        (lambda d: using(d, "native-conformance", SAVE).update({"if": " && ".join(DEV_PUSH) + " || always()"}), "must require a push to dev"),
        (lambda d: using(d, "pytest", RESTORE).update({"uses": f"actions/cache@{SHA}"}), "only the pinned restore and save"),
        (lambda d: using(d, "pytest", RESTORE).update({"uses": "actions/cache/restore@v6"}), "only the pinned restore and save"),
        (lambda d: using(d, "gui-unit", RESTORE)["with"].update({"restore-keys": "rust-deps-v1-"}), "takes only path and key"),
        (lambda d: using(d, "gui-unit", RESTORE)["with"].update({"key": key_of("abi3").replace("rust${{ env.RUST_VERSION }}-", "")}), "key is not target"),
        (lambda d: using(d, "gui-unit", RESTORE)["with"].update({"key": key_of("abi3").replace("${{ runner.arch }}-", "")}), "key is not target"),
        (lambda d: using(d, "gui-unit", RESTORE)["with"].update({"key": key_of("abi3").split("-${{ hashFiles")[0]}), "key is not target"),
        (lambda d: using(d, "gui-unit", RESTORE)["with"].update({"key": key_of("free-threaded")}), "key is not target"),
        (lambda d: using(d, "gui-unit", RESTORE)["with"].update({"key": key_of("abi3").replace(", 'scripts/build/build_native_engine.sh'", "")}), "key is not target"),
        (swap_hits, "no discard of crates/target-ft by its own hit"),
        (swap_hits, "no discard of crates/target by its own hit"),
        (save_before_the_tests, "before the tests have their verdict"),
        (lambda d: using(d, "pytest", RESTORE)["with"].update({"path": "crates/target"}), "other than the dependency directories"),
        (lambda d: drop(d, "gui-unit", "rust_deps_cache.py discard"), "no discard"),
        (lambda d: steps(d, "native-conformance").remove(pruning(d, "crates/target")), "our own crates are not removed from crates/target "),
        (lambda d: steps(d, "native-conformance").remove(pruning(d, "crates/target-ft")), "our own crates are not removed from crates/target-ft "),
        (lambda d: steps(d, "gui-unit").append(dict(using(d, "native-conformance", SAVE))), "one writer per kind"),
        (lambda d: d["wheel-build.yml"]["jobs"].update(x={"steps": [{"uses": RESTORE}]}), "only gate.yml has a build cache"),
        (lambda d: d["wheel-release.yml"]["jobs"].update(x={"steps": [{"uses": "Swatinem/rust-cache@v2"}]}), "only gate.yml has a build cache"),
        (lambda d: d["release-desktop.yml"]["jobs"].update(x={"steps": [{"uses": SAVE}]}), "only gate.yml has a build cache"),
    ],
)
def test_a_broken_cache_rule_is_reported(mutate: Callable[[dict], None], fragment: str):
    documents = workflows()
    mutate(documents)
    assert any(fragment in item for item in offenders(documents)), offenders(documents)


def workspace(tmp_path: Path, members: dict[str, str]) -> Path:
    crates = tmp_path / "crates"
    crates.mkdir(parents=True)
    (crates / "Cargo.toml").write_text(f"[workspace]\nmembers = {list(members)}\n", encoding="utf-8")
    for member, manifest in members.items():
        (crates / member).mkdir()
        (crates / member / "Cargo.toml").write_text(manifest, encoding="utf-8")
    return crates


HASH = "0123456789abcdef"
OWN = (
    f".fingerprint/own-pkg-{HASH}/lib",
    f"build/own-pkg-{HASH}/build-script-build",
    f"deps/own_pkg-{HASH}.d",
    f"deps/libown_pkg-{HASH}.rlib",
    f"deps/libcompiled-{HASH}.rmeta",
    "deps/libcompiled.so",
    "deps/compiled.d",
    f"deps/own_tool-{HASH}",
)
THIRD_PARTY = (
    f".fingerprint/serde-{HASH}/lib",
    f"build/ring-{HASH}/out/libring.a",
    f"deps/libserde-{HASH}.rlib",
    f"deps/libown_pkg_extra-{HASH}.rlib",
    f"deps/liblibc-{HASH}.rmeta",
)
MANIFEST = '[package]\nname = "own-pkg"\n[lib]\nname = "compiled"\n[[bin]]\nname = "own-tool"\n'


def tree(tmp_path: Path, files: tuple[str, ...]) -> Path:
    target = tmp_path / "target"
    for folder in CACHE.CACHED:
        (target / "release" / folder).mkdir(parents=True)
    for name in files:
        path = target / "release" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    return target


def left(target: Path) -> set[str]:
    return {path.relative_to(target / "release").as_posix() for path in (target / "release").rglob("*") if path.is_file()}


def test_prune_removes_every_own_output_and_nothing_else(tmp_path):
    crates = workspace(tmp_path, {"own-pkg": MANIFEST})
    target = tree(tmp_path, OWN + THIRD_PARTY)
    assert CACHE.main(["prune", str(target), "--workspace", str(crates)]) == 0
    assert left(target) == set(THIRD_PARTY)


def test_a_new_workspace_crate_is_removed_without_editing_a_list(tmp_path):
    crates = workspace(tmp_path, {"own-pkg": MANIFEST, "later": '[package]\nname = "added-later"\n'})
    (crates / "later/src/bin").mkdir(parents=True)
    (crates / "later/src/bin/auto_tool.rs").write_text("fn main() {}", encoding="utf-8")
    target = tree(tmp_path, OWN + (f"deps/libadded_later-{HASH}.rlib", f"deps/auto_tool-{HASH}") + THIRD_PARTY)
    CACHE.main(["prune", str(target), "--workspace", str(crates)])
    assert left(target) == set(THIRD_PARTY)


def test_the_conformance_build_shares_its_third_party_crates_with_the_ordinary_one():
    manifest = CACHE.tomllib.loads((ROOT / "crates/mobe-py/Cargo.toml").read_text(encoding="utf-8"))
    assert manifest["features"]["conformance-handlers"] == []


def test_the_real_workspace_names_every_member_and_the_engine_library():
    names = CACHE.own_names(ROOT / "crates")
    members = {path.parent.name.replace("-", "_") for path in (ROOT / "crates").glob("*/Cargo.toml")}
    assert members | {"actors"} <= names


def test_prune_refuses_a_layout_with_no_own_output(tmp_path):
    crates = workspace(tmp_path, {"own-pkg": MANIFEST})
    target = tree(tmp_path, THIRD_PARTY)
    with pytest.raises(SystemExit, match="unknown layout"):
        CACHE.main(["prune", str(target), "--workspace", str(crates)])


@pytest.mark.parametrize("hit, kept", [("true", True), ("false", False), ("", False)])
def test_only_an_exact_hit_keeps_the_restored_directories(tmp_path, hit, kept):
    target = tree(tmp_path, THIRD_PARTY)
    assert CACHE.main(["discard", str(target), "--hit", hit]) == 0
    assert (left(target) == set(THIRD_PARTY)) is kept
    assert (target / "release/deps").exists() is kept


def test_discarding_a_missing_target_is_not_an_error(tmp_path):
    assert CACHE.main(["discard", str(tmp_path / "absent"), "--hit", ""]) == 0
