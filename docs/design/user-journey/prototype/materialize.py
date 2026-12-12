#!/usr/bin/env python3
"""Build public normalized inputs; restore historic bytes only from a pinned committed record."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checked_file(relative: str, expected: str) -> bytes:
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError("Evidence path leaves the repository")
    data = path.read_bytes()
    if sha256(data) != expected:
        raise ValueError(f"Evidence checksum mismatch: {relative}")
    return data


def neutral_bytes(version: str, manifest: dict) -> bytes:
    item = manifest["versions"][version]
    if item["kind"] == "base":
        data = checked_file(item["path"], item["neutral_sha256"])
    elif item["kind"] == "delta":
        base = neutral_bytes(item["base"], manifest)
        patch = json.loads(checked_file(item["path"], item["patch_sha256"]))
        if sha256(base) != patch["base_sha256"]:
            raise ValueError("Delta base checksum mismatch")
        pieces = []
        for op in patch["operations"]:
            if set(op) == {"copy"}:
                start, length = op["copy"]
                if not all(type(x) is int and x >= 0 for x in (start, length)) or start + length > len(base):
                    raise ValueError("Invalid delta byte range")
                pieces.append(base[start:start + length])
            elif set(op) == {"text"} and isinstance(op["text"], str):
                pieces.append(op["text"].encode("utf-8"))
            else:
                raise ValueError("Invalid delta operation")
        data = b"".join(pieces)
        if sha256(data) != patch["target_sha256"]:
            raise ValueError("Delta target checksum mismatch")
    else:
        raise ValueError("Unknown reconstruction kind")
    if len(data) != item["neutral_bytes"] or sha256(data) != item["neutral_sha256"]:
        raise ValueError(f"Normalized input checksum mismatch: {version}")
    return data


def historic_name(manifest: dict) -> bytes:
    source = manifest["normalization"]["source"]
    try:
        blob = subprocess.run(["git", "show", source["commit"] + ":" + source["path"]], cwd=ROOT,
                              env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}, check=True, capture_output=True).stdout
    except subprocess.CalledProcessError as error:
        raise ValueError("Pinned history is unavailable. Run: git fetch origin " + source["commit"]) from error
    if sha256(blob) != source["object_sha256"]:
        raise ValueError("Pinned Git object checksum mismatch")
    films = [f for f in json.loads(blob) if f.get("id") == source["film_id"]]
    if len(films) != 1:
        raise ValueError("Historic film record is not unique")
    events = [e for e in films[0]["steps"] if e.get("event") == source["event"]]
    if len(events) != 1 or not isinstance(events[0].get(source["field"]), str):
        raise ValueError("Historic organization record is not unique")
    name = events[0][source["field"]].encode("utf-8")
    if len(name) != source["expected_name_bytes"] or sha256(name) != source["expected_name_sha256"]:
        raise ValueError("Historic sample-name checksum mismatch")
    return name


def materialize(version: str, manifest: dict, mode: str = "neutral") -> bytes:
    data = neutral_bytes(version, manifest)
    if mode == "neutral":
        return data
    if mode != "original":
        raise ValueError("Unknown materialization mode")
    item = manifest["versions"][version]
    old, replacement = historic_name(manifest), manifest["normalization"]["replacement"].encode("utf-8")
    cursor, pieces = 0, []
    positions = item["replacement_offsets"]
    if len(positions) != item["replacement_count"]:
        raise ValueError("Replacement count mismatch")
    for position in positions:
        if type(position) is not int or position < cursor or data[position:position + len(replacement)] != replacement:
            raise ValueError("Replacement offset mismatch")
        pieces.extend([data[cursor:position], old])
        cursor = position + len(replacement)
    pieces.append(data[cursor:])
    result = b"".join(pieces)
    if len(result) != item["original_bytes"] or sha256(result) != item["original_sha256"]:
        raise ValueError(f"Historic input checksum mismatch: {version}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version")
    parser.add_argument("--mode", choices=["neutral", "original"], default="neutral")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify-all", action="store_true")
    args = parser.parse_args()
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    if args.verify_all:
        for version in manifest["versions"]:
            data = materialize(version, manifest, args.mode)
            print(f"PASS {version} {args.mode} {len(data)} {sha256(data)}")
        return
    if args.version not in manifest["versions"] or args.output is None:
        parser.error("Use --verify-all or --version ID --output /tmp/path.html")
    output = args.output.resolve()
    if output.is_relative_to(ROOT):
        parser.error("Generate outside the repository to preserve evidence and active sources")
    data = materialize(args.version, manifest, args.mode)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and output.read_bytes() != data:
        parser.error("Output already exists with different bytes; choose a new path")
    output.write_bytes(data)
    print(f"PASS {args.version} {args.mode} {output} {sha256(data)}")


if __name__ == "__main__":
    main()
