#!/usr/bin/env python3
"""Reproducible third-party license and NOTICE bundle for the shipped artifacts.

Owner ruling 2026-12-11 (t1rd, Gap 5): cover what the artifacts actually ship
-- the Go sidecar, the Rust native engine, the GUI build output and fonts for
the wheel, and the thin desktop shell's Rust crates and static pages for the
DMG.  Python dependencies are deliberately out of scope: they are not inside
the wheel (uv installs them from PyPI) and the thin DMG shell no longer
carries a Python runtime.

Generation needs a networked development machine; verification is offline.
``manifest.json`` records the SHA-256 of every lockfile input, so a lock change
without regeneration is red in CI, and CI never downloads upstream content.
Each component carries an ``artifacts`` tag and ``build_trees`` writes one
self-contained tree per artifact, so packaging never filters at build time:
``packaging/legal/wheel`` lands in the wheel's ``dist-info/licenses`` (PEP 639
``license-files``) and ``packaging/legal/dmg`` is copied by the desktop stage
(t2bd interface, 2026-12-11) to ``Contents/Resources/licenses``.

The Go sidecar links different modules on each platform, so ``go-platforms.json``
records which locked module belongs to darwin, linux and windows.  It sits next
to ``manifest.json`` rather than inside it because the architecture review's
structured manifest reader admits no further keys there.

Collectors normalize every upstream text into ``_texts`` (destination-relative
path -> bytes), so this module never shells out and the offline checker can
run under any Python 3.12+ with no project environment.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tomllib

SCHEMA = "mobe.third-party-notices/v1"
VENDORED_SCHEMA = "mobe.vendored-notices/v1"
LEGAL = "packaging/legal"
ARTIFACTS = ("wheel", "dmg")
CARGO_LOCKS = (
    "crates/Cargo.lock",
    "clients/native/Cargo.lock",
    "clients/native/src-tauri/Cargo.lock",
)
NPM_LOCK = "gui/package-lock.json"
GO_SUM = "sidecar/mobe-tailcat/go.sum"
GO_MOD = "sidecar/mobe-tailcat/go.mod"
VENDORED = "packaging/legal/vendored.json"
GO_RECORD = "packaging/legal/go-platforms.json"
GO_RECORD_SCHEMA = "mobe.go-platforms/v1"
GO_PLATFORMS = ("darwin", "linux", "windows")
REQUIRED_INPUTS = (*CARGO_LOCKS, NPM_LOCK, GO_SUM, VENDORED, GO_RECORD)
NOTICE_VALUES = ("present", "absent-upstream")


def safe_name(value: str) -> str:
    """One path segment per component, so every text sits at a fixed depth.

    Hatchling's ``license-files`` glob does not recurse with ``**`` (verified
    against hatchling itself), so the trees keep exactly
    ``third-party/<ecosystem>/<component>/<file>`` and pyproject can name that
    depth explicitly.  The checker rejects anything deeper instead of letting
    a file silently miss the wheel.
    """

    return value.replace("/", "__")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def input_hashes(root: Path) -> dict[str, str]:
    hashes = {relative: sha256(root / relative) for relative in REQUIRED_INPUTS}
    for optional in (GO_MOD, "packaging/legal/overrides.json", "packaging/legal/about.toml"):
        if (root / optional).is_file():
            hashes[optional] = sha256(root / optional)
    return dict(sorted(hashes.items()))


def go_inputs(root: Path) -> dict[str, str]:
    """Hashes of the module files a platform record is made from."""

    return {relative: sha256(root / relative) for relative in (GO_MOD, GO_SUM) if (root / relative).is_file()}


def parse_cargo_lock(path: Path, lock: str) -> list[dict]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    stubs = []
    for package in data.get("package", []):
        if not str(package.get("source", "")).startswith("registry+"):
            continue
        stubs.append({
            "ecosystem": "cargo",
            "name": package["name"],
            "version": package["version"],
            "source_lock": lock,
        })
    return stubs


def parse_npm_lock(path: Path, lock: str) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    stubs = []
    for key, entry in data.get("packages", {}).items():
        if not key or "node_modules/" not in key:
            continue
        if entry.get("dev") or entry.get("link") or not entry.get("version"):
            continue
        stubs.append({
            "ecosystem": "npm",
            "name": key.rsplit("node_modules/", 1)[1],
            "version": entry["version"],
            "source_lock": lock,
        })
    return stubs


def parse_go_sum(path: Path) -> set[tuple[str, str]]:
    modules = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) >= 2 and not fields[1].endswith("/go.mod"):
            modules.add((fields[0], fields[1]))
    return modules


def vendored_entries(root: Path) -> list[dict]:
    data = json.loads((root / VENDORED).read_text(encoding="utf-8"))
    if data.get("schema") != VENDORED_SCHEMA:
        raise ValueError(f"{VENDORED}: expected schema {VENDORED_SCHEMA}")
    return data["components"]


def vendored_components(root: Path) -> list[dict]:
    components = []
    for entry in vendored_entries(root):
        texts = {
            text["path"]: (root / text["source"]).read_bytes() for text in entry["texts"]
        }
        components.append({
            "ecosystem": "vendored",
            "name": entry["name"],
            "version": entry["version"],
            "license": entry["license"],
            "notice": entry.get("notice", "absent-upstream"),
            "artifacts": sorted(entry["artifacts"]),
            "files": sorted(texts),
            "source_lock": VENDORED,
            "_texts": texts,
        })
    return components


def default_artifacts(ecosystem: str, lock: str) -> list[str]:
    """Which artifact ships the component.  The desktop shell's static page

    (``clients/native/src-tauri/ui/index.html``) uses ``system-ui`` and no
    bundled assets, so only the shell's own crates are tagged ``dmg``; fonts
    and GUI packages stay with the wheel unless ``vendored.json`` says
    otherwise.  If the shell ever bundles GUI assets, tag them here too.
    """

    if ecosystem == "cargo" and lock.startswith("clients/"):
        return ["dmg"]
    return ["wheel"]


def has_license_text(files: list[str]) -> bool:
    """A file that is not a NOTICE; a NOTICE alone grants nothing."""

    return any(not Path(name).name.rsplit("__", 1)[-1].upper().startswith("NOTICE") for name in files)


def license_problems(component: dict) -> list[str]:
    label = f"{component['name']} {component['version']}"
    problems = []
    if not str(component.get("license", "")).strip():
        problems.append(f"{label}: no license name recorded")
    if not has_license_text(component["files"]):
        problems.append(f"{label}: no upstream license text recorded")
    return problems


def index_text(artifact: str, components: list[dict]) -> str:
    lines = [
        f"# Third-party notices ({artifact})",
        "",
        "Generated by `scripts/ci/third_party_notices.py`; do not edit by hand.",
        "Each section names the locked component, its license and the upstream",
        "license/NOTICE texts reproduced under `third-party/`.",
        "",
    ]
    for component in components:
        lines.append(f"### {component['name']} {component['version']} ({component['ecosystem']})")
        lines.append("")
        lines.append(f"- License: {component['license']}")
        lines.append(f"- NOTICE: {component['notice']}")
        for relative in component["files"]:
            lines.append(f"- `{relative}`")
        lines.append("")
    return "\n".join(lines)


def build_trees(root: Path, components: list[dict]) -> None:
    """Write ``manifest.json`` plus one self-contained tree per artifact."""

    legal = root / LEGAL
    legal.mkdir(parents=True, exist_ok=True)
    components = list(components) + vendored_components(root)
    recorded = []
    for component in components:
        texts = component.pop("_texts")
        for relative, data in texts.items():
            component.setdefault("_pending", {})[relative] = data
        recorded.append(component)
    recorded.sort(key=lambda item: (item["ecosystem"], item["name"], item["version"]))
    problems = [problem for component in recorded for problem in license_problems(component)]
    if problems:
        raise ValueError("; ".join(problems))
    go_texts: dict[str, bytes | str] = {}
    for component in recorded:
        if component["ecosystem"] != "go":
            continue
        for relative, data in component["_pending"].items():
            if go_texts.setdefault(relative, data) != data:
                raise ValueError(
                    f"{component['name']} {component['version']}: {relative} has other bytes "
                    "in another version of the module"
                )
    platforms = {
        platform: [
            f"{component['name']}@{component['version']}"
            for component in recorded
            if platform in component.get("_platforms", ())
        ]
        for platform in GO_PLATFORMS
    }
    record = {"schema": GO_RECORD_SCHEMA, "inputs": go_inputs(root), "platforms": platforms}
    (root / GO_RECORD).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for artifact in ARTIFACTS:
        tree = legal / artifact
        if tree.exists():
            shutil.rmtree(tree)
        tree.mkdir(parents=True)
        selected = [c for c in recorded if artifact in c["artifacts"]]
        for component in selected:
            for relative, data in component["_pending"].items():
                destination = tree / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data.encode() if isinstance(data, str) else data)
        (tree / "third-party-notices.md").write_text(
            index_text(artifact, selected), encoding="utf-8"
        )
    manifest = {
        "schema": SCHEMA,
        "inputs": input_hashes(root),
        "components": [
            {key: value for key, value in component.items() if not key.startswith("_")}
            for component in recorded
        ],
    }
    (legal / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def go_platform_record(root: Path) -> dict:
    """The committed platform record; ``platforms`` maps to ``path@version`` lists."""

    data = json.loads((root / GO_RECORD).read_text(encoding="utf-8"))
    if data.get("schema") != GO_RECORD_SCHEMA:
        raise ValueError(f"{GO_RECORD}: expected schema {GO_RECORD_SCHEMA}")
    return data


def check_go_platforms(root: Path, components: list[dict]) -> list[str]:
    """The record is current and complete, and it and the components cover each other."""

    try:
        data = go_platform_record(root)
        record = data["platforms"]
        made_from = data["inputs"]
    except (OSError, ValueError, KeyError) as error:
        return [f"{GO_RECORD}: unreadable platform record: {error}"]
    listed = {f"{c['name']}@{c['version']}" for c in components if c["ecosystem"] == "go"}
    errors = []
    if made_from != go_inputs(root):
        errors.append(
            f"{GO_RECORD}: made from another go.mod or go.sum; rerun scripts/ci/third_party_notices.py"
        )
    for platform in GO_PLATFORMS:
        if not record.get(platform):
            errors.append(f"{GO_RECORD}: {platform} has no recorded Go modules")
    for platform, modules in sorted(record.items()):
        if platform not in GO_PLATFORMS:
            errors.append(f"{GO_RECORD}: unknown platform {platform}")
        for module in modules:
            if module not in listed:
                name, _, version = module.rpartition("@")
                errors.append(f"{platform}: Go module {name} {version} has no notice entry")
    recorded = {module for modules in record.values() for module in modules}
    for module in sorted(listed - recorded):
        name, _, version = module.rpartition("@")
        errors.append(f"{GO_RECORD}: {name} {version} has a notice entry but no platform")
    return errors


def check_repo(root: Path) -> list[str]:
    """Offline verification; every returned string is one named failure."""

    errors: list[str] = []
    legal = root / LEGAL
    try:
        manifest = json.loads((legal / "manifest.json").read_text(encoding="utf-8"))
        entries = vendored_entries(root)
    except (OSError, ValueError) as error:
        return [f"notices: unreadable manifest or vendored inventory: {error}"]
    if manifest.get("schema") != SCHEMA:
        errors.append(f"manifest.json: expected schema {SCHEMA}")
    inputs = manifest.get("inputs", {})
    for relative in REQUIRED_INPUTS:
        if relative not in inputs:
            errors.append(f"{relative}: not recorded in manifest inputs")
    for relative, digest in sorted(inputs.items()):
        path = root / relative
        if not path.is_file():
            errors.append(f"{relative}: recorded input is missing")
        elif sha256(path) != digest:
            errors.append(
                f"{relative}: changed without regeneration; rerun scripts/ci/third_party_notices.py"
            )
    components = manifest.get("components", [])
    expected: dict[str, set[tuple[str, str]]] = {}
    for lock in CARGO_LOCKS:
        if (root / lock).is_file():
            expected[lock] = {(c["name"], c["version"]) for c in parse_cargo_lock(root / lock, lock)}
    if (root / NPM_LOCK).is_file():
        expected[NPM_LOCK] = {(c["name"], c["version"]) for c in parse_npm_lock(root / NPM_LOCK, NPM_LOCK)}
    expected[VENDORED] = {(entry["name"], entry["version"]) for entry in entries}
    actual: dict[str, set[tuple[str, str]]] = {}
    for component in components:
        actual.setdefault(component["source_lock"], set()).add(
            (component["name"], component["version"])
        )
    for lock, wanted in sorted(expected.items()):
        present = actual.get(lock, set())
        for name, version in sorted(wanted - present):
            errors.append(f"{lock}: {name} {version} has no notice entry")
        for name, version in sorted(present - wanted):
            errors.append(f"{lock}: {name} {version} is not in this lockfile")
    errors.extend(check_go_platforms(root, components))
    go_modules = parse_go_sum(root / GO_SUM) if (root / GO_SUM).is_file() else set()
    indexes = {}
    for artifact in ARTIFACTS:
        path = legal / artifact / "third-party-notices.md"
        indexes[artifact] = path.read_text(encoding="utf-8") if path.is_file() else ""
    for component in components:
        label = f"{component['name']} {component['version']}"
        if component["ecosystem"] == "go" and (component["name"], component["version"]) not in go_modules:
            errors.append(f"{GO_SUM}: {label} is not in this lockfile")
        if component.get("notice") not in NOTICE_VALUES:
            errors.append(f"{label}: notice must be one of {NOTICE_VALUES}")
        if "Apache-2.0" in component.get("license", "") and component.get("notice") == "present":
            if not any(Path(f).name.upper().startswith("NOTICE") for f in component["files"]):
                errors.append(f"{label}: Apache-2.0 NOTICE declared present but no NOTICE file")
        errors.extend(license_problems(component))
        for artifact in component["artifacts"]:
            if artifact not in ARTIFACTS:
                errors.append(f"{label}: unknown artifact {artifact}")
                continue
            for relative in component["files"]:
                path = legal / artifact / relative
                if not path.is_file() or path.stat().st_size == 0:
                    errors.append(f"{label}: {artifact}/{relative} is missing or empty")
    for artifact in ARTIFACTS:
        selected = [c for c in components if artifact in c["artifacts"]]
        if indexes[artifact] != index_text(artifact, selected):
            errors.append(
                f"{LEGAL}/{artifact}/third-party-notices.md: does not match the manifest's components; "
                "rerun scripts/ci/third_party_notices.py"
            )
    for artifact in ARTIFACTS:
        tree = legal / artifact / "third-party"
        for path in sorted(tree.rglob("*")) if tree.is_dir() else []:
            if path.is_file() and len(path.relative_to(tree).parts) != 3:
                errors.append(f"{path}: notices must sit at third-party/<ecosystem>/<component>/<file>")
    for entry in entries:
        for text in entry["texts"]:
            source = root / text["source"]
            if not source.is_file():
                errors.append(f"{entry['name']}: vendored source {text['source']} is missing")
                continue
            for artifact in entry["artifacts"]:
                destination = legal / artifact / text["path"]
                if destination.is_file() and destination.read_bytes() != source.read_bytes():
                    errors.append(f"{entry['name']}: {artifact}/{text['path']} drifted from {text['source']}")
    return errors


def main(argv: list[str] | None = None) -> int:
    """Generate on a networked machine, or re-run the offline check."""

    import argparse
    import tempfile

    root_default = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=root_default)
    parser.add_argument("--check", action="store_true", help="offline verification only")
    arguments = parser.parse_args(argv)
    root = arguments.root
    if not arguments.check:
        from third_party_collectors import collect_cargo, collect_go, collect_npm

        with tempfile.TemporaryDirectory(prefix="mobe-notices-") as work:
            components = collect_cargo(root, root / LEGAL / "about.toml")
            components += collect_go(root, Path(work))
            components += collect_npm(root)
        build_trees(root, components)
        print(f"third-party-notices: wrote {len(components)} locked components plus vendored assets")
    errors = check_repo(root)
    for error in errors:
        print(f"NOTICES {error}")
    print(f"third-party-notices: {'FAIL' if errors else 'PASS'} ({len(errors)} problems)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
