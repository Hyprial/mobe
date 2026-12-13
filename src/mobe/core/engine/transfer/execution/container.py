"""Container worker launch, image setup, persistent sessions and retirement."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Mapping, Sequence

from mobe.kernel import current_uid, ipc_errors

#: Fixed paths INSIDE the worker image (scripts/build/docker/Dockerfile.mobe-worker).
CONTAINER_HOME = "/home/mobe"
CONTAINER_PYTHON = "/opt/mobe/venv/bin/python"
#: The image's persistent claude Agent SDK environment: isolation is
#: inherent inside a container, so no runtime `uv run --isolated` (and no
#: runtime network) is needed -- P0 docker verification lesson #3.
CONTAINER_SDK_PYTHON = "/opt/mobe/sdk-venv/bin/python"
CONTAINER_UV = "uv"  # on the image PATH
CONTAINER_PI_EXTENSION = "/opt/mobe/pi_mobe.ts"
CONTAINER_SDK_WORKER = "/opt/mobe/_agent_sdk_worker.py"
CONTAINER_USER = "mobe"

#: docker label marking every worker container for prune-by-worker.
WORKER_LABEL = "mobe.worker"

#: Environment the container inherits from the daemon BY NAME ONLY.
#: Everything else -- above all host HOME and any *_API_KEY -- stays out,
#: which is what makes the no-fallback mutation criterion provable.
PASSTHROUGH_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)

#: Prefixes every env_delta key must match to enter the container at all
#: (worker/channel/options env is all MOBE_*/HARNESS_*).  Tests assert the
#: three harness clients never hand docker_run_argv a delta outside this
#: set -- an *_API_KEY riding a delta would silently break the
#: no-fallback credential boundary.
CONTAINER_ENV_PREFIXES = ("MOBE_", "HARNESS_")

#: Fixed keys the wrapper itself sets (HOME/USER/LANG) plus the
#: passthrough whitelist -- the full legal key set for any -e flag.
CONTAINER_ENV_FIXED = ("HOME", "USER", "LANG")

SESSION_DIRS: dict[str, str] = {
    "claude": ".claude/projects",
    "codex": ".codex/sessions",
    "pi": ".pi/agent/sessions",
}

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


class ContainerError(RuntimeError):
    """Container-pipeline failure with a stable code for callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def default_image() -> str:
    """The worker image tag for this mobe build (``+`` is illegal in tags)."""

    from mobe import __version__

    return f"mobe-worker:{__version__.replace('+', '-')}"


def _digest(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]


def volume_name(name: str) -> str:
    """The per-worker credential volume (removed when the worker retires)."""

    return f"mobe-xfer-cred-{_digest(name)}"


def worker_home(state_dir: Path, harness: str, name: str) -> Path:
    """The per-worker host home holding session dirs (never credentials)."""

    safe = _SAFE_NAME.sub("-", f"{harness}-{name}")
    return Path(state_dir) / "container-workers" / safe / "home"


def session_mount(harness: str, home: Path) -> tuple[Path, str]:
    """(host dir, container path) of the worker's persistent session state."""

    try:
        relative = SESSION_DIRS[harness]
    except KeyError as error:
        raise ContainerError(
            ipc_errors.TRANSFER_UNSUPPORTED_HARNESS,
            f"{harness} has no container session layout",
        ) from error
    return Path(home) / relative, f"{CONTAINER_HOME}/{relative}"


def docker_run_argv(
    *,
    harness: str,
    name: str,
    image: str,
    inner_argv: Sequence[str],
    env_delta: Mapping[str, str],
    state_dir: Path,
    cwd: str,
    home: Path,
    uid: int,
    gid: int,
    docker: str = "docker",
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Wrap a harness launch command in ``docker run``.

    Mount contract (see module docstring): worktree and daemon state dir at
    their SAME absolute paths (keeps every unix-socket channel working),
    the harness session dir read-write from the worker home and a tmpfs HOME.  Environment enters only through explicit ``-e``
    flags: the worker/channel delta, HOME/USER/LANG, the entrypoint's
    uid/gid, and the proxy whitelist.
    """

    environ = os.environ if environ is None else environ
    session_host, session_container = session_mount(harness, home)
    argv: list[str] = [
        docker,
        "run",
        "-i",
        "--rm",
        "--label",
        f"{WORKER_LABEL}={harness}:{name}",
        "--tmpfs",
        f"{CONTAINER_HOME}:rw,uid={uid},gid={gid}",
        "-v",
        f"{cwd}:{cwd}",
        "-v",
        f"{Path(state_dir)}:{Path(state_dir)}",
        "-v",
        f"{session_host}:{session_container}",
        "-w",
        cwd,
        "-e",
        f"HOME={CONTAINER_HOME}",
        "-e",
        f"USER={CONTAINER_USER}",
        "-e",
        "LANG=C.UTF-8",
        "-e",
        f"MOBE_CONTAINER_UID={uid}",
        "-e",
        f"MOBE_CONTAINER_GID={gid}",
    ]
    for key in PASSTHROUGH_ENV:
        value = environ.get(key)
        if value:
            # Docker copies a bare ``-e KEY`` from the CLI process environment.
            # Never place proxy credentials or API tokens in process argv.
            argv += ["-e", key]
    for key in env_delta:
        argv += ["-e", key]
    argv += [image, *inner_argv]
    return tuple(argv)


#: Image-fixed absolute path prefixes that survive argv[0] rewriting
#: (the claude SDK venv python lives at one).
_IMAGE_PATH_PREFIXES = ("/opt/mobe/",)


def rewrite_inner_argv(
    harness: str, inner_argv: Sequence[str]
) -> tuple[str, ...]:
    """Container-mode argv[0]: the image's binary, never a host path.

    #259 pins ``resolved_command`` to the HOST absolute path (e.g.
    ``/Users/amyws/.local/bin/codex``); that path does not exist inside
    the container, so appending it verbatim lands ENOENT for pi/codex
    (review §A; claude is immune because its argv[0] is already an
    image-fixed constant).  The image pins its own harness binaries on
    PATH -- that pinning is the image's whole purpose -- so argv[0]
    degrades to the bare harness binary name unless it already points
    inside the image.
    """

    if not inner_argv:
        raise ContainerError(ipc_errors.TRANSFER_CONTAINER, "empty inner argv")
    head = inner_argv[0]
    if head.startswith(_IMAGE_PATH_PREFIXES):
        return tuple(inner_argv)
    return (harness, *inner_argv[1:])


def wrap_worker_launch(
    spec: object,
    *,
    inner_argv: Sequence[str],
    env_delta: Mapping[str, str],
    state_dir: Path,
) -> tuple[str, ...]:
    """One seam for the three harness clients: wrap a launch in docker run.

    ``spec`` is a HarnessLaunchSpec (duck-typed here to keep this module
    import-light for the harness clients).  Requires spec.containerized.
    """

    harness = str(getattr(spec, "harness"))
    name = str(getattr(spec, "name"))
    cwd = getattr(spec, "cwd") or "/"
    image = getattr(spec, "container_image") or default_image()
    return docker_run_argv(
        harness=harness,
        name=name,
        image=str(image),
        inner_argv=rewrite_inner_argv(harness, inner_argv),
        env_delta=env_delta,
        state_dir=Path(state_dir),
        cwd=str(cwd),
        home=worker_home(state_dir, harness, name),
        uid=current_uid(),
        gid=os.getgid(),
    )


class DockerRunner:
    """Local docker via dumb subprocesses; tests inject a fake."""

    def __init__(self, docker: str = "docker", timeout: float = 120.0) -> None:
        self.docker = docker
        self.timeout = timeout

    def run(self, argv: Sequence[str], *, timeout: float | None = None) -> None:
        command = [self.docker, *argv]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                timeout=self.timeout if timeout is None else timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise ContainerError(
                ipc_errors.TRANSFER_PREREQUISITE, "docker is not installed on this host"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise ContainerError(
                ipc_errors.TRANSFER_CONTAINER, f"docker {' '.join(argv)} timed out"
            ) from error
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise ContainerError(
                ipc_errors.TRANSFER_CONTAINER,
                f"docker {' '.join(argv)} failed: {detail}",
            )

    def output(self, argv: Sequence[str]) -> str:
        command = [self.docker, *argv]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=self.timeout, check=False
            )
        except FileNotFoundError as error:
            raise ContainerError(
                ipc_errors.TRANSFER_PREREQUISITE, "docker is not installed on this host"
            ) from error
        if result.returncode != 0:
            return ""
        return result.stdout.decode("utf-8", errors="replace")

    def image_present(self, image: str) -> bool:
        command = [self.docker, "image", "inspect", image]
        try:
            result = subprocess.run(
                command, capture_output=True, timeout=self.timeout, check=False
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0


def prepare_worker(
    runner: DockerRunner,
    *,
    image: str,
    name: str,
    image_tar: Path | None = None,
    state_dir: Path,
    harness: str,
) -> None:
    """Load the supplied worker image when needed and prepare session storage."""

    if not runner.image_present(image):
        if image_tar is not None and image_tar.is_file():
            runner.run(["load", "-i", str(image_tar)], timeout=600.0)
        if not runner.image_present(image):
            raise ContainerError(
                ipc_errors.TRANSFER_PREREQUISITE,
                f"worker image {image!r} is not loaded on this host",
            )
    home = worker_home(state_dir, harness, name)
    session_host, _ = session_mount(harness, home)
    session_host.mkdir(parents=True, exist_ok=True)
    os.chmod(Path(home).parent, 0o700)
    os.chmod(home, 0o700)


def prune_worker(
    runner: DockerRunner,
    *,
    harness: str,
    name: str,
    state_dir: Path | None = None,
    keep_volume: bool = False,
) -> list[str]:
    """Best-effort retire: containers by label, the volume, the worker home.

    Returns human-readable leftovers (never raises): cleanup must not mask
    the operation that triggered it, but leftovers are reported loudly.
    """

    problems: list[str] = []
    label = f"{WORKER_LABEL}={harness}:{name}"
    ids = runner.output(["ps", "-aq", "--filter", f"label={label}"]).split()
    for container_id in ids:
        try:
            runner.run(["rm", "-f", container_id])
        except ContainerError as error:
            problems.append(f"container {container_id}: {error}")
    if not keep_volume:
        try:
            runner.run(["volume", "rm", "-f", volume_name(name)])
        except ContainerError as error:
            problems.append(f"volume {volume_name(name)}: {error}")
    if state_dir is not None:
        home = worker_home(state_dir, harness, name).parent
        try:
            shutil.rmtree(home)
        except FileNotFoundError:
            pass
        except OSError as error:
            problems.append(f"worker home {home}: {error}")
    return problems
