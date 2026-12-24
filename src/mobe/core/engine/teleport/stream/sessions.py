"""Carry the selected logical binding's transcript independently of its local projection."""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath

from mobe.core.engine.transfer.archive import session_files
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import read_private_file, write_private_file_atomic

TRANSCRIPT = "state/teleport-transcript.jsonl"


def _safe_id(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]+", value)
        or value in {".", ".."}
    ):
        raise ValueError("Invalid native session identifier")
    return value


def locate_transcript(spec, home):
    root = binding_directory(spec, home)
    ref = spec.session_ref
    if spec.harness == "claude":
        projects = root / "claude/projects"
        path = session_files.claude_session_file_in_session_root(
            projects, spec.cwd or str(home / "workspace"), _safe_id(ref)
        )
        location = {}
    elif spec.harness == "codex":
        path = session_files.codex_rollout_file_in_session_root(
            root / "sessions", _safe_id(ref)
        )
        location = {"rollout": path.relative_to(root / "sessions").as_posix()}
    elif spec.harness == "pi":
        path = session_files.pi_session_file_in_dir(root / "sessions", ref)
        location = {"filename": path.name}
    else:
        raise ValueError("Unsupported transcript format")
    if path.resolve(strict=True) != path or not path.is_relative_to(root):
        raise ValueError("Session transcript outside the binding directory")
    return path, location


def export_transcript(spec, home):
    if not spec.session_ref:
        return {}, {}
    path, location = locate_transcript(spec, home)
    data, _ = read_private_file(path, mode=path.stat().st_mode & 0o777)
    return location, {TRANSCRIPT: (data, 0o600)}


def install_transcript(spec, home, location):
    root = binding_directory(spec, home)
    ref = spec.session_ref
    if not ref:
        return
    data, _ = read_private_file(home / TRANSCRIPT)
    if spec.harness == "claude":
        target = session_files.claude_session_target_in_session_root(
            root / "claude/projects", spec.cwd, _safe_id(ref)
        )
    elif spec.harness == "codex":
        relative = PurePosixPath(location["rollout"])
        if (
            len(relative.parts) != 4
            or not re.fullmatch(r"\d{4}/\d{2}/\d{2}", relative.parent.as_posix())
            or not re.fullmatch(r"rollout-[a-zA-Z0-9._:-]+\.jsonl", relative.name)
            or not relative.name.endswith("-" + _safe_id(ref) + ".jsonl")
        ):
            raise ValueError("Invalid rollout location")
        target = root / "sessions" / relative
    elif spec.harness == "pi":
        from mobe.core.edge.adapters.harness.pi.interface import pi_session_id

        name = location["filename"]
        native_id = pi_session_id(ref)
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]+\.jsonl", name) or not name.endswith(
            f"_{native_id}.jsonl"
        ):
            raise ValueError("Invalid Pi transcript location")
        line, sep, rest = data.partition(b"\n")
        header = json.loads(line)
        if header.get("type") != "session" or header.get("id") != native_id:
            raise ValueError("Invalid Pi session header")
        header["cwd"] = spec.cwd
        data = (
            json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
            + sep
            + rest
        )
        target = root / "sessions" / name
    else:
        raise ValueError("Unsupported transcript format")
    if target.resolve() != target or not target.is_relative_to(root):
        raise ValueError("Invalid target transcript location")
    write_private_file_atomic(target, data, exclusive=True)
    if target.read_bytes() != data:
        raise ValueError("Installed transcript differs from the bundle")
    (home / TRANSCRIPT).unlink()
