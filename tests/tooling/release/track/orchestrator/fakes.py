"""Offline GitHub Actions and public bucket fixtures for the track release tests."""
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
MACOS_FORMAL = {
    "mode": "formal", "method": "developer-id", "teamId": "X477ZWLC8H", "notarized": True, "stapled": True,
    "distributable": "yes", "notarySubmissions": [
        {"label": "app", "id": "app-notary-id", "status": "Accepted"},
        {"label": "dmg", "id": "dmg-notary-id", "status": "Accepted"},
    ],
}
MACOS_CANDIDATE = {"mode": "candidate", "method": "ad-hoc", "distributable": False}
UNSIGNED = {"mode": "candidate", "method": "none", "distributable": False}
ANDROID_SIGNED = {
    "mode": "candidate", "method": "persistent-keystore", "certSha256": "c" * 64, "distributable": False,
}


def wheel_sums(sha: str) -> bytes:
    return WHEEL_SUMS.replace(b"{sha7}", sha[:7].encode())


def zipped(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return buffer.getvalue()


def seal(bodies: dict[str, bytes]) -> dict[str, bytes]:
    sums = "".join(f"{hashlib.sha256(body).hexdigest()}  {name}\n" for name, body in sorted(bodies.items())
                   if name != "clients-SHA256SUMS")
    return {**bodies, "clients-SHA256SUMS": sums.encode()}


def client_bodies(track, sha, run_id, attempt, *, signing="formal", platforms=("macos", "windows", "linux", "android")):
    version = "0.5.6" if track == "stable" else f"0.5.6+g{sha[:7]}"
    macos_suffix = "aarch64-signed.dmg" if signing == "formal" else "aarch64.dmg"
    windows_suffix = "x64-unsigned-setup.exe" if track == "stable" and signing == "formal" else "x64-setup.exe"
    layout = {
        "macos": ("arm64", {f"mobe_0.5.6_{macos_suffix}": "dmg"},
                  MACOS_FORMAL if signing == "formal" else MACOS_CANDIDATE),
        "windows": ("x86_64", {f"mobe_0.5.6_{windows_suffix}": "nsis-installer"}, UNSIGNED),
        "linux": ("x86_64", {"mobe_0.5.6_amd64.AppImage": "appimage", "mobe_0.5.6_amd64.deb": "deb"}, UNSIGNED),
        "android": ("arm64", {"mobe-mobile-arm64-v8a.apk": "apk"}, ANDROID_SIGNED),
    }
    identity = {"sourceCommit": sha, "track": track, "version": version}
    bodies, files, records, modes = {}, [], {}, {}
    for platform in platforms:
        arch, installers, mode = layout[platform]
        name = f"manifest-{platform}-{arch}.json"
        artifacts, combined = [], []
        for filename, kind in installers.items():
            body = f"{platform} {filename} of {sha}".encode()
            bodies[filename] = body
            file = {"filename": filename, "kind": kind, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
            artifacts.append(file)
            combined.append({**file, "platform": platform, "arch": arch, "signing": mode})
        bodies[name] = json.dumps({**identity, "platform": platform, "arch": arch,
                                   "signing": mode, "artifacts": artifacts}).encode()
        records[platform] = {"arch": arch, "signing": mode, "manifestFile": name, "artifacts": combined}
        modes[platform] = mode
        files.extend(combined)
    formal = [platform for platform, mode in modes.items() if mode["mode"] == "formal"]
    candidate = [platform for platform in platforms if platform not in formal]
    wheel_slugs = {"macos": "darwin-arm64", "windows": "windows-amd64", "linux": "linux-amd64"}
    wheels = [{**identity, "slug": wheel_slugs[platform]} for platform in platforms
              if platform in wheel_slugs and (platform != "macos" or signing == "candidate")]
    bodies["clients-manifest.json"] = json.dumps({
        **identity, "shortCommit": sha[:7], "runId": run_id, "runAttempt": attempt, "expectedVersion": version,
        "requestedPlatforms": list(platforms), "builtPlatforms": list(platforms), "files": files,
        "platforms": records, "wheels": wheels,
        "signing": {"mode": signing, "byPlatform": modes, "formalPlatforms": formal, "candidatePlatforms": candidate,
                    "distributable": "yes" if formal and not candidate else False},
    }).encode()
    return seal(bodies)


class Hub:
    def __init__(self, track: str = "internal") -> None:
        self.track = track
        self.runs: dict[int, dict] = {}
        self.attempts: dict[tuple[int, int], dict] = {}
        self.artifacts: dict[int, list[dict]] = {}
        self.blobs: dict[int, bytes] = {}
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
               "event": "workflow_dispatch", "head_repository": {"full_name": REPO, "id": 17},
               "repository": {"full_name": REPO, "id": 17}, "status": "completed",
               "conclusion": conclusion, "run_attempt": attempt, "run_number": 40 + len(self.runs),
               "display_title": title, "head_sha": "d" * 40}
        self.runs[run["id"]] = run
        return run

    def artifact(self, run_id: int, name: str, body: bytes) -> int:
        artifact_id = 90000 + len(self.blobs) + 1
        self.blobs[artifact_id] = body
        self.artifacts.setdefault(run_id, []).append({
            "id": artifact_id, "name": name, "expired": False,
            "workflow_run": {"id": run_id, "head_branch": "dev", "head_sha": "d" * 40,
                             "repository_id": 17, "head_repository_id": 17},
        })
        return artifact_id

    def complete(self, workflow: str, inputs: dict, run: dict) -> None:
        if run["conclusion"] != "success":
            return
        sha, attempt = inputs.get("sha") or inputs["ref"], run["run_attempt"]
        if workflow == "wheel-release.yml" and inputs["dry_run"] == "true":
            self.artifact(run["id"], f"mobe-wheels-{self.track}-{sha}-{attempt}", zipped({"SHA256SUMS": wheel_sums(sha)}))
        elif workflow == "wheel-release.yml" and self.after_publish is not None:
            self.after_publish(inputs)
        elif workflow == "package-clients.yml":
            bodies = client_bodies(self.track, sha, run["id"], attempt)
            self.artifact(run["id"], f"mobe-clients-{self.track}-{sha[:7]}-{attempt}", zipped(bodies))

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
        self.attempts[(run_id, run["run_attempt"])] = run.copy()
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
            return json.dumps({"artifacts": rows, "total_count": len(rows)})
        if "/actions/runs/" in endpoint:
            run_id, _, attempt = endpoint.split("/actions/runs/")[1].partition("/attempts/")
            run = self.runs[int(run_id)]
            if attempt:
                key = (int(run_id), int(attempt))
                if key in self.attempts:
                    run = self.attempts[key]
                else:
                    assert run["run_attempt"] == int(attempt), argv
            return json.dumps({key: value for key, value in run.items() if not key.startswith("_")})
        raise AssertionError(f"unexpected gh call: {argv}")

    def gh_bytes(self, *argv: str) -> bytes:
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        assert endpoint.endswith("/zip"), argv
        return self.blobs[int(endpoint.split("/artifacts/")[1].split("/")[0])]

    def public_manifest(self, url: str) -> bytes:
        if url not in self.public:
            raise FileNotFoundError(url)
        return self.public[url]
