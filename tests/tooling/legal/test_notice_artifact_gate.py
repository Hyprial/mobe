"""The artifact gate reads the shipped bytes, not the repository's good intentions.

A wheel must carry ``packaging/legal/wheel`` inside its ``*.dist-info/licenses``
directory; a desktop staging ``licenses/`` directory must equal
``packaging/legal/dmg`` byte for byte, in both directions.  Every Go module in
the wheel's sidecar binary needs a shipped notice.  These tests build tiny
wheels and staging directories locally; no release workflow is involved, and
the Go binary is only its build-information bytes.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest
import yaml

from tests.tooling.legal.notice_fixtures import INFO_END, INFO_START, REPO, framed_binary, go_binary
import verify_third_party_notices as gate

COBRA = "dep\tgithub.com/spf13/cobra\tv1.8.0\th1:aaa="
BINARY = "mobe/_bin/mobe-tailcat"


def build_wheel(
    tmp_path: Path, legal_root: Path, *, tamper: bool = False, binary: bytes | None = go_binary(COBRA),
    crlf: bool = False,
) -> Path:
    wheel = tmp_path / "mobe-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("mobe/__init__.py", "")
        if binary is not None:
            archive.writestr(BINARY, binary)
        for path in sorted((legal_root / "wheel").rglob("*")):
            if path.is_file():
                relative = path.relative_to(legal_root / "wheel").as_posix()
                data = path.read_bytes()
                if tamper and relative.endswith("LICENSE"):
                    data = b"tampered\n"
                if crlf:
                    data = data.replace(b"\n", b"\r\n")
                archive.writestr(f"mobe-0.1.0.dist-info/licenses/packaging/legal/wheel/{relative}", data)
    return wheel


def test_wheel_with_matching_licenses_passes(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root)
    assert gate.verify_wheel(wheel, legal_root) == []


def test_wheel_without_licenses_is_red(tmp_path: Path, legal_root: Path) -> None:
    wheel = tmp_path / "mobe-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("mobe/__init__.py", "")
    errors = gate.verify_wheel(wheel, legal_root)
    assert any("licenses" in error for error in errors)


def test_wheel_with_tampered_notice_is_red(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root, tamper=True)
    assert gate.verify_wheel(wheel, legal_root) != []


def test_staging_dir_must_equal_the_dmg_tree(tmp_path: Path, legal_root: Path) -> None:
    staging = tmp_path / "staging/licenses"
    shutil.copytree(legal_root / "dmg", staging)
    assert gate.verify_staging(staging, legal_root, "dmg") == []
    (staging / "third-party/cargo/tauri/LICENSE").unlink()
    assert gate.verify_staging(staging, legal_root, "dmg") != []


def test_staging_dir_rejects_extra_files(tmp_path: Path, legal_root: Path) -> None:
    staging = tmp_path / "staging/licenses"
    shutil.copytree(legal_root / "dmg", staging)
    (staging / "unexpected.txt").write_text("extra\n")
    assert gate.verify_staging(staging, legal_root, "dmg") != []


def test_every_linked_module_with_a_notice_passes(tmp_path: Path, legal_root: Path) -> None:
    assert gate.verify_sidecar_notices(build_wheel(tmp_path, legal_root)) == []


@pytest.mark.parametrize("line", ["dep\texample.test/extra\tv1.0.0\th1:b=", "dep\tgithub.com/spf13/cobra\tv1.9.0\th1:b="])
def test_a_linked_module_without_a_notice_is_named(tmp_path: Path, legal_root: Path, line: str) -> None:
    wheel = build_wheel(tmp_path, legal_root, binary=go_binary(COBRA, line))
    _, name, version, _ = line.split("\t")
    assert gate.verify_sidecar_notices(wheel) == [
        f"{wheel.name}: {BINARY}: Go module {name} {version} has no notice entry"
    ]


def test_a_replaced_module_is_checked_as_its_replacement(tmp_path: Path, legal_root: Path) -> None:
    binary = go_binary("dep\texample.test/original\tv1.0.0", "=>\tgithub.com/spf13/cobra\tv1.8.0\th1:a=")
    assert gate.go_modules(binary) == [("github.com/spf13/cobra", "v1.8.0")]
    assert gate.verify_sidecar_notices(build_wheel(tmp_path, legal_root, binary=binary)) == []


def test_a_notice_without_its_text_does_not_count(tmp_path: Path, legal_root: Path) -> None:
    (legal_root / "wheel/third-party/go/github.com__spf13__cobra/LICENSE").write_text("")
    errors = gate.verify_sidecar_notices(build_wheel(tmp_path, legal_root))
    assert any("github.com/spf13/cobra v1.8.0 has no notice entry" in error for error in errors)


def test_a_wheel_without_the_binary_is_red(tmp_path: Path, legal_root: Path) -> None:
    errors = gate.verify_sidecar_notices(build_wheel(tmp_path, legal_root, binary=None))
    assert any("no mobe-tailcat binary" in error for error in errors)


@pytest.mark.parametrize("binary", [b"not a Go binary", b"\xff Go buildinf:" + b"\0" * 40])
def test_a_binary_without_a_module_list_is_red(tmp_path: Path, legal_root: Path, binary: bytes) -> None:
    errors = gate.verify_sidecar_notices(build_wheel(tmp_path, legal_root, binary=binary))
    assert any("no readable Go module list" in error for error in errors)


def test_the_command_checks_the_binary_too(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root, binary=None)
    assert gate.main(["--wheel", str(wheel), "--legal-root", str(legal_root)]) == 1


@pytest.mark.parametrize(
    ("workflow", "job", "command"),
    [
        ("wheel-build.yml", "build", "verify_third_party_notices.py"),
        ("windows-smoke.yml", "build-wheel", "check_third_party_notices.py --go-modules"),
    ],
)
def test_pull_requests_run_the_notice_checks(workflow: str, job: str, command: str) -> None:
    flow = yaml.safe_load((REPO / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    step, = (step for step in flow["jobs"][job]["steps"] if command in step.get("run", ""))
    assert "if" not in step


def git(root: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", *identity, *arguments], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


def release_step(source: Path, runner: Path, sha: str) -> subprocess.CompletedProcess[str]:
    flow = yaml.safe_load((REPO / ".github/workflows/wheel-release.yml").read_text(encoding="utf-8"))
    script, = (
        step["run"] for step in flow["jobs"]["stage"]["steps"]
        if step.get("name") == "Check third-party notices ship inside every wheel"
    )
    uv = 'uv() { [[ "$*" == "run --no-project --python 3.12 python "* ]] || return 2; shift 5; "$TEST_PYTHON" "$@"; }\n'
    shutil.rmtree(runner / "released-source", ignore_errors=True)
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", uv + script],
        cwd=source, capture_output=True, text=True, timeout=60,
        env=dict(os.environ, RUNNER_TEMP=str(runner), SOURCE_SHA=sha, TEST_PYTHON=sys.executable),
    )


@pytest.fixture()
def release(tmp_path: Path, legal_root: Path) -> tuple[Path, Path, str, str]:
    """An old commit, a newer one that added a notice text, and a dispatch ref.

    The staged wheel was built from the old commit.  The checked out commit, as
    ``stage`` has the dispatch ref, carries a verifier that only fails, so a
    step that ran it would be noticed.
    """

    source = tmp_path / "source"
    script = source / "scripts/verify/verify_third_party_notices.py"
    script.parent.mkdir(parents=True)
    git(source, "init", "-q")
    shutil.copy(REPO / "scripts/verify/verify_third_party_notices.py", script)
    shutil.copytree(legal_root, source / "packaging/legal")
    old = commit(source, "old")
    runner = tmp_path / "runner"
    (runner / "wheels").mkdir(parents=True)
    build_wheel(runner / "wheels", source / "packaging/legal")
    added = source / "packaging/legal/wheel/third-party/go/example.test__added/LICENSE"
    added.parent.mkdir(parents=True)
    added.write_text("added text\n")
    newer = commit(source, "newer")
    script.write_text('raise SystemExit("the dispatch ref verifier ran")\n')
    commit(source, "dispatch ref")
    return source, runner, old, newer


def test_the_release_step_judges_a_wheel_by_its_own_commit(release) -> None:
    source, runner, old, _ = release
    result = release_step(source, runner, old)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_release_step_fails_a_wheel_lacking_a_text_of_its_commit(release) -> None:
    source, runner, _, newer = release
    result = release_step(source, runner, newer)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "missing third-party/go/example.test__added/LICENSE" in result.stdout


def test_the_release_step_fails_without_the_commit(release) -> None:
    source, runner, _, _ = release
    assert release_step(source, runner, "0" * 40).returncode != 0


def test_the_release_step_fails_a_commit_without_the_script(release) -> None:
    source, runner, old, _ = release
    script = source / "scripts/verify/verify_third_party_notices.py"
    script.unlink()
    without = commit(source, "no script")
    shutil.copy(REPO / "scripts/verify/verify_third_party_notices.py", script)
    commit(source, "script again")
    assert release_step(source, runner, without).returncode != 0


def test_a_wheel_built_from_a_crlf_checkout_is_read(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root, crlf=True)
    assert gate.verify_sidecar_notices(wheel) == []


def cut_after(binary: bytes, marker: bytes) -> bytes:
    return binary[: binary.index(marker) + len(marker) + 16]


UNLICENSED = "dep\texample.test/unlicensed\tv1.0.0\th1:bbb="
PATH_LINE = b"path\texample.test/sidecar\n"
COBRA_LINE = COBRA.encode() + b"\n"
BROKEN = {
    "cut before an unlicensed module": cut_after(go_binary(COBRA, UNLICENSED), b"h1:aaa=\n"),
    "cut before a replacement": cut_after(
        go_binary("dep\tgithub.com/spf13/cobra\tv1.8.0", "=>\texample.test/fork\tv1.8.0\th1:c="), b"v1.8.0\n"
    ),
    "length beyond the data": framed_binary(INFO_START + PATH_LINE + COBRA_LINE + INFO_END, declared=4000),
    "uvarint overflow": framed_binary(INFO_START + COBRA_LINE + INFO_END, declared=1 << 70),
    "no start marker": framed_binary(b"s" * 16 + PATH_LINE + COBRA_LINE + INFO_END),
    "no end marker": framed_binary(INFO_START + PATH_LINE + COBRA_LINE + b"e" * 16),
    "partial line": framed_binary(INFO_START + COBRA_LINE + b"dep\texample.test/cut\tv1.0.0\th1:cut" + INFO_END),
    "unknown line": go_binary(COBRA, "vendor\texample.test/x\tv1.0.0"),
    "dep without a version": go_binary(COBRA, "dep\texample.test/x"),
    "replacement without a sum column": go_binary(COBRA, "=>\texample.test/x\tv1.0.0"),
    "replacement of nothing": go_binary("=>\texample.test/x\tv1.0.0\th1:a=", COBRA),
}


@pytest.mark.parametrize("kind", sorted(BROKEN))
def test_a_broken_module_list_is_red(tmp_path: Path, legal_root: Path, kind: str) -> None:
    assert gate.go_modules(BROKEN[kind]) == []
    errors = gate.verify_sidecar_notices(build_wheel(tmp_path, legal_root, binary=BROKEN[kind]))
    assert any("no readable Go module list" in error for error in errors)


def test_the_lines_of_a_real_build_are_read(tmp_path: Path, legal_root: Path) -> None:
    binary = go_binary("mod\texample.test/sidecar\t(devel)\t", COBRA, "build\t-ldflags=\"-s -w\"")
    assert gate.go_modules(binary) == [("github.com/spf13/cobra", "v1.8.0")]


@pytest.mark.parametrize("magic", [b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"])
def test_a_fat_macho_binary_is_refused(tmp_path: Path, legal_root: Path, magic: bytes) -> None:
    wheel = build_wheel(tmp_path, legal_root, binary=magic + go_binary(COBRA))
    assert gate.verify_sidecar_notices(wheel) == [
        f"{wheel.name}: {BINARY} is a universal (fat) Mach-O binary, which is not supported"
    ]


TRIGGERS = {
    "wheel-build.yml": {
        "sidecar/mobe-tailcat/go.mod", "sidecar/mobe-tailcat/go.sum",
        "scripts/ci/third_party_notices.py", "scripts/ci/third_party_collectors.py",
        "scripts/verify/verify_third_party_notices.py",
    },
    "windows-smoke.yml": {
        "sidecar/**", "packaging/**", "scripts/verify/verify_third_party_notices.py",
        "scripts/ci/check_third_party_notices.py", "scripts/ci/third_party_notices.py",
        "scripts/ci/third_party_collectors.py",
    },
}


@pytest.mark.parametrize("workflow", sorted(TRIGGERS))
def test_a_change_to_the_notices_triggers_the_workflow(workflow: str) -> None:
    flow = yaml.safe_load((REPO / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    assert TRIGGERS[workflow] <= set(flow[True]["pull_request"]["paths"])


@pytest.mark.parametrize(("workflow", "job"), [("wheel-build.yml", "build"), ("windows-smoke.yml", "build-wheel")])
def test_the_wheel_is_built_from_an_lf_checkout(workflow: str, job: str) -> None:
    flow = yaml.safe_load((REPO / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    steps = flow["jobs"][job]["steps"]
    lf, = (i for i, step in enumerate(steps) if "git config --global core.autocrlf false" in step.get("run", ""))
    checkout, = (i for i, step in enumerate(steps) if "actions/checkout@" in step.get("uses", ""))
    assert lf < checkout
