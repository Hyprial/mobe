#!/usr/bin/env python3
"""Networked collectors for the third-party notice generator.

Run on a development machine only; CI never executes this module.  Each
collector returns component dicts with ``_texts`` (destination-relative path ->
bytes) so ``third_party_notices.build_trees`` stays tool-free.

Pinned tools (see packaging/legal/README.md):
- cargo-about 0.9.3, ``--format json``: per-crate license texts and the crate's
  own manifest path, which is also where upstream NOTICE files live.
- go-licenses v2.0.1: ``report`` names each package's license, ``save`` copies
  the license documents, ``go list -m`` maps packages back to locked modules.
- license-checker 25.0.1 (npx): production-only npm packages and their license
  files.

Nothing here edits the dependency tree: cargo-about runs with ``--locked`` and
the Go/npm commands only read.  Over-inclusion is deliberate -- cargo-about and
the lockfiles cover the whole dependency graph, including dev and target-
specific crates, which is a superset of what links into a shipped binary.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import subprocess
import tomllib

from third_party_notices import (
    CARGO_LOCKS,
    GO_SUM,
    NPM_LOCK,
    default_artifacts,
    parse_cargo_lock,
    safe_name,
)

CARGO_ABOUT = "cargo-about"
GO_LICENSES = "go-licenses"
LICENSE_CHECKER = "license-checker@25.0.1"
SIDECAR = "sidecar/mobe-tailcat"


def _fetch(url: str) -> bytes:
    """Download one reviewed upstream license text (development machine only)."""

    from urllib.request import Request, urlopen

    request = Request(url, headers={"User-Agent": "mobe-notice-generator/1"})
    with urlopen(request, timeout=60) as response:
        return response.read()


def run(arguments: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        arguments, cwd=cwd, capture_output=True, text=True, check=False, env=env
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"{' '.join(arguments)} failed in {cwd}: {completed.stderr[-2000:]}"
        )
    return completed.stdout


def collect_cargo(root: Path, about_config: Path) -> list[dict]:
    """Collect registry crates only.

    cargo-about also reports workspace members; those are mobe itself (their
    manifests live inside this repository) and the root LICENSE already ships,
    so any crate whose manifest path is under the repository root is skipped.
    """

    components = []
    missing: list[str] = []
    for lock in CARGO_LOCKS:
        workspace = root / Path(lock).parent
        output = run(
            [
                CARGO_ABOUT,
                "about",
                "generate",
                "--format",
                "json",
                "--locked",
                "--config",
                str(about_config),
                "--manifest-path",
                str(workspace / "Cargo.toml"),
            ],
            cwd=workspace,
        )
        data = json.loads(output)
        texts: dict[tuple[str, str], dict[str, bytes]] = {}
        expressions: dict[tuple[str, str], str] = {}
        crate_roots: dict[tuple[str, str], Path] = {}
        for entry in data["licenses"]:
            filename = (
                Path(entry["source_path"]).name
                if entry.get("source_path")
                else f"LICENSE-{entry['id']}"
            )
            for used in entry["used_by"]:
                package = used["crate"]
                if Path(package["manifest_path"]).resolve().is_relative_to(root.resolve()):
                    continue
                key = (package["name"], package["version"])
                expressions[key] = package.get("license") or entry["id"]
                crate_roots[key] = Path(package["manifest_path"]).parent
                destination = f"third-party/cargo/{safe_name(package['name'])}/{filename}"
                texts.setdefault(key, {})[destination] = entry["text"].encode()
        for key, crate_root in crate_roots.items():
            for notice in sorted(crate_root.glob("NOTICE*")):
                if notice.is_file():
                    texts[key][f"third-party/cargo/{safe_name(key[0])}/{notice.name}"] = notice.read_bytes()
        for (name, version), files in texts.items():
            components.append({
                "ecosystem": "cargo",
                "name": name,
                "version": version,
                "license": expressions[(name, version)],
                "notice": _notice_value(files),
                "artifacts": default_artifacts("cargo", lock),
                "files": sorted(files),
                "source_lock": lock,
                "_texts": files,
            })
        covered = {(c["name"], c["version"]) for c in components if c["source_lock"] == lock}
        for stub in parse_cargo_lock(root / lock, lock):
            key = (stub["name"], stub["version"])
            if key in covered:
                continue
            try:
                components.append(registry_fallback(root, key, lock))
            except RuntimeError as error:
                missing.append(str(error))
    if missing:
        raise RuntimeError("uncovered crates:\n" + "\n".join(missing))
    return components


def registry_fallback(root: Path, key: tuple[str, str], lock: str) -> dict:
    """Cover crates cargo-about skips (for example target-specific ones).

    Only upstream's own files are copied, from the registry copy cargo itself
    downloaded; nothing is synthesized.  A crate with no license text anywhere
    is still a hard error that needs a human review.
    """

    name, version = key
    overrides = root / "packaging/legal/overrides.json"
    if overrides.is_file():
        data = json.loads(overrides.read_text(encoding="utf-8"))
        entry = data.get("crates", {}).get(f"{name}@{version}")
        if entry is not None:
            files = {
                text["path"]: _fetch(text["url"]) for text in entry["texts"]
            }
            return {
                "ecosystem": "cargo",
                "name": name,
                "version": version,
                "license": entry["license"],
                "notice": _notice_value(files),
                "artifacts": default_artifacts("cargo", lock),
                "files": sorted(files),
                "source_lock": lock,
                "_texts": files,
            }
    candidates = sorted(Path.home().glob(f".cargo/registry/src/*/{name}-{version}"))
    if not candidates:
        raise RuntimeError(
            f"{lock}: {name} {version} is not covered by cargo-about and has no local registry copy"
        )
    crate = candidates[0]
    package = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8")).get("package", {})
    files: dict[str, bytes] = {}
    for pattern in ("LICENSE*", "LICENCE*", "COPYING*", "NOTICE*"):
        for source in sorted(crate.glob(pattern)):
            if source.is_file():
                files[f"third-party/cargo/{safe_name(name)}/{source.name}"] = source.read_bytes()
    if not files:
        raise RuntimeError(f"{lock}: {name} {version} has no license text in its registry copy")
    return {
        "ecosystem": "cargo",
        "name": name,
        "version": version,
        "license": package.get("license") or "unknown",
        "notice": _notice_value(files),
        "artifacts": default_artifacts("cargo", lock),
        "files": sorted(files),
        "source_lock": lock,
        "_texts": files,
    }


def _notice_value(files: dict[str, bytes]) -> str:
    return "present" if any(Path(f).name.upper().startswith("NOTICE") for f in files) else "absent-upstream"


def collect_go(root: Path, work: Path) -> list[dict]:
    module_root = root / SIDECAR
    save_dir = work / "go-licenses"
    # go-licenses resolves the standard library by GOROOT path.  When Go itself
    # auto-downloaded the toolchain into the module cache, its built-in GOROOT
    # no longer matches and every stdlib package with assembly files becomes a
    # fatal "does not have module info" error.  Naming the active GOROOT
    # explicitly avoids that; the value comes from `go env`, never hardcoded.
    goroot = run(["go", "env", "GOROOT"], cwd=module_root).strip()
    env = dict(os.environ, GOROOT=goroot)
    binary = "./cmd/mobe-tailcat"
    # mobe's own packages carry no LICENSE of their own (the repository LICENSE
    # lives at the repository root and already ships in the wheel), and
    # go-licenses aborts on "unknown license" for them.  They are the main
    # module, excluded below anyway, so ignore them explicitly.
    module_path = next(
        line.split()[1]
        for line in (module_root / "go.mod").read_text(encoding="utf-8").splitlines()
        if line.startswith("module ")
    )
    run(
        [GO_LICENSES, "save", binary, "--ignore", module_path, "--save_path", str(save_dir)],
        cwd=module_root,
        env=env,
    )
    report = run([GO_LICENSES, "report", binary, "--ignore", module_path], cwd=module_root, env=env)
    licenses_by_package = {}
    for row in csv.reader(report.splitlines()):
        if len(row) >= 3:
            licenses_by_package[row[0]] = row[2]
    modules = []
    decoder = json.JSONDecoder()
    listing = run(["go", "list", "-m", "-json", "all"], cwd=module_root)
    offset = 0
    while offset < len(listing.strip()):
        module, end = decoder.raw_decode(listing, offset)
        modules.append(module)
        offset = end
        while offset < len(listing) and listing[offset].isspace():
            offset += 1
    components = []
    for module in modules:
        if module.get("Main") or not module.get("Version"):
            continue
        path = module["Path"]
        packages = [
            package
            for package in licenses_by_package
            if package == path or package.startswith(path + "/")
        ]
        if not packages:
            continue
        files: dict[str, bytes] = {}
        for package in packages:
            saved = save_dir / package
            if not saved.is_dir():
                continue
            for source in sorted(saved.rglob("*")):
                if source.is_file():
                    relative = source.relative_to(save_dir).as_posix()
                    files[f"third-party/go/{safe_name(path)}/{safe_name(relative)}"] = source.read_bytes()
        module_dir = Path(module["Dir"]) if module.get("Dir") else None
        if module_dir and module_dir.is_dir():
            for notice in sorted(module_dir.glob("NOTICE*")):
                if notice.is_file():
                    files[f"third-party/go/{safe_name(path)}/{notice.name}"] = notice.read_bytes()
        if not files:
            raise RuntimeError(f"{path}: go-licenses saved no license documents")
        licenses = sorted({licenses_by_package[p] for p in packages})
        components.append({
            "ecosystem": "go",
            "name": path,
            "version": module["Version"],
            "license": " OR ".join(licenses),
            "notice": _notice_value(files),
            "artifacts": default_artifacts("go", GO_SUM),
            "files": sorted(files),
            "source_lock": GO_SUM,
            "_texts": files,
        })
    return components


def collect_npm(root: Path) -> list[dict]:
    """Collect production dependencies; the gui root package is mobe itself."""

    gui = root / "gui"
    output = run(
        ["npx", "--yes", LICENSE_CHECKER, "--production", "--json"], cwd=gui
    )
    data = json.loads(output)
    components = []
    for key, entry in sorted(data.items()):
        if Path(entry.get("path", "")).resolve() == gui.resolve():
            continue
        name, _, version = key.rpartition("@")
        package_dir = Path(entry.get("path", ""))
        files: dict[str, bytes] = {}
        candidates = []
        if entry.get("licenseFile"):
            candidates.append(Path(entry["licenseFile"]))
        if package_dir.is_dir():
            for pattern in ("LICENSE*", "LICENCE*", "COPYING*", "NOTICE*"):
                candidates.extend(sorted(package_dir.glob(pattern)))
        for source in candidates:
            if source.is_file():
                files[f"third-party/npm/{safe_name(name)}/{source.name}"] = source.read_bytes()
        if not files:
            raise RuntimeError(f"{key}: no license file found; review it upstream")
        licenses = entry.get("licenses")
        components.append({
            "ecosystem": "npm",
            "name": name,
            "version": version,
            "license": " OR ".join(licenses) if isinstance(licenses, list) else str(licenses),
            "notice": _notice_value(files),
            "artifacts": default_artifacts("npm", NPM_LOCK),
            "files": sorted(files),
            "source_lock": NPM_LOCK,
            "_texts": files,
        })
    return components
