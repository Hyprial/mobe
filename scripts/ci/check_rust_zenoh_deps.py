#!/usr/bin/env python3
"""Guard the sole Rust Zenoh crate and its public/source boundaries.

Cargo metadata is attempted with ``--locked --offline`` and then with
``--no-deps`` for a resolution-light path. If Cargo cannot run offline, workspace
and package ``Cargo.toml`` files are read directly with ``tomllib``, following
path dependencies inside the workspace, which Cargo also makes members. Only direct
workspace-package dependencies are judged: every ``zenoh*`` dependency must
belong to ``mobe-transport`` and require exactly ``=1.9.0``.

The source scan ignores comments and string literals. It rejects ``zenoh::``
in public item signatures while allowing private fields and implementations to
own native types; a public field ends at its comma, and the fields of a tuple
struct count by their own visibility; restricted visibility (``pub(crate)``, ``pub(super)``,
``pub(in …)``) is not public API and is skipped. The unstable listener/event APIs and event accessors are
accepted only below ``src/diagnostics/``. An absent transport crate skips the
source rules but does not excuse Zenoh dependencies in other workspace crates.
"""

from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
ZENOH_VERSION = "=1.9.0"
UNSAFE_LISTENERS = ("transport_events_listener", "link_events_listener")
EVENT_TYPES = ("TransportEvent", "LinkEvent")
EVENT_ACCESSORS = re.compile(r"\.\s*(?:transport|link|src|dst|whatami)\s*\(\s*\)")
PUB_ITEM = re.compile(r"\bpub\b")
RESTRICTED = re.compile(r"\s*\(\s*(?:(?:crate|self|super)\s*\)|in\b)")
NAMED_FIELD = re.compile(r"\s*(?:r#)?\w+\s*:(?!:)")
ITEM = re.compile(r"\s*(?:async|auto|const|enum|extern|fn|macro|mod|static|struct|trait|type|union|unsafe|use)\b")
STRUCT_NAME = re.compile(r"\s*struct\s+\w+\s*")
SECTIONS = ("dependencies", "dev-dependencies", "build-dependencies")


def _manifest(root: Path) -> Path:
    workspace = root / "crates/Cargo.toml"
    return workspace if workspace.is_file() else root / "Cargo.toml"


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _dependency(name: str, value, workspace: dict) -> dict:
    details = value if isinstance(value, dict) else {"version": value}
    if details.get("workspace") is True:
        inherited = workspace.get(name)
        inherited = inherited if isinstance(inherited, dict) else {"version": inherited}
        details = {**inherited, **{key: item for key, item in details.items() if key != "workspace"}}
    return {"name": details.get("package", name), "req": details.get("version")}


def _dependencies(document: dict, workspace: dict) -> list[dict]:
    return [_dependency(name, value, workspace) for name, value in _declared(document)]


def _declared(document: dict) -> list[tuple]:
    tables = [document, *document.get("target", {}).values()]
    return [row for table in tables for section in SECTIONS for row in table.get(section, {}).items()]


def _path_dependencies(manifest: Path, root_manifest: Path, workspace: dict) -> list[Path]:
    found = []
    for name, value in _declared(_toml(manifest)):
        base = manifest.parent
        if isinstance(value, dict) and value.get("workspace") is True:
            value, base = workspace.get(name), root_manifest.parent
        if isinstance(value, dict) and "path" in value:
            found.append((base / value["path"] / "Cargo.toml").resolve())
    return found


def _package(manifest: Path, workspace: dict) -> dict:
    document = _toml(manifest)
    name = document.get("package", {}).get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"package name is missing in {manifest}")
    return {
        "name": name,
        "manifest_path": str(manifest.resolve()),
        "dependencies": _dependencies(document, workspace),
    }


def manifest_inventory(root: Path) -> list[dict]:
    manifest = _manifest(root)
    document = _toml(manifest)
    workspace = document.get("workspace", {}).get("dependencies", {})
    members = []
    if "workspace" in document:
        excluded = {
            str((manifest.parent / value).resolve())
            for value in document["workspace"].get("exclude", [])
        }
        for member in document["workspace"].get("members", []):
            matches = glob.glob(str(manifest.parent / member))
            for match in matches:
                candidate = Path(match)
                if str(candidate.resolve()) not in excluded and (candidate / "Cargo.toml").is_file():
                    members.append(candidate / "Cargo.toml")
        if "package" in document:
            members.append(manifest)
    else:
        members.append(manifest)
    unique, queue = set(), [path.resolve() for path in members]
    while queue:
        path = queue.pop()
        if path in unique:
            continue
        unique.add(path)
        if "workspace" in document:
            queue += [
                found for found in _path_dependencies(path, manifest, workspace)
                if found.is_file()
                and found.is_relative_to(manifest.parent.resolve())
                and not any(str(parent) in excluded for parent in found.parents)
            ]
    return [_package(path, workspace) for path in sorted(unique, key=str)]


def _metadata_packages(document: dict) -> list[dict]:
    members = set(document.get("workspace_members", []))
    packages = []
    for package in document.get("packages", []):
        if package.get("id") not in members:
            continue
        packages.append({
            "name": package["name"],
            "manifest_path": package["manifest_path"],
            "dependencies": [
                {"name": dependency["name"], "req": dependency.get("req")}
                for dependency in package.get("dependencies", [])
            ],
        })
    return packages


def load_metadata(root: Path, *, runner=subprocess.run) -> list[dict]:
    manifest = _manifest(root)
    for extra in ((), ("--no-deps",)):
        command = [
            "cargo",
            "metadata",
            "--format-version",
            "1",
            "--locked",
            "--offline",
            "--manifest-path",
            str(manifest),
            *extra,
        ]
        try:
            result = runner(command, capture_output=True, text=True, check=False)
        except OSError:
            continue
        if result.returncode == 0:
            return _metadata_packages(json.loads(result.stdout))
    return manifest_inventory(root)


def _blank_rust(text: str) -> str:
    output = list(text)
    index = 0
    length = len(text)

    def blank(start: int, end: int) -> None:
        for position in range(start, end):
            if output[position] != "\n":
                output[position] = " "

    while index < length:
        if text.startswith("//", index):
            end = text.find("\n", index)
            end = length if end < 0 else end
            blank(index, end)
            index = end
            continue
        if text.startswith("/*", index):
            depth, end = 1, index + 2
            while end < length and depth:
                if text.startswith("/*", end):
                    depth, end = depth + 1, end + 2
                elif text.startswith("*/", end):
                    depth, end = depth - 1, end + 2
                else:
                    end += 1
            blank(index, end)
            index = end
            continue
        raw = re.match(r"(?:b)?r(#+)\"", text[index:])
        if raw:
            marker = '"' + raw.group(1)
            end = text.find(marker, index + raw.end())
            end = length if end < 0 else end + len(marker)
            blank(index, end)
            index = end
            continue
        if text[index] == '"':
            end = index + 1
            while end < length:
                if text[end] == "\\":
                    end += 2
                    continue
                if text[end] == '"':
                    end += 1
                    break
                end += 1
            blank(index, min(end, length))
            index = min(end, length)
            continue
        character = re.match(r"'(?:\\.|[^\\'])'", text[index:])
        if character:
            blank(index, index + character.end())
            index += character.end()
            continue
        index += 1
    return "".join(output)


def _matching(text: str, start: int, opening: str, closing: str) -> int:
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return len(text) - 1


def _tuple_body(text: str, start: int) -> int | None:
    """Where the field list of a tuple struct opens; its fields have a visibility of their own."""
    name = STRUCT_NAME.match(text, start)
    if name is None:
        return None
    index = depth = 0
    for index in range(name.end(), len(text)):
        character = text[index]
        if character == "<":
            depth += 1
        elif character == ">" and depth and text[index - 1] != "-":
            depth -= 1
        elif not depth and not character.isspace():
            return index if character == "(" else None
    return None


def _field_end(text: str, start: int) -> int:
    depth = 0
    for index in range(start, len(text)):
        character = text[index]
        if character in "([{<":
            depth += 1
        elif character == ">" and text[index - 1] == "-":
            continue
        elif character in ")]}>":
            if not depth:
                return index
            depth -= 1
        elif character == "," and not depth:
            return index
    return len(text)


def _signature_end(text: str, start: int) -> int:
    round_depth = square_depth = angle_depth = 0
    for index in range(start, len(text)):
        character = text[index]
        if character == "(":
            round_depth += 1
        elif character == ")":
            round_depth -= 1
        elif character == "[":
            square_depth += 1
        elif character == "]":
            square_depth -= 1
        elif character == "<":
            angle_depth += 1
        elif character == ">" and angle_depth:
            angle_depth -= 1
        elif character in ";{}" and not (round_depth or square_depth or angle_depth):
            return index
    return len(text)


def _trait_body_has_zenoh_signature(text: str, opening: int, closing: int) -> bool:
    cursor = opening + 1
    while cursor < closing:
        match = re.search(r"\b(?:fn|type|const)\b", text[cursor:closing])
        if match is None:
            return False
        start = cursor + match.start()
        end = _signature_end(text, start)
        if end > closing:
            return False
        if "zenoh::" in text[start:end]:
            return True
        if text[end] == "{":
            cursor = _matching(text, end, "{", "}") + 1
        else:
            cursor = end + 1
    return False


def _public_signatures(path: str, text: str) -> list[dict]:
    violations = []
    for match in PUB_ITEM.finditer(text):
        start = match.start()
        cursor = match.end()
        if RESTRICTED.match(text, cursor):
            continue
        field = NAMED_FIELD.match(text, cursor) or not ITEM.match(text, cursor)
        end = _field_end(text, cursor) if field else _signature_end(text, cursor)
        header = text[start:end]
        opening = None if field else _tuple_body(text, cursor)
        if opening is not None:
            header = text[start:opening] + text[_matching(text, opening, "(", ")"):end]
        leaked = "zenoh::" in header
        if not field and not leaked and end < len(text) and text[end] == "{":
            close = _matching(text, end, "{", "}")
            if re.search(r"\benum\b", header):
                leaked = "zenoh::" in text[end + 1:close]
            elif re.search(r"\btrait\b", header):
                leaked = _trait_body_has_zenoh_signature(text, end, close)
        if leaked:
            violations.append({
                "kind": "public-zenoh-signature",
                "path": path,
                "line": text.count("\n", 0, start) + 1,
            })
    return violations


def _zenoh_originated_item(text: str, item: str) -> bool:
    qualified = rf"\bzenoh\s*(?:::\s*[A-Za-z_][A-Za-z0-9_]*)*::\s*{item}\b"
    imported = rf"\buse\s+zenoh\s*::[^;]*\b{item}\b"
    return re.search(qualified, text) is not None or re.search(imported, text) is not None


def source_violations(path: str, source: str) -> list[dict]:
    text = _blank_rust(source)
    violations = _public_signatures(path, text)
    parts = Path(path).parts
    diagnostics = len(parts) >= 2 and parts[0] == "src" and parts[1] == "diagnostics"
    if not diagnostics:
        markers = [
            listener
            for listener in UNSAFE_LISTENERS
            if re.search(rf"\.\s*{listener}\s*\(\s*\)", text)
        ]
        markers.extend(item for item in EVENT_TYPES if _zenoh_originated_item(text, item))
        if any(item in markers for item in EVENT_TYPES) and EVENT_ACCESSORS.search(text):
            markers.append("event-accessor")
        if markers:
            violations.append({
                "kind": "unstable-api-outside-diagnostics",
                "path": path,
                "subjects": markers,
            })
    return violations


def check(root: Path, *, loader=load_metadata) -> dict:
    packages = loader(root)
    violations = []
    transport_manifests = []
    for package in packages:
        for dependency in package["dependencies"]:
            if not dependency["name"].startswith("zenoh"):
                continue
            if package["name"] != "mobe-transport":
                violations.append({
                    "kind": "foreign-zenoh-dependency",
                    "package": package["name"],
                    "dependency": dependency["name"],
                })
            if dependency.get("req") != ZENOH_VERSION:
                violations.append({
                    "kind": "zenoh-version",
                    "package": package["name"],
                    "dependency": dependency["name"],
                    "required": ZENOH_VERSION,
                    "actual": dependency.get("req"),
                })
        if package["name"] == "mobe-transport":
            transport_manifests.append(Path(package["manifest_path"]))
    checked_sources = 0
    for manifest in transport_manifests:
        package_root = manifest.parent
        for source in sorted((package_root / "src").rglob("*.rs")):
            relative = source.relative_to(package_root).as_posix()
            violations.extend(source_violations(relative, source.read_text(encoding="utf-8")))
            checked_sources += 1
    return {
        "status": "FAIL" if violations else "PASS",
        "packages": len(packages),
        "sources": checked_sources,
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Guard Rust Zenoh dependencies and public signatures")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        report = check(args.root.resolve())
    except (OSError, ValueError, KeyError, json.JSONDecodeError, tomllib.TOMLDecodeError) as error:
        print(json.dumps({"status": "ERROR", "error": str(error)}), file=sys.stderr)
        return 2
    if report["violations"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({key: report[key] for key in ("status", "packages", "sources")}))
    return 1 if report["violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
