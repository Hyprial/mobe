"""Shared helpers: a miniature repository with one component per ecosystem.

A named module inside the canonical test package, not ``conftest``: xdist
workers import test modules by package path, and a bare ``import conftest``
resolves against whichever test directory a worker imported first.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts/ci"))
sys.path.insert(0, str(REPO / "scripts/verify"))

import third_party_notices as notices  # noqa: E402

CARGO_LOCKS = (
    "crates/Cargo.lock",
    "clients/native/Cargo.lock",
    "clients/native/src-tauri/Cargo.lock",
)


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def cargo_lock(name: str, version: str) -> str:
    return (
        '[[package]]\nname = "mobe-local"\nversion = "0.1.0"\n\n'
        f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
    )


INFO_START = bytes.fromhex("3077af0c9274080241e1c107e6d618e6")
INFO_END = bytes.fromhex("f932433186182072008242104116d8f2")


def framed_binary(framed: bytes, *, declared: int | None = None) -> bytes:
    """A Go binary's build information around the already framed module list."""

    def uvarint(length: int) -> bytes:
        encoded = bytearray()
        while length >= 0x80:
            encoded.append(length & 0x7F | 0x80)
            length >>= 7
        return bytes(encoded) + bytes([length])

    header = b"\xff Go buildinf:" + bytes([8, 2]) + b"\0" * 16
    version = b"go1.27.4"
    length = uvarint(len(framed) if declared is None else declared)
    return b"\x7fELF" + b"\0" * 60 + header + uvarint(len(version)) + version + length + framed


def go_binary(*lines: str) -> bytes:
    """Bytes shaped like a Go binary carrying these module-info lines."""

    module_info = "".join(f"{line}\n" for line in ("path\texample.test/sidecar", *lines)).encode()
    return framed_binary(INFO_START + module_info + INFO_END)


def component(
    ecosystem: str,
    name: str,
    version: str,
    source_lock: str,
    *,
    license: str = "MIT",
    notice: str = "absent-upstream",
    artifacts: list[str] | None = None,
    texts: dict[str, str] | None = None,
) -> dict:
    if artifacts is None:
        artifacts = ["dmg"] if source_lock.startswith("clients/") else ["wheel"]
    files = texts or {f"third-party/{ecosystem}/{notices.safe_name(name)}/LICENSE": f"{name} license text\n"}
    built = {
        "ecosystem": ecosystem,
        "name": name,
        "version": version,
        "license": license,
        "notice": notice,
        "artifacts": artifacts,
        "files": sorted(files),
        "source_lock": source_lock,
        "_texts": files,
    }
    if ecosystem == "go":
        built["_platforms"] = list(notices.GO_PLATFORMS)
    return built


def make_repo(root: Path) -> list[dict]:
    write(root, CARGO_LOCKS[0], cargo_lock("serde", "1.0.0"))
    write(root, CARGO_LOCKS[1], cargo_lock("tauri", "2.0.0"))
    write(root, CARGO_LOCKS[2], cargo_lock("tao", "0.30.0"))
    write(root, "sidecar/mobe-tailcat/go.sum", "github.com/spf13/cobra v1.8.0 h1:aaa=\n")
    write(
        root,
        "gui/package-lock.json",
        json.dumps(
            {
                "name": "gui",
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "gui", "version": "0.0.0"},
                    "node_modules/react": {"version": "18.3.1"},
                    "node_modules/vite": {"version": "6.0.0", "dev": True},
                },
            }
        ),
    )
    write(
        root,
        "packaging/legal/vendored.json",
        json.dumps(
            {
                "schema": "mobe.vendored-notices/v1",
                "components": [
                    {
                        "name": "Geist",
                        "version": "1.0",
                        "license": "OFL-1.1",
                        "notice": "absent-upstream",
                        "artifacts": ["wheel", "dmg"],
                        "texts": [
                            {
                                "source": "gui/docs/licenses/Geist-OFL.txt",
                                "path": "third-party/vendored/Geist/OFL.txt",
                            }
                        ],
                    }
                ],
            }
        ),
    )
    write(root, "gui/docs/licenses/Geist-OFL.txt", "SIL OPEN FONT LICENSE\n")
    return [
        component("cargo", "serde", "1.0.0", CARGO_LOCKS[0]),
        component("cargo", "tauri", "2.0.0", CARGO_LOCKS[1]),
        component("cargo", "tao", "0.30.0", CARGO_LOCKS[2]),
        component("go", "github.com/spf13/cobra", "v1.8.0", "sidecar/mobe-tailcat/go.sum"),
        component("npm", "react", "18.3.1", "gui/package-lock.json", artifacts=["wheel", "dmg"]),
    ]
