#!/usr/bin/env python3
"""Networked collectors for the third-party notice generator.

The collectors run on a development machine only; of this module, CI runs just
the sidecar module listing (``list_go_modules``), which compiles nothing.  Each
collector returns component dicts with ``_texts`` (destination-relative path ->
bytes) so ``third_party_notices.build_trees`` stays tool-free.

Pinned tools (see packaging/legal/README.md):
- cargo-about 0.9.3, ``--format json``: per-crate license texts and the crate's
  own manifest path, which is also where upstream NOTICE files live.
- go-licenses v2.0.1: ``report`` names each package's license, ``save`` copies
  the license documents, ``go list -deps`` decides which modules a build links.
- license-checker 25.0.1 (npx): production-only npm packages and their license
  files.

The sidecar is listed once per published target, plus the darwin builds with
cgo that developers make, each under an explicit GOOS, GOARCH and CGO_ENABLED,
so the result is the same on every host.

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
    has_license_text,
    parse_cargo_lock,
    safe_name,
)

CARGO_ABOUT = "cargo-about"
GO_LICENSES = "go-licenses"
LICENSE_CHECKER = "license-checker@25.0.1"
SIDECAR = "sidecar/mobe-tailcat"
SIDECAR_PACKAGE = "./cmd/mobe-tailcat"
PUBLISHED_GO_TARGETS = (
    ("darwin", "arm64", "0"),
    ("darwin", "amd64", "0"),
    ("windows", "amd64", "0"),
    ("linux", "amd64", "0"),
    ("linux", "arm64", "0"),
)
GO_TARGETS = (*PUBLISHED_GO_TARGETS, ("darwin", "arm64", "1"), ("darwin", "amd64", "1"))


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


def go_env(target: tuple[str, str, str]) -> dict[str, str]:
    """The ambient environment with every build selector pinned to ``target``.

    ``GOENV=off`` keeps settings stored by ``go env -w`` out; the rest are Go's
    defaults, which the published builds use.
    """

    goos, goarch, cgo = target
    env = dict(os.environ)
    env.update(
        GOOS=goos, GOARCH=goarch, CGO_ENABLED=cgo, GOFLAGS="-mod=readonly", GOWORK="off",
        GOENV="off", GOEXPERIMENT="", GOAMD64="v1", GOARM64="v8.0",
    )
    return env


def list_go_modules(module_root: Path, target: tuple[str, str, str]) -> dict[str, dict]:
    """Modules linked into the sidecar built for ``target``, by module path.

    The sidecar's own module is left out.  A module replaced by another version
    of itself is reported at that version, which is what gets compiled.  Any
    other replacement stops here: go-licenses names packages by import path, so
    the replacement's texts could not be matched to it.
    """

    listing = run(
        ["go", "list", "-deps", "-json=ImportPath,Module", SIDECAR_PACKAGE],
        cwd=module_root,
        env=go_env(target),
    ).strip()
    modules: dict[str, dict] = {}
    decoder = json.JSONDecoder()
    offset = 0
    while offset < len(listing):
        package, offset = decoder.raw_decode(listing, offset)
        while offset < len(listing) and listing[offset].isspace():
            offset += 1
        module = package.get("Module")
        if not module or module.get("Main"):
            continue
        replacement = module.get("Replace")
        if replacement:
            if not replacement.get("Version"):
                raise RuntimeError(f"{module['Path']}: replaced by a local path, which has no version")
            if replacement["Path"] != module["Path"]:
                raise RuntimeError(
                    f"{module['Path']}: replaced by {replacement['Path']}; "
                    "a replacement with another module path is not supported"
                )
            module = replacement
        modules[module["Path"]] = module
    return modules


def collect_go(root: Path, work: Path) -> list[dict]:
    """Merge the modules and license texts of every sidecar build.

    go-licenses resolves the standard library by GOROOT path.  When Go itself
    auto-downloaded the toolchain into the module cache, its built-in GOROOT
    no longer matches and every stdlib package with assembly files becomes a
    fatal "does not have module info" error, so the active GOROOT is named
    explicitly, taken from ``go env``.

    mobe's own packages carry no LICENSE of their own (the repository LICENSE
    lives at the repository root and already ships in the wheel), and
    go-licenses aborts on "unknown license" for them, so they are ignored.
    """

    module_root = root / SIDECAR
    goroot = run(["go", "env", "GOROOT"], cwd=module_root, env=go_env(GO_TARGETS[0])).strip()
    module_path = next(
        line.split()[1]
        for line in (module_root / "go.mod").read_text(encoding="utf-8").splitlines()
        if line.startswith("module ")
    )
    merged: dict[tuple[str, str], dict] = {}
    for target in GO_TARGETS:
        label = "/".join(target[:2]) + f" CGO_ENABLED={target[2]}"
        save_dir = work / ("go-licenses-" + "-".join(target))
        modules = list_go_modules(module_root, target)
        env = dict(go_env(target), GOROOT=goroot)
        run(
            [GO_LICENSES, "save", SIDECAR_PACKAGE, "--ignore", module_path, "--save_path", str(save_dir)],
            cwd=module_root,
            env=env,
        )
        report = run(
            [GO_LICENSES, "report", SIDECAR_PACKAGE, "--ignore", module_path], cwd=module_root, env=env
        )
        packages: dict[str, dict[str, str]] = {}
        for row in csv.reader(report.splitlines()):
            if len(row) < 3:
                continue
            owners = [path for path in modules if row[0] == path or row[0].startswith(path + "/")]
            if owners:
                packages.setdefault(max(owners, key=len), {})[row[0]] = row[2]
        for path, module in sorted(modules.items()):
            entry = merged.setdefault(
                (path, module["Version"]), {"licenses": set(), "files": {}, "platforms": set()}
            )
            entry["platforms"].add(target[0])
            files: dict[str, bytes] = {}
            for package, license_name in packages.get(path, {}).items():
                entry["licenses"].add(license_name)
                saved = save_dir / package
                if not saved.is_dir():
                    continue
                for source in sorted(saved.rglob("*")):
                    if source.is_file():
                        relative = source.relative_to(save_dir).as_posix()
                        owner = max((m for m in modules if relative.startswith(m + "/")), key=len, default=path)
                        if owner != path:
                            continue
                        files[f"third-party/go/{safe_name(path)}/{safe_name(relative)}"] = source.read_bytes()
            module_dir = Path(module["Dir"]) if module.get("Dir") else None
            if module_dir and module_dir.is_dir():
                for notice in sorted(module_dir.glob("NOTICE*")):
                    if notice.is_file():
                        files[f"third-party/go/{safe_name(path)}/{notice.name}"] = notice.read_bytes()
            if not has_license_text(list(files)):
                raise RuntimeError(f"{path}: go-licenses saved no license documents for {label}")
            if not all(name.strip() for name in packages.get(path, {}).values()) or not packages.get(path):
                raise RuntimeError(f"{path}: go-licenses named no license for {label}")
            for destination, data in files.items():
                if entry["files"].setdefault(destination, data) != data:
                    raise RuntimeError(f"{path}: {destination} differs between targets")
    return [
        {
            "ecosystem": "go",
            "name": path,
            "version": version,
            "license": " OR ".join(sorted(entry["licenses"])),
            "notice": _notice_value(entry["files"]),
            "artifacts": default_artifacts("go", GO_SUM),
            "files": sorted(entry["files"]),
            "source_lock": GO_SUM,
            "_texts": entry["files"],
            "_platforms": sorted(entry["platforms"]),
        }
        for (path, version), entry in sorted(merged.items())
    ]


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
