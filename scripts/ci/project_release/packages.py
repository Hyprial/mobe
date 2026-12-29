"""Verify immutable Actions bundles before any product code is executed.

The staged wheels, formal desktop package, optional Android APK and TestFlight build
retain their own run and attempt. An internal or locally built diagnostic wheel
can exercise tests but cannot authorize a stable handoff.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import zipfile

from scripts.ci.verify_tailcat_wheels import TARGETS, verify_set, verify_wheel

from . import source
from .catalog import ROOT, digest, unique

DESKTOP = {
    ("macos", "dmg"),
    ("linux", "deb"),
    ("linux", "appimage"),
    ("windows", "nsis-installer"),
}
APK = ("android", "apk")


def unpack(archive: Path, folder: Path) -> None:
    folder.mkdir()
    with zipfile.ZipFile(archive) as bundle:
        if (
            len(bundle.infolist()) > 25
            or sum(i.file_size for i in bundle.infolist()) > 3_000_000_000
        ):
            raise ValueError("oversized bundle")
        for info in bundle.infolist():
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", info.filename):
                raise ValueError("expected flat package bundle")
            with bundle.open(info) as src, (folder / info.filename).open("xb") as dst:
                shutil.copyfileobj(src, dst)


def checksums(folder: Path, table: str) -> dict:
    hashes = {p.name: digest(p) for p in sorted(folder.iterdir()) if p.name != table}
    expected = "".join(f"{value}  {name}\n" for name, value in hashes.items()).encode()
    if not hashes or (folder / table).read_bytes() != expected:
        raise ValueError("bundle bytes do not match its checksum table")
    return hashes


def clients(
    folder: Path, sha: str, track: str, version: str, run: dict, expected: set
) -> dict:
    v2 = (folder / "clients-SHA256SUMS").exists()
    hashes = checksums(folder, "clients-SHA256SUMS" if v2 else "SHA256SUMS")
    doc = json.loads(
        (folder / "clients-manifest.json").read_text(), object_pairs_hook=unique
    )
    fields = {
        "sourceCommit": sha,
        "shortCommit": sha[:7],
        "version": version,
        "track": track,
    }
    if v2:
        fields.update(
            expectedVersion=version, runId=run["id"], runAttempt=run["run_attempt"]
        )
    if any(doc.get(key) != value for key, value in fields.items()):
        raise ValueError("client identity mismatch")
    rows = doc["files"]
    if (
        version.partition("+")[0] == "0.5.7"
        and expected == DESKTOP | {APK}
        and "android" not in doc["builtPlatforms"]
    ):
        expected = DESKTOP
    if (
        len(rows) != len(expected)
        or {(p["platform"], p["kind"]) for p in rows} != expected
    ):
        raise ValueError("incomplete or duplicate client set")
    names = {r["filename"] for r in rows}
    platforms = {p for p, _ in expected}
    if len(names) != len(rows) or set(doc["builtPlatforms"]) != platforms:
        raise ValueError("client platform mismatch")
    manifests = {doc["platforms"][p]["manifestFile"] for p in platforms}
    if set(hashes) != names | manifests | {"clients-manifest.json"}:
        raise ValueError("unexpected client files")
    for row in rows:
        name, signing = row["filename"], row["signing"]
        if (
            hashes[name] != row["sha256"]
            or (folder / name).stat().st_size != row["bytes"]
        ):
            raise ValueError("client digest mismatch")
        if row["kind"] == "dmg" and not (
            name.endswith(".dmg")
            and signing["mode"] == "formal"
            and signing["method"] == "developer-id"
            and signing["notarized"] is True
        ):
            raise ValueError("expected signed and notarized DMG")
        if row["kind"] == "apk" and not (
            name.endswith(".apk")
            and signing["method"] == "persistent-keystore"
            and re.fullmatch("[0-9a-f]{64}", signing["certSha256"])
        ):
            raise ValueError("expected signed Android build")
    return hashes


def compare_published(parts: dict, published: dict) -> None:
    """A signed build run alone does not prove which bytes were published."""
    files = published["clients"]["files"]
    expected = {entry["filename"]: entry["sha256"] for entry in files}
    actual = {
        name: sha
        for name, sha in parts["clients"]["files"].items()
        if not name.endswith(".json")
    }
    if (
        any(p["conclusion"] != "success" for p in published.values())
        or any(
            published[k]["artifactId"] != parts[k]["artifact"]
            for k in ("clients", "wheels")
        )
        or published["wheels"]["sha256sums"] != parts["wheels"]["sha256sums"]
        or published["ios"]["buildNumber"] != parts["ios"]["build"]
        or not expected
        or len(files) != len(expected)
        or expected != actual
    ):
        raise ValueError(
            "published files or build identifiers differ from the downloaded batch"
        )


def batch(info: dict) -> str:
    body = {k: info[k] for k in ("sha", "track", "parts", "installed")}
    if info.get("managed"):
        body["managed"] = True
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def native_wheel(info: dict, target: str) -> dict:
    """The controller's verified manifest, never a receipt, selects the expected bytes."""
    if target not in TARGETS or target.startswith("windows/"):
        raise ValueError("unsupported device platform")
    version = info["package_version"]
    name = f"mobe-{version}-cp312-abi3-{TARGETS[target][0]}.whl"
    value = info["parts"]["wheels"]["files"].get(name)
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("missing native wheel in verified package set")
    return {"file": name, "sha256": value, "version": version, "source": info["sha"]}


def part_name(target: str) -> str:
    return "wheel-part-" + target.replace("/", "-")


def build_admission(info: dict) -> datetime:
    """Do not reuse wheel-build parts from before admission on a previous attempt."""
    jobs = source.api(
        f"actions/runs/{info['run']}/attempts/{info['attempt']}/jobs?per_page=100"
    )["jobs"]
    (job,) = [j for j in jobs if j["name"] == "pair-admission"]
    if (
        job["conclusion"] != "success"
        or job["run_attempt"] != int(info["attempt"])
        or job["run_id"] != int(info["run"])
        or job["head_sha"] != info["controller"]
    ):
        raise ValueError("missing admission for this attempt")
    return datetime.fromisoformat(job["completed_at"])


def diagnostic(work: Path, info: dict) -> dict:
    """Reuse wheel-build, without signing, staging a release, or publishing."""
    after = build_admission(info)
    version = f"{info['version']}+g{info['sha'][:7]}"
    folder = work / "wheels"
    folder.mkdir()
    parts = {}
    for target, (tag, *_) in TARGETS.items():
        part = source.artifact({"id": int(info["run"])}, part_name(target))
        if (
            datetime.fromisoformat(part["created_at"]) < after
            or part["workflow_run"]["head_sha"] != info["controller"]
        ):
            raise ValueError("stale diagnostic wheel")
        archive = work / f"{part_name(target)}.zip"
        source.download(part, archive)
        dest = archive.with_suffix("")
        unpack(archive, dest)
        (file,) = dest.iterdir()
        if file.name != f"mobe-{version}-cp312-abi3-{tag}.whl":
            raise ValueError("wrong diagnostic platform or version")
        file.rename(folder / file.name)
        archive.unlink()
        parts[target] = {"artifact": part["id"], "digest": part["digest"]}
    checked = verify_set(folder, version, info["sha"], track="internal")
    wheels = {
        "run": f"{info['run']}/{info['attempt']}",
        "controller": info["controller"],
        "parts": parts,
        "files": {p.name: digest(p) for p in checked},
    }
    return {
        "track": "diagnostic",
        "parts": {"wheels": wheels},
        "package_version": version,
    }


def acquire(work: Path, identity: dict, references: dict) -> dict:
    if references.get("track") == "diagnostic":
        if not identity.get("managed") or set(references) != {"track"}:
            raise ValueError("unexpected diagnostic references")
        return diagnostic(work, identity)
    sha, base, track = identity["sha"], identity["version"], references["track"]
    version = base if track == "stable" else f"{base}+g{sha[:7]}"
    parts = {}
    for key in ("ios", "wheels", "clients", "android"):
        if key not in references:
            continue
        ref = references[key]
        run = source.attempt(key, ref, sha, track)
        record = {"run": ref, "controller": run["head_sha"]}
        parts[key] = record
        if key == "ios":
            record["build"] = source.ios_build(run, sha, track)
            record["marketing_version"] = ".".join(base.split(".")[:3])
            continue
        slug = (
            f"wheels-{track}-{sha}" if key == "wheels" else f"clients-{track}-{sha[:7]}"
        )
        info = source.artifact(run, f"mobe-{slug}-{run['run_attempt']}")
        archive, folder = work / f"{key}.zip", work / key
        source.download(info, archive)
        unpack(archive, folder)
        record.update(artifact=info["id"], digest=info["digest"])
        if key == "wheels":
            record["files"] = checksums(folder, "SHA256SUMS")
            record["sha256sums"] = digest(folder / "SHA256SUMS")
            verify_set(folder, version, sha, track=track)
        else:
            expected = DESKTOP if "android" in references else DESKTOP | {APK}
            record["files"] = clients(
                folder,
                sha,
                track,
                version,
                run,
                {APK} if key == "android" else expected,
            )
    result = {"track": track, "parts": parts, "package_version": version}
    if "published" in references:
        compare_published(parts, references["published"])
        result["published"] = {
            k: references["pointer"][k] for k in ("manifest", "sha256")
        }
    return result


def install(work: Path, identity: dict, *, target: str = "darwin/arm64") -> dict:
    folder = work / "wheels"
    paths = list(folder.glob(f"*-{TARGETS[target][0]}.whl"))
    if len(paths) != 1:
        raise ValueError(f"expected exactly one wheel for {target}")
    wheel = paths[0]
    version, sha = identity["package_version"], identity["sha"]
    verify_wheel(wheel, version, target, sha)
    value = digest(wheel)
    if (
        identity["parts"]
        and identity["parts"]["wheels"]["files"].get(wheel.name) != value
    ):
        raise ValueError("wheel changed before install")
    venv = ROOT / ".venv"
    if venv.exists():
        raise ValueError("refusing to replace an existing environment")
    python = venv / "bin/python"
    subprocess.run(
        ["uv", "venv", "--python", "3.12", str(venv)], check=True, timeout=120
    )
    subprocess.run(
        ["uv", "pip", "install", "--python", str(python), str(wheel)],
        check=True,
        timeout=360,
    )
    probe = """import importlib.metadata as md, json, pathlib, sys
import mobe
prefix = pathlib.Path(sys.prefix).resolve()
module = pathlib.Path(mobe.__file__).resolve()
if not module.is_relative_to(prefix):
    sys.exit("unexpected import outside product environment")
release = json.loads((module.parent / "_gui" / "release.json").read_text())
print(json.dumps([md.version("mobe"), release["sourceCommit"], release["packageVersion"]]))
"""
    actual = subprocess.check_output(
        [str(python), "-I", "-c", probe], text=True, timeout=30
    )
    if json.loads(actual) != [version, sha, version]:
        raise ValueError("installed product does not match the selected package")
    return {"file": wheel.name, "sha256": value, "version": version, "source": sha}


def paired_wheel(work: Path, info: dict, *, target: str | None = None) -> None:
    """Download the selected bytes, never rebuild on either endpoint."""
    if bool(target) != bool(info.get("managed")):
        raise ValueError("wrong pair source")
    if info["track"] == "diagnostic":
        run = {"id": int(info["run"])}
        name = (
            part_name(target)
            if target
            else f"diagnostic-cli-{info['run']}-{info['attempt']}"
        )
        expected = info["parts"]["wheels"]["parts"][target] if target else None
    else:
        wheels = info["parts"]["wheels"]
        expected = wheels
        run = source.attempt("wheels", wheels["run"], info["sha"], info["track"])
        name = f"mobe-wheels-{info['track']}-{info['sha']}-{run['run_attempt']}"
    record = source.artifact(run, name)
    if expected is not None and (record["id"], record["digest"]) != (
        expected["artifact"],
        expected["digest"],
    ):
        raise ValueError("different staged wheel set")
    path = work / "package.zip"
    source.download(record, path)
    unpack(path, work / "wheels")
    installed = native_wheel(info, target) if target else info["installed"]
    if (
        Path(installed["file"]).name != installed["file"]
        or digest(work / "wheels" / installed["file"]) != installed["sha256"]
    ):
        raise ValueError("pair package differs from the daily install")
