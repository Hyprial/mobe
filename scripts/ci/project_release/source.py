"""Read only successful dev builds. Dispatch SHA and target SHA are distinct.

The API URL and workflow paths are fixed here. No user-supplied locations, tags or
shell commands are accepted. The authorization header is not forwarded on redirect.
TestFlight does not expose dispatch inputs on the run. Read only the admit job's
TARGET and TRACK, never upload logs or assume head_sha was the packaged commit.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.request import Request, urlopen

from .catalog import digest, unique

REPO = "Hyprial/mobe"
SHA = re.compile("[a-f0-9]{40}")
WORKFLOWS = {
    "wheels": "wheel-release",
    "clients": "package-clients",
    "android": "package-clients",
    "ios": "testflight",
}


def request(path: str):
    req = Request(f"https://api.github.com/repos/{REPO}/{path}")
    req.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_TOKEN']}")
    return urlopen(req, timeout=120)


def api(path: str) -> dict:
    with request(path) as response:
        return json.load(response)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, timeout=120).strip()


def matches(run: dict, workflow: str, event: str) -> bool:
    return (
        run["head_branch"] == "dev"
        and run["event"] == event
        and run["path"] == f".github/workflows/{workflow}.yml"
        and run["conclusion"] == "success"
        and run["status"] == "completed"
        and run["repository"]["full_name"]
        == run["head_repository"]["full_name"]
        == REPO
        and SHA.fullmatch(run["head_sha"]) is not None
    )


def select_target(control: str, requested: str) -> dict:
    if not SHA.fullmatch(control) or requested and not SHA.fullmatch(requested):
        raise ValueError("expected full lowercase commit")
    if git("rev-parse", "HEAD") != control:
        raise ValueError("unexpected controller checkout")
    query = "actions/workflows/gate.yml/runs?branch=dev&event=push&status=success&per_page=100"
    if requested:
        git("merge-base", "--is-ancestor", requested, control)
        query += f"&head_sha={requested}"
    runs = {}
    for run in api(query)["workflow_runs"]:
        if matches(run, "gate", "push"):
            runs.setdefault(run["head_sha"], run)
    history = (
        [requested]
        if requested
        else git("rev-list", "--first-parent", control).splitlines()
    )
    for sha in history:
        if sha in runs:
            gate = runs[sha]
            version = git("show", f"{sha}:VERSION")
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", version):
                raise ValueError("invalid target version")
            return {
                "controller": control,
                "sha": sha,
                "version": version,
                "gate": gate["id"],
                "gate_attempt": gate["run_attempt"],
            }
    raise ValueError("no successful dev push gate for the requested source")


def parse_manifest(raw: str) -> dict:
    if not raw:
        return {}
    doc = json.loads(raw, object_pairs_hook=unique)
    if (
        not isinstance(doc, dict)
        or set(doc)
        not in (
            {"track", "wheels", "clients", "ios"},
            {"track", "wheels", "clients", "ios", "android"},
        )
        or doc["track"] not in ("stable", "internal")
    ):
        raise ValueError("expected track, wheels, clients, ios and optional android")
    for key in doc.keys() - {"track"}:
        if not isinstance(doc[key], str) or not re.fullmatch(
            r"[1-9]\d{0,17}/[1-9]\d{0,4}", doc[key]
        ):
            raise ValueError("expected run/attempt")
    return doc


def daily_manifest(sha: str, version: str) -> dict:
    """Use a complete published daily batch only when its source is exactly the selected dev SHA."""
    with urlopen(
        "https://dl.hyprial.com/release/internal.json", timeout=30
    ) as response:
        pointer = json.load(response, object_pairs_hook=unique)
    if pointer["commit"] != sha:
        return {}
    url = f"https://dl.hyprial.com/release/internal/{version}%2Bg{sha[:7]}/release-manifest.json"
    if (
        pointer["manifest"] != url
        or pointer["track"] != "internal"
        or pointer["schema"] != "mobe-track-pointer@1"
        or pointer["version"] != f"{version}+g{sha[:7]}"
    ):
        raise ValueError("wrong daily pointer")
    with urlopen(url, timeout=30) as response:
        data = response.read(1_000_000)
    batch = json.loads(data, object_pairs_hook=unique)
    if (
        hashlib.sha256(data).hexdigest() != pointer["sha256"]
        or batch["schema"] != "mobe-track-release@1"
        or batch["sourceCommit"] != sha
        or batch["track"] != "internal"
        or batch["version"] != f"{version}+g{sha[:7]}"
        or batch["status"] != "complete"
        or batch["failed"]
    ):
        raise ValueError("daily manifest mismatch")
    ids = {
        name: f"{part['runId']}/{part['runAttempt']}"
        for name, part in batch["parts"].items()
    }
    if set(ids) != {"wheels", "clients", "ios"}:
        raise ValueError("incomplete daily batch")
    refs = parse_manifest(json.dumps({"track": "internal", **ids}))
    return {**refs, "published": batch["parts"], "pointer": pointer}


def attempt(part: str, reference: str, sha: str, track: str) -> dict:
    run_id, number = map(int, reference.split("/"))
    run = api(f"actions/runs/{run_id}/attempts/{number}")
    if (
        not matches(run, WORKFLOWS[part], "workflow_dispatch")
        or run["id"] != run_id
        or run["run_attempt"] != number
    ):
        raise ValueError("invalid build attempt")
    git("merge-base", "--is-ancestor", sha, run["head_sha"])
    git("merge-base", "--is-ancestor", run["head_sha"], "HEAD")
    if (
        part == "wheels"
        and run["display_title"] != f"wheel-release {track} {sha} dry_run=true"
    ):
        raise ValueError("wrong wheel stage")
    if part in ("clients", "android"):
        prefix = f"package-clients {track} {sha} platforms="
        if not run["display_title"].startswith(prefix):
            raise ValueError("wrong client packaging target")
    return run


def ios_build(run: dict, sha: str, track: str) -> str:
    jobs = api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs")["jobs"]
    ok = {j["name"]: j["id"] for j in jobs if j["conclusion"] == "success"}
    if set(ok) != {"admit", "upload"} or len(jobs) != 2:
        raise ValueError("missing TestFlight admission or upload")
    with request(f"actions/jobs/{ok['admit']}/logs") as response:
        text = response.read(2_000_000).decode("utf-8-sig")
    for key, expected in [("TARGET", sha), ("TRACK", track)]:
        fields = re.findall(rf"^\S+Z +{key}: ([a-z0-9]+)\r?$", text, re.MULTILINE)
        if fields != [expected]:
            raise ValueError(f"unproven TestFlight {key}")
    return f"{run['run_number']}.{run['run_attempt']}"


def artifact(run: dict, name: str) -> dict:
    rows = api(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
    results = [a for a in rows if a["name"] == name and not a["expired"]]
    if len(results) != 1 or results[0]["workflow_run"]["id"] != run["id"]:
        raise ValueError("missing, expired or ambiguous artifact")
    found = results[0]
    if (
        not re.fullmatch("sha256:[a-f0-9]{64}", found["digest"])
        or not 0 < found["size_in_bytes"] < 2_000_000_000
    ):
        raise ValueError("expected bounded artifact with digest")
    return found


def download(info: dict, path: Path) -> None:
    count = 0
    with (
        request(f"actions/artifacts/{int(info['id'])}/zip") as response,
        path.open("xb") as out,
    ):
        while data := response.read(1024 * 1024):
            count += len(data)
            if count > info["size_in_bytes"]:
                raise ValueError("artifact larger than advertised")
            out.write(data)
    if count != info["size_in_bytes"] or f"sha256:{digest(path)}" != info["digest"]:
        raise ValueError("artifact digest or size mismatch")
