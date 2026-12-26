"""Stand-ins for ``gh`` and the public bucket used by the track-release tests.

``Hub`` answers ``gh api`` by endpoint: dispatches create runs that conclude as
``conclusions`` says, run, artifact and release records are dictionaries, and
artifact zips and release assets are built from bytes held here. Nothing reaches
a production remote, a credential or the public network.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

REPO = "owner/mobe"
WHEEL_SUMS = b"".join(
    f"{hashlib.sha256(name.encode()).hexdigest()}  mobe-0.5.6+g{{sha7}}-cp312-abi3-{name}.whl\n".encode()
    for name in ("macosx_13_0_arm64", "macosx_13_0_x86_64", "manylinux_2_17_x86_64", "manylinux_2_17_aarch64",
                 "win_amd64")
)
INSTALLERS = (
    ("macos", "arm64", "dmg", "mobe_{v}_aarch64-signed.dmg"),
    ("windows", "x86_64", "exe", "mobe_{v}_x64-unsigned-setup.exe"),
    ("linux", "x86_64", "appimage", "mobe_{v}_amd64.AppImage"),
    ("linux", "x86_64", "deb", "mobe_{v}_amd64.deb"),
    ("android", "arm64", "apk", "mobe-mobile-arm64-v8a.apk"),
)


def wheel_sums(sha: str) -> bytes:
    return WHEEL_SUMS.replace(b"{sha7}", sha[:7].encode())


def zipped(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return buffer.getvalue()


class Hub:
    def __init__(self, track: str = "internal") -> None:
        self.track = track
        self.runs: dict[int, dict] = {}
        self.artifacts: dict[int, list[dict]] = {}
        self.blobs: dict[int, bytes] = {}
        self.releases: dict[str, dict] = {}
        self.assets: dict[int, bytes] = {}
        self.dispatches: list[tuple[str, dict]] = []
        self.reruns: list[int] = []
        self.conclusions = {"wheel-release.yml": "success", "package-clients.yml": "success",
                            "testflight.yml": "success"}
        self.fail_dispatch: set[str] = set()
        self.public: dict[str, bytes] = {}
        self.next_id = 7000
        self.after_publish = None

    def run(self, workflow: str, title: str, conclusion: str, *, attempt: int = 1) -> dict:
        self.next_id += 1
        run = {"id": self.next_id, "path": f".github/workflows/{workflow}", "head_branch": "dev",
               "event": "workflow_dispatch", "head_repository": {"full_name": REPO}, "status": "completed",
               "conclusion": conclusion, "run_attempt": attempt, "run_number": 40 + len(self.runs),
               "display_title": title, "head_sha": "d" * 40}
        self.runs[run["id"]] = run
        return run

    def artifact(self, run_id: int, name: str, body: bytes) -> int:
        artifact_id = 90000 + len(self.blobs) + 1
        self.blobs[artifact_id] = body
        self.artifacts.setdefault(run_id, []).append(
            {"id": artifact_id, "name": name, "expired": False, "workflow_run": {"id": run_id}})
        return artifact_id

    def complete(self, workflow: str, inputs: dict, run: dict) -> None:
        if run["conclusion"] != "success":
            return
        sha, attempt = inputs.get("sha") or inputs.get("ref"), run["run_attempt"]
        if workflow == "wheel-release.yml" and inputs["dry_run"] == "true":
            self.artifact(run["id"], f"mobe-wheels-{self.track}-{sha}-{attempt}", zipped({"SHA256SUMS": wheel_sums(sha)}))
        elif workflow == "wheel-release.yml" and self.after_publish is not None:
            self.after_publish(inputs)
        elif workflow == "package-clients.yml":
            self.artifact(run["id"], f"mobe-clients-{self.track}-{sha[:7]}-{attempt}", b"not read")
            self.publish_prerelease(sha)

    def publish_prerelease(self, sha: str) -> None:
        version = f"0.5.6+g{sha[:7]}"
        bodies, files = {}, []
        for platform, arch, kind, pattern in INSTALLERS:
            name = pattern.format(v=version)
            bodies[name] = f"{platform} installer of {sha}".encode()
            files.append({"platform": platform, "arch": arch, "kind": kind, "filename": name,
                          "bytes": len(bodies[name]), "sha256": hashlib.sha256(bodies[name]).hexdigest(),
                          "signing": {"mode": "formal" if platform == "macos" else "candidate"}})
        for platform, arch in sorted({(row["platform"], row["arch"]) for row in files}):
            bodies[f"manifest-{platform}-{arch}.json"] = json.dumps({"platform": platform, "arch": arch}).encode()
        bodies["clients-manifest.json"] = json.dumps({
            "sourceCommit": sha, "track": self.track, "version": version,
            "builtPlatforms": ["macos", "windows", "linux", "android"], "files": files,
        }).encode()
        sums = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(bodies.items()))
        bodies["SHA256SUMS"] = sums.encode()
        assets = []
        for name, body in bodies.items():
            asset_id = 30000 + len(self.assets) + 1
            self.assets[asset_id] = body
            assets.append({"id": asset_id, "name": name, "size": len(body),
                           "digest": f"sha256:{hashlib.sha256(body).hexdigest()}"})
        self.releases[f"clients-{self.track}-{sha[:7]}"] = {
            "prerelease": True, "draft": False, "target_commitish": sha, "assets": assets}

    def dispatch(self, workflow: str, inputs: dict) -> int:
        self.dispatches.append((workflow, inputs))
        if workflow in self.fail_dispatch:
            raise OSError(f"dispatch of {workflow} refused")
        sha = inputs.get("sha") or inputs.get("ref")
        titles = {
            "wheel-release.yml": f"wheel-release {self.track} {sha} dry_run={inputs.get('dry_run')}",
            "package-clients.yml": f"package-clients {self.track} {sha} platforms={inputs.get('platforms')} "
                                   f"signing={inputs.get('signing')}",
            "testflight.yml": "testflight",
        }
        run = self.run(workflow, titles[workflow], self.conclusions[workflow])
        run["_inputs"] = inputs
        self.complete(workflow, inputs, run)
        return run["id"]

    def rerun(self, run_id: int) -> None:
        self.reruns.append(run_id)
        run = self.runs[run_id]
        workflow = run["path"].rsplit("/", 1)[-1]
        run.update(run_attempt=run["run_attempt"] + 1, conclusion=self.conclusions[workflow])
        self.complete(workflow, run["_inputs"], run)

    def gh(self, *argv: str) -> str:
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        if endpoint.endswith("/dispatches"):
            assert argv[argv.index("-F") + 1] == "return_run_details=true"
            inputs = {}
            for arg in argv:
                if arg.startswith("inputs["):
                    key, value = arg[len("inputs["):].split("]=", 1)
                    inputs[key] = value
            workflow = endpoint.split("/workflows/")[1].split("/")[0]
            return json.dumps({"workflow_run_id": self.dispatch(workflow, inputs)})
        if endpoint.endswith("/rerun-failed-jobs"):
            self.rerun(int(endpoint.split("/runs/")[1].split("/")[0]))
            return ""
        if endpoint.endswith("/artifacts"):
            run_id = int(endpoint.split("/runs/")[1].split("/")[0])
            rows = self.artifacts.get(run_id, [])
            names = [arg.split("=", 1)[1] for arg in argv if arg.startswith("name=")]
            if names:
                rows = [row for row in rows if row["name"] == names[0]]
            return json.dumps({"artifacts": rows})
        if "/actions/runs/" in endpoint:
            run = {key: value for key, value in self.runs[int(endpoint.rsplit("/", 1)[-1])].items()
                   if not key.startswith("_")}
            return json.dumps(run)
        if "/releases/tags/" in endpoint:
            return json.dumps(self.releases[endpoint.rsplit("/", 1)[-1]])
        raise AssertionError(f"unexpected gh call: {argv}")

    def gh_bytes(self, *argv: str) -> bytes:
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        if "/releases/assets/" in endpoint:
            return self.assets[int(endpoint.rsplit("/", 1)[-1])]
        assert endpoint.endswith("/zip"), argv
        return self.blobs[int(endpoint.split("/artifacts/")[1].split("/")[0])]

    def public_manifest(self, url: str) -> bytes:
        if url not in self.public:
            raise FileNotFoundError(url)
        return self.public[url]
