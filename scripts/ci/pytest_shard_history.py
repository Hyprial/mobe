"""Freeze Linux Gate JUnit timings. Network access is explicit and separate from generation."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import suppress
from decimal import Decimal, ROUND_HALF_UP
from os.path import samestat
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from zipfile import ZipFile

EMPTY_MODULES = {"tests/daemon/channels/mcp/lifecycle/test_mcp_channel_owner_migration_e2e.py"}


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def timings(xml: bytes, modules: dict[str, str], counts=None) -> tuple[dict[str, Decimal], set[str]]:
    require(b"<!" not in xml and b"\0" not in xml, "unsupported XML declaration")
    root = ET.fromstring(xml)
    require(root.tag == "testsuites" and len(root) == 1, "expected one suite")
    suite = root[0]
    require(suite.tag == "testsuite" and suite.get("name") == "pytest" and len(suite) > 0, "missing pytest suite")
    require(suite.get("errors") == suite.get("failures") == "0", "failed tests")
    require(int(suite.attrib["tests"]) >= len(suite), "invalid count including subtests")
    require(int(suite.attrib["skipped"]) == len(suite.findall("testcase/skipped")), "skip count mismatch")
    seen, cases = set(), set()
    total = defaultdict(Decimal)
    for case in suite:
        require(case.tag == "testcase" and case.find("failure") is None and case.find("error") is None, "bad case")
        identity = case.get("classname"), case.attrib["name"]
        require(identity not in cases, "duplicate case")
        cases.add(identity)
        module = case.get("classname") or case.attrib["name"]
        while module and module not in modules:
            module = module.rpartition(".")[0]
        require(bool(module), "unmapped test")
        path = modules[module]
        seen.add(path)
        if counts is not None:
            counts[path] += 1
        seconds = case.attrib["time"]
        require(bool(re.fullmatch(r"(?:\d{1,5}(?:\.\d+)?|\.\d+)", seconds)), "invalid case time")
        if case.find("skipped") is None:
            total[path] += Decimal(seconds) * 1000
    return dict(total), seen


def read_sample(root: Path, *, replay_counts=None) -> tuple[dict, dict[str, Decimal]]:
    def load(key: str) -> dict:
        return json.loads((root / f"{key}.json").read_bytes())

    run = load("run")
    rid = run["id"]
    require(run["path"] == ".github/workflows/gate.yml" and run["conclusion"] == "success", "not a successful Gate")
    require(type(rid) is int and rid > 0 and run["run_attempt"] == 1, "expected a first attempt")
    files = json.loads((root / "paths.json").read_bytes())
    require(files == sorted(set(files)) and len(files) >= 4, "invalid file list")
    for path in files:
        require(
            bool(re.fullmatch(r"tests/(?:[\w.-]+/)*(?:test_[\w.-]+|[\w.-]+_test)\.py", path))
            and not {".", ".."}.intersection(path.split("/")),
            "invalid path",
        )
    modules = {path[:-3].replace("/", "."): path for path in files}
    require(len(modules) == len(files), "ambiguous modules")
    digest = hashlib.sha256(json.dumps(files, separators=(",", ":")).encode()).hexdigest()
    jobs = load("jobs")["jobs"]
    artifacts = load("artifacts")["artifacts"]
    sha = load("1")["sha"]
    require(bool(re.fullmatch("[a-f0-9]{40}", sha)), "invalid tested commit")
    totals, covered = {}, set()
    for i in range(1, 5):
        (job,) = [j for j in jobs if j["name"] == f"pytest ({i})"]
        require(
            job["run_id"] == rid
            and job["run_attempt"] == 1
            and job["conclusion"] == "success"
            and job["labels"] == ["ubuntu-latest"],
            "unexpected shard job",
        )
        require(f"Actor turn guard ({sha})" in {s["name"] for s in job["steps"]}, "mixed commits")
        data = load(str(i))
        count = (len(files) + 4 - i) // 4
        expected = dict(
            mode="full", kind="full", shard=i, shards=4, total=len(files), shardCount=count, planDigest=digest
        )
        require(data == dict(sha=sha, workers=4, dist="loadfile", report=expected), "incompatible plan")
        (artifact,) = [a for a in artifacts if a["name"] == f"pytest-shard-{i}"]
        blob = (root / f"{i}.zip").read_bytes()
        require(
            artifact["workflow_run"]["id"] == rid
            and artifact["digest"] == "sha256:" + hashlib.sha256(blob).hexdigest(),
            "artifact mismatch",
        )
        with ZipFile(io.BytesIO(blob)) as archive:
            (info,) = [f for f in archive.infolist() if f.filename == f"shard-{i}.xml"]
            require(info.file_size <= 64 * 1024 * 1024, "report too large")
            weights, seen = timings(archive.read(info), modules, replay_counts)
        if replay_counts is not None:
            require(seen <= set(files[i - 1::4]), "expected round robin for replay")
        require(covered.isdisjoint(seen) and 0 < len(seen) <= count, "duplicate or excess files")
        covered.update(seen)
        totals.update(weights)
    require(set(files) - covered <= EMPTY_MODULES and bool(totals), "incomplete reports")
    return dict(run=rid, attempt=1, sha=sha), totals


def generate(roots: list[Path]) -> bytes:
    require(len(roots) == 5, "need five runs")
    samples = []
    by_file = defaultdict(list)
    for root in roots:
        sample, times = read_sample(root)
        samples.append(sample)
        for path, ms in times.items():
            by_file[path].append(ms)
    require(len({s["run"] for s in samples}) == 5, "repeated run")
    weights = {
        path: max(1, int(median(ms).to_integral_value(rounding=ROUND_HALF_UP))) for path, ms in by_file.items()
    }
    result = dict(version=1, unit="ms", samples=sorted(samples, key=lambda s: s["run"]), weights=weights)
    return (json.dumps(result, indent=2, sort_keys=True) + "\n").encode()


def collect(root: Path, run_id: int) -> None:
    """Validate a staged sample before publishing it with a directory rename."""
    root = root.absolute()
    if root.exists() or root.is_symlink():
        raise FileExistsError(root)
    missing = []
    for parent in root.parents:
        if parent.is_dir():
            break
        missing.append(parent)
    else:
        raise FileNotFoundError(root.parent)
    with TemporaryDirectory(dir=parent, prefix=".pytest-shard-") as temporary:
        staged = Path(temporary) / "sample"
        staged.mkdir()
        _download_sample(staged, run_id)
        sample, _ = read_sample(staged)
        require(sample["run"] == run_id, "run mismatch")
        _publish_sample(staged, root, missing)


def _publish_sample(staged: Path, root: Path, missing: list[Path]) -> None:
    """Publish the sample and roll back newly created, still-empty parents on failure."""
    created = []
    try:
        for directory in reversed(missing):
            try:
                directory.mkdir()
            except FileExistsError:
                if not directory.is_dir():
                    raise
            else:
                created.append((directory, directory.lstat()))
        if root.exists() or root.is_symlink():
            raise FileExistsError(root)
        staged.rename(root)
    except BaseException:
        for directory, identity in reversed(created):
            with suppress(OSError):
                if samestat(directory.lstat(), identity):
                    directory.rmdir()
        raise


def _download_sample(root: Path, run_id: int) -> None:
    """Download into an empty directory without extracting archives or retaining logs."""

    def api(path: str, *, job_log: bool = False) -> bytes:
        command = ["gh", "api", f"repos/Hyprial/mobe/{path}"]
        if not job_log:
            return subprocess.run(command, check=True, stdout=subprocess.PIPE, timeout=180).stdout
        result = subprocess.run([*command, "--allow-escape-sequences"], capture_output=True, timeout=180)
        if result.returncode and result.stderr.partition(b"\n")[0].rstrip() == b"unknown flag: --allow-escape-sequences":
            result = subprocess.run(command, capture_output=True, timeout=180)
        result.check_returncode()
        return result.stdout

    def save(name: str, data: object) -> None:
        (root / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    base = f"actions/runs/{run_id}"
    jobs = json.loads(api(base + "/jobs"))
    artifacts = json.loads(api(base + "/artifacts"))
    save("run", json.loads(api(base)))
    save("jobs", jobs)
    save("artifacts", artifacts)
    for i in range(1, 5):
        (job,) = [j for j in jobs["jobs"] if j["name"] == f"pytest ({i})"]
        (artifact,) = [a for a in artifacts["artifacts"] if a["name"] == f"pytest-shard-{i}"]
        (sha,) = [
            s["name"].removeprefix("Actor turn guard (").removesuffix(")")
            for s in job["steps"]
            if s["name"].startswith("Actor turn guard (")
        ]
        require(bool(re.fullmatch("[0-9a-f]{40}", sha)), "invalid tested commit")
        log = api(f"actions/jobs/{int(job['id'])}/logs", job_log=True).decode(errors="replace")
        (report,) = re.findall(r"PYTEST_SHARD (\{[^\r\n]+\})", log)
        require("-n 4 --dist=loadfile --max-worker-restart=0" in log, "unexpected workers")
        save(str(i), dict(sha=sha, workers=4, dist="loadfile", report=json.loads(report)))
        (root / f"{i}.zip").write_bytes(api(f"actions/artifacts/{int(artifact['id'])}/zip"))
    tree = json.loads(api(f"git/trees/{sha}"))
    (tests,) = [t["sha"] for t in tree["tree"] if t["path"] == "tests"]
    subtree = json.loads(api(f"git/trees/{tests}?recursive=1"))
    require(not subtree["truncated"], "incomplete test tree")
    save(
        "paths",
        sorted(
            "tests/" + t["path"]
            for t in subtree["tree"]
            if t["type"] == "blob"
            and t["mode"].startswith("100")
            and re.fullmatch(r"test_.*\.py|.*_test\.py", t["path"].split("/")[-1])
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("runs", type=int, nargs=5)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("pytest-shard-weights.json"))
    args = parser.parse_args()
    roots = [args.directory / str(r) for r in args.runs]
    if args.collect:
        for root, rid in zip(roots, args.runs, strict=True):
            collect(root, rid)
    for root, rid in zip(roots, args.runs, strict=True):
        require(json.loads((root / "run.json").read_bytes())["id"] == rid, "run mismatch")
    args.out.write_bytes(generate(roots))


if __name__ == "__main__":
    main()
