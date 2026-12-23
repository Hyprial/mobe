"""The daily internal publisher, executed the way its workflow executes it.

Decision record (KP-256 step 2, first real run 2026-12-07): the run was green,
its publish step ended after 0.2 s with no output, and wheel-release was never
dispatched. ``scripts/ci/internal_publish.py`` defined ``main`` and never called
it, and ``internal-publish.yml`` runs the file: a file that only defines
functions exits 0. The 68 tests beside it import the module and call ``main()``
themselves, so every one of them stayed green with no entry point.

So this file starts a process with the command read from the workflow's own
``run:`` step and judges what that process did. Nothing of the publisher is
imported here, and a change of the command in the workflow moves this test.

The seams of that process are stand-ins. None is a switch of the product script,
which takes no argument and reads no public base from the environment on purpose:

* ``gh`` is a recorder first on ``PATH``, answering by endpoint content.
* the track is read by real ``git`` from ``origin``, an isolated local-only
  bare remote (the ``repo`` fixture of ``test_release_tracks.py``). The process
  runs in a private clone of that remote, so ``origin`` is local by
  construction. It is never the real worktree: there ``origin`` is the real
  remote and no environment setting replaces it. The publisher's directory is
  copied in from the working tree, so the file under test is the one on disk,
  committed or not.
* the public manifest is read from a loopback HTTP server. The script copies
  ``r2_upload.PUBLIC_BASE`` at import and offers no override, so a
  ``sitecustomize`` on the child's ``PYTHONPATH`` loads the real ``r2_upload``
  and changes that one name before the script imports it. ``NoRedirect``,
  ``public_request`` and everything else are the repository's own code. Without
  it the child would read the public network, which no test may do.

The interpreter is found through ``PATH``, never through ``HOME`` or the layout
of a uv-managed directory: the directory of the interpreter running this test
comes right after ``gh``, so the child runs on the same Python the suite runs
on, and ``UV_PYTHON_DOWNLOADS=never`` turns "not found" into a failure instead
of a download. A missing interpreter fails the test; nothing here skips.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from tests.tooling.release.publish.test_internal_publish import PLATFORMS, REPO, VERSION, manifest_bytes
from tests.tooling.release.track.test_release_tracks import ROOT, SCRIPTS, remote, repo as repo

WORKFLOW = ROOT / ".github/workflows/internal-publish.yml"
SCRIPT = SCRIPTS / "internal_publish.py"
SCRIPT_PATH = SCRIPT.relative_to(ROOT).as_posix()
TOKEN = "stand-in-not-a-secret"
OTHER_STAMP = "0" * 7
RUN_BASE = 500

SITECUSTOMIZE = '''\
"""Test only: point r2_upload.PUBLIC_BASE of this interpreter at a loopback stand-in."""
import importlib.abc
import importlib.util
import os
import sys


class PublicBase(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "r2_upload":
            return None
        for entry in sys.path:
            candidate = os.path.join(entry or ".", "r2_upload.py")
            if os.path.isfile(candidate):
                return importlib.util.spec_from_file_location(fullname, candidate, loader=self)
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        real = importlib.util.spec_from_file_location("r2_upload", module.__spec__.origin)
        loaded = importlib.util.module_from_spec(real)
        real.loader.exec_module(loaded)
        module.__dict__.update(loaded.__dict__)
        module.PUBLIC_BASE = os.environ["PUBLISH_ENTRY_PUBLIC_BASE"]


sys.meta_path.insert(0, PublicBase())
'''

GH = '''\
#!@PYTHON@
"""Test only: the gh seam. Every call is recorded; answers come from the endpoint."""
import hashlib
import io
import json
import os
import sys
import zipfile

argv = sys.argv[1:]
assert argv[:1] == ["api"], argv
endpoint = next(argument for argument in argv if argument.startswith("repos/"))
repository = os.environ["GITHUB_REPOSITORY"]
with open(os.environ["PUBLISH_ENTRY_GH_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\\n")
with open(os.environ["PUBLISH_ENTRY_RUNS"]) as stream:
    runs = [json.loads(line) for line in stream if line]


def answer(value):
    print(json.dumps(value))


if endpoint.endswith("/dispatches"):
    fields = dict(argument.split("=", 1) for argument in argv if argument.startswith("inputs["))
    dry = fields["inputs[dry_run]"] == "true"
    sha = fields["inputs[sha]"]
    run = {
        "id": int(os.environ["PUBLISH_ENTRY_RUN_BASE"]) + (1 if dry else 2), "path": ".github/workflows/wheel-release.yml",
        "head_branch": "dev", "head_sha": "d" * 40, "event": "workflow_dispatch",
        "head_repository": {"full_name": repository}, "status": "completed", "conclusion": "success", "run_attempt": 1,
        "display_title": "wheel-release internal {} dry_run={}".format(sha, str(dry).lower()),
    }
    with open(os.environ["PUBLISH_ENTRY_RUNS"], "a") as stream:
        stream.write(json.dumps(run) + "\\n")
    answer({"workflow_run_id": run["id"]})
elif endpoint.endswith("/artifacts"):
    run_id = int(endpoint.split("/runs/")[1].split("/")[0])
    sha = next(run for run in runs if run["id"] == run_id)["display_title"].split()[2]
    answer({"artifacts": [{"id": run_id + 100, "name": "mobe-wheels-internal-{}-1".format(sha), "expired": False}]})
elif endpoint.endswith("/zip"):
    artifact_id = int(endpoint.split("/artifacts/")[1].split("/")[0])
    sha = next(run for run in runs if run["id"] + 100 == artifact_id)["display_title"].split()[2]
    lines = "".join(
        "{}  {}-{}+g{}-cp312-abi3-{}.whl\\n".format(
            hashlib.sha256("{}:{}".format(sha, platform).encode()).hexdigest(),
            os.environ["PUBLISH_ENTRY_PACKAGE"], os.environ["PUBLISH_ENTRY_VERSION"], sha[:7], platform)
        for platform in json.loads(os.environ["PUBLISH_ENTRY_PLATFORMS"]))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("SHA256SUMS", lines)
    sys.stdout.buffer.write(archive.getvalue())
else:
    run_id = int(endpoint.rsplit("/", 1)[-1])
    unseen = os.environ.get("PUBLISH_ENTRY_UNSEEN_FILE")
    if unseen and run_id == int(os.environ["PUBLISH_ENTRY_RUN_BASE"]) + 2:
        with open(unseen, "r+") as stream:
            left = int(stream.read() or "0")
            stream.seek(0)
            stream.write(str(max(0, left - 1)))
        if left > 0:
            sys.stderr.write("gh: Not Found (HTTP 404)\\n")
            sys.exit(1)
    answer(next(run for run in runs if run["id"] == run_id))
'''


def workflow_command() -> list[str]:
    """The command of the workflow's ``run:`` step that runs the publisher, as argv."""

    flow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    run, = [step["run"] for step in flow["jobs"]["publish"]["steps"] if "run" in step]
    line, = [line for line in run.splitlines() if line.split()[-1:] == [SCRIPT_PATH]]
    return line.split()


class Manifest(BaseHTTPRequestHandler):
    """Loopback stand-in for the public ``wheel/internal/SHA256SUMS(.v2)``."""

    body: bytes | dict[str, bytes | int] | None = None
    paths: list[str] = []

    def do_GET(self):
        type(self).paths.append(self.path)
        configured = type(self).body
        if isinstance(configured, dict):
            entry = configured.get(self.path, 404)
            if isinstance(entry, int):
                self.send_response(entry)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            payload = entry
        elif configured is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        else:
            payload = configured
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


@pytest.fixture
def publisher(repo, tmp_path):
    """Run the workflow command in a private clone of the isolated remote, against stand-ins.

    ``publisher(published)`` serves ``published`` as the public manifest (``None``
    answers 404) and returns ``(completed, calls, output)``: the process, every
    ``gh api`` argument list it made, and the ``GITHUB_OUTPUT`` path.
    ``unseen`` is how many readings of the publish run answer
    ``gh: Not Found (HTTP 404)`` before the run appears; 0 asks gh for nothing
    of the kind and leaves the child's environment as it was.
    """

    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(checkout)], check=True, capture_output=True)
    shutil.copytree(SCRIPTS, checkout / SCRIPT_PATH.rsplit("/", 1)[0], ignore=shutil.ignore_patterns("__pycache__"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(GH.replace("@PYTHON@", sys.executable), encoding="utf-8")
    gh.chmod(0o755)
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    gh_log, runs, output = tmp_path / "gh.log", tmp_path / "runs.jsonl", tmp_path / "output"
    unseen_left = tmp_path / "unseen"
    uv = shutil.which("uv")
    assert uv is not None, "uv is required to run the workflow's command"

    def environment(port: int, unseen: int = 0) -> dict[str, str]:
        """The whole environment of the child: a fixed dictionary, nothing inherited but the suite's HOME."""

        fixed = {
            "HOME": os.environ["HOME"],
            "PATH": f"{bin_dir}:{Path(sys.executable).parent}:{Path(uv).parent}:{os.defpath}",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
            "GITHUB_REPOSITORY": REPO, "GH_TOKEN": TOKEN,
            "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            "PYTHONPATH": str(site), "PYTHONDONTWRITEBYTECODE": "1", "UV_PYTHON_DOWNLOADS": "never",
            "PUBLISH_ENTRY_PUBLIC_BASE": f"http://127.0.0.1:{port}",
            "PUBLISH_ENTRY_GH_LOG": str(gh_log), "PUBLISH_ENTRY_RUNS": str(runs),
            "PUBLISH_ENTRY_RUN_BASE": str(RUN_BASE), "PUBLISH_ENTRY_PACKAGE": "mobe", "PUBLISH_ENTRY_VERSION": VERSION,
            "PUBLISH_ENTRY_PLATFORMS": json.dumps(PLATFORMS),
        }
        if unseen:
            fixed["PUBLISH_ENTRY_UNSEEN_FILE"] = str(unseen_left)
        return fixed

    def publish(published: bytes | None, unseen: int = 0):
        uv_python = subprocess.run(
            ["uv", "python", "find", "3.12", "--no-project"], cwd=checkout, env=environment(0),
            text=True, capture_output=True, timeout=120,
        )
        if uv_python.returncode != 0:
            pytest.fail(
                "this test needs the Python 3.12 the suite runs on to be found through PATH; uv said: "
                f"{uv_python.stderr.strip() or uv_python.stdout.strip()}"
            )
        Manifest.body = published
        Manifest.paths = []
        for path in (gh_log, runs, output):
            path.unlink(missing_ok=True)
        gh_log.touch()
        runs.touch()
        unseen_left.write_text(str(unseen), encoding="utf-8")
        server = HTTPServer(("127.0.0.1", 0), Manifest)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            completed = subprocess.run(
                workflow_command(), cwd=checkout, env=environment(server.server_port, unseen),
                text=True, capture_output=True, timeout=180,
            )
        finally:
            server.shutdown()
            server.server_close()
        return completed, [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines()], output

    return publish


def run_readings(calls: list[list[str]], run_id: int) -> list[list[str]]:
    """The recorded ``gh api`` calls that read the run ``run_id``."""

    return [
        call for call in calls
        if next(argument for argument in call if argument.startswith("repos/")) == f"repos/{REPO}/actions/runs/{run_id}"
    ]


def dispatches(calls: list[list[str]]) -> list[dict[str, str]]:
    """The input fields of every recorded ``gh api`` call that reached the dispatches endpoint."""

    found = []
    for call in calls:
        endpoint = next(argument for argument in call if argument.startswith("repos/"))
        if endpoint.endswith("/dispatches"):
            found.append(dict(word.split("=", 1) for word in call if word.startswith("inputs[")))
    return found


def test_the_workflow_command_ends_with_the_publisher_file():
    command = workflow_command()
    assert command[:1] == ["uv"] and command[-2:] == ["python", SCRIPT_PATH]


def test_a_current_manifest_makes_the_process_print_no_publish_and_exit_zero(publisher, repo):
    sha = remote(repo, "internal")
    completed, calls, output = publisher(manifest_bytes(sha))
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [f"NO-PUBLISH: internal wheels already at {sha}"]
    assert calls == [] and not output.exists()
    assert Manifest.paths == ["/wheel/internal/SHA256SUMS.v2"]


def test_a_manifest_of_another_sha_makes_the_process_stage_and_publish(publisher, repo):
    sha = remote(repo, "internal")
    assert sha[:7] != OTHER_STAMP
    completed, calls, output = publisher(manifest_bytes(sha, seventh=OTHER_STAMP))
    assert completed.returncode == 0, completed.stderr
    assert "NO-PUBLISH" not in completed.stdout
    sent = dispatches(calls)
    assert [(call["inputs[dry_run]"], call["inputs[sha]"], call["inputs[track]"]) for call in sent] == [
        ("true", sha, "internal"), ("false", sha, "internal"),
    ]
    assert f"dispatched wheel-release.yml dry_run=true for {sha} as run {RUN_BASE + 1}" in completed.stdout
    assert output.read_text(encoding="utf-8") == f"published={sha}\n"


def test_an_absent_manifest_makes_the_process_stage_and_publish(publisher, repo):
    """404 means nothing is published yet: the only read error that leads to a publication."""

    sha = remote(repo, "internal")
    completed, calls, output = publisher(None)
    assert completed.returncode == 0, completed.stderr
    assert Manifest.paths == ["/wheel/internal/SHA256SUMS.v2", "/wheel/internal/SHA256SUMS"]
    assert [call["inputs[sha]"] for call in dispatches(calls)] == [sha, sha]
    assert output.read_text(encoding="utf-8") == f"published={sha}\n"


def test_split_v2_with_held_windows_legacy_publishes_next_internal_commit(publisher, repo):
    sha = remote(repo, "internal")
    v2 = manifest_bytes(sha, seventh=OTHER_STAMP)
    legacy = v2.replace(
        f"mobe-{VERSION}+g{OTHER_STAMP}-cp312-abi3-win_amd64.whl".encode(),
        b"mobe-0.5.5.7-cp312-abi3-win_amd64.whl",
    )
    completed, calls, output = publisher({
        "/wheel/internal/SHA256SUMS.v2": v2,
        "/wheel/internal/SHA256SUMS": legacy,
    })
    assert completed.returncode == 0, completed.stderr
    assert Manifest.paths == ["/wheel/internal/SHA256SUMS.v2"]
    assert [call["inputs[sha]"] for call in dispatches(calls)] == [sha, sha]
    assert output.read_text(encoding="utf-8") == f"published={sha}\n"


def test_a_publish_run_that_is_not_visible_yet_is_waited_for_and_the_process_exits_zero(publisher, repo):
    """KP-256 live test 2 (2026-12-08): the first reading of the publish run answered 404.

    gh printed ``gh: Not Found (HTTP 404)`` and exited 1 in the second the run
    was dispatched; the publisher failed with a traceback and wrote no
    ``published=``, while the run succeeded a minute later. Here gh answers
    the same for the first reading of the publish run and reads the run from
    the second on. The stage is not touched: its first reading answered the
    run in the live run too.
    """

    sha = remote(repo, "internal")
    publish_run = RUN_BASE + 2
    completed, calls, output = publisher(None, unseen=1)
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr.splitlines() == ["gh: Not Found (HTTP 404)"], "the line gh printed stays in the log"
    assert "Traceback" not in completed.stderr
    assert f"dispatched wheel-release.yml dry_run=false for {sha} as run {publish_run}" in completed.stdout
    assert [call["inputs[sha]"] for call in dispatches(calls)] == [sha, sha]
    assert len(run_readings(calls, RUN_BASE + 1)) == 1, "the stage run was visible at its first reading"
    assert len(run_readings(calls, publish_run)) == 2, "one reading answered 404, the next one read the run"
    assert output.read_text(encoding="utf-8") == f"published={sha}\n"
