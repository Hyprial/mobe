"""Run trusted test commands against one local Git snapshot. See CONTRIBUTING.md."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time


REPO = Path(__file__).resolve().parents[2]
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
TEMP = Path("/tmp").resolve()
CANCELLED = 0


class Blocked(Exception):
    def __init__(self, message, code=125):
        super().__init__(message)
        self.code = code


def cancel(signum, _frame):
    global CANCELLED
    CANCELLED = signum


class Deadline(Exception):
    pass


def expire(_signum, _frame):
    if launching:
        signal.setitimer(signal.ITIMER_REAL, 0.01)
        return
    raise Deadline


launching = False


def unpack_inputs(archive, root, limit):
    if not archive.is_file():
        raise ValueError("ISOLATED_INPUTS must be a regular tar file")
    folder = root / "inputs"
    folder.mkdir(mode=0o700)
    with tarfile.open(archive, "r|*") as stream:
        for item in stream:
            if time.monotonic() >= limit:
                raise TimeoutError("offline input preparation timed out")
            if CANCELLED:
                raise Blocked("cancelled", 128 + CANCELLED)
            if not (item.isdir() or item.isreg()) or item.name.startswith("/") or ".." in Path(item.name).parts:
                raise ValueError("inputs only accept relative directories and regular files")
            stream.extract(item, folder, filter="data")
    return folder


def steps(command, plan):
    if bool(command) == bool(plan):
        raise ValueError("set exactly one of CMD or PLAN")
    rows = [{"name": "command", "argv": shlex.split(command)}]
    if plan:
        obj = json.loads(Path(plan).read_text())
        if not isinstance(obj, dict) or set(obj) != {"steps"}:
            raise ValueError("expected a plan with steps")
        rows = obj["steps"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty or invalid plan")
    seen = set()
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {"name", "argv", "expect"}:
            raise ValueError("invalid step fields")
        name, argv, expect = row.get("name"), row.get("argv"), row.get("expect", 0)
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", name) or name in seen:
            raise ValueError("need unique short step names")
        if not isinstance(argv, list) or not argv or not argv[0] or not all(isinstance(s, str) and "\0" not in s for s in argv):
            raise ValueError("invalid argv")
        if type(expect) is not int or not 0 <= expect < 124:
            raise ValueError("invalid expected exit")
        seen.add(name)
        result.append((name, argv, expect))
    return result


def site_path(key, *, required=False):
    value = os.getenv(key)
    if not value and not required:
        return None
    path = Path(value or "")
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f"{key} must name a trusted absolute executable")
    return path.resolve()


def guard_path():
    return site_path("ISOLATED_GUARD", required=sys.platform == "linux")


def environment(work, inputs):
    env = {
        "PATH": SYSTEM_PATH, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "PIP_NO_INDEX": "1",
        "CARGO_NET_OFFLINE": "true", "npm_config_offline": "true", "GOPROXY": "off",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        "MOBE_NETWORK_ISOLATED": "1", "MOBE_PEER_DISCOVERY": "0", "MOBE_USAGE_DISABLE": "1",
        "MOBE_SERVICE_AUTOINSTALL": "0", "MOBE_DAEMON_AUTOSTART": "0",
        "LC_ALL": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
    }
    if sys.platform == "darwin":
        env["PATH"] = "/opt/homebrew/bin:" + SYSTEM_PATH
    if inputs:
        env["ISOLATED_INPUTS"] = str(inputs)
        env["PATH"] = f"{inputs}/bin:" + env["PATH"]
    for key in ("HOME", "TMPDIR", "MOBE_HOME", "HARNESS_STATE_DIR", "UV_CACHE_DIR", "CARGO_HOME",
                "CARGO_TARGET_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        folder = work / key.lower()
        folder.mkdir(mode=0o700)
        env[key] = str(folder)
    env["MOBE_TEST_TMP_ROOT"] = env["TMP"] = env["TEMP"] = env["TMPDIR"]
    return env


PROFILE = '''(version 1)
(allow default)
(deny network*)
(deny file-read* file-write*)
(allow file-read* file-test-existence (literal "/"))
(allow file-read-metadata file-test-existence (literal "/opt") (path-ancestors (param "WORK")))
(allow file-read* (subpath "/System") (subpath "/usr") (subpath "/bin") (subpath "/sbin")
 (subpath "/opt/homebrew") (subpath "/Library/Apple") (subpath "/private/var/db/dyld")
 (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random") (subpath (param "INPUTS")))
(allow file-read* file-write* (subpath (param "WORK")))
(allow file-write* (literal "/dev/null"))
(deny signal (target others))
'''


def mac_options():
    children = os.getenv("ISOLATED_CHILDREN") or "0"
    port = int(os.getenv("ISOLATED_PORT") or "0")
    if children not in ("0", "1") or (port and not 1024 <= port <= 65535):
        raise ValueError("expected ISOLATED_CHILDREN=0|1 and an unprivileged ISOLATED_PORT")
    if children == "1" or port:
        site_path("ISOLATED_GUARD", required=True)
    return children == "1", port


def sandbox(work, inputs):
    if sys.platform == "darwin":
        children, port = mac_options()
        profile = PROFILE
        if inputs:
            profile += '(deny file-write* (subpath (param "INPUTS")))\n'
        if not children:
            profile += '(deny process-fork)\n'
        if port:
            profile += f'(allow network-bind network-inbound (local ip "localhost:{port}"))\n'
            profile += f'(allow network-outbound (remote ip "localhost:{port}"))\n'
        return ["/usr/bin/sandbox-exec", "-D", f"WORK={work}", "-D", f"INPUTS={inputs or work}", "-p", profile]
    if sys.platform != "linux":
        raise Blocked("requires Linux or macOS")
    prefix = ["/usr/bin/bwrap", "--unshare-user", "--unshare-net", "--unshare-ipc", "--unshare-pid",
              "--die-with-parent", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc/ld.so.cache"):
        if Path(path).exists():
            prefix.extend(["--ro-bind", path, path])
    prefix.extend(["--bind", str(work), str(work)])
    if inputs:
        prefix.extend(["--ro-bind", str(inputs), str(inputs)])
    return [*prefix, "--chdir", str(work / "src"), "--"]


def group_pending(row, sig=0):
    """Only ESRCH proves absence. A group may be inaccessible during teardown."""
    try:
        os.killpg(row["pgid"], sig)
    except ProcessLookupError:
        return False
    except PermissionError as exc:
        denied = row.setdefault("group_permission_errors", {})
        key = f"signal={int(sig)},errno={exc.errno}"
        denied[key] = denied.get(key, 0) + 1
    return True


def reap(proc, end, row):
    for sig, grace in ((signal.SIGTERM, 0.4), (signal.SIGKILL, 1.5)):
        if not group_pending(row, sig):
            break
        until = min(end, time.monotonic() + grace)
        while time.monotonic() < until:
            proc.poll()
            if not group_pending(row):
                break
            time.sleep(0.02)
    proc.poll()
    return not group_pending(row) and proc.returncode is not None


def identity(path):
    stat = path.lstat()
    if path.is_symlink() or not path.is_dir() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise Blocked("expected a private directory")
    return [stat.st_dev, stat.st_ino]


class Run:
    def __init__(self, root, seconds, *, resume=False):
        self.end = time.monotonic() + seconds
        self.root = root
        self.work = root / "work"
        self.evidence = root / "evidence"
        self.receipt = self.evidence / "result.json"
        self.host = {"PATH": SYSTEM_PATH, "HOME": "/nonexistent", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
                     "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
                     "GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": ""}
        if resume:
            identity(root)
            identity(self.evidence)
            self.data = json.loads(self.receipt.read_text())
            if self.data.get("state") != "retained" or self.data.get("root") != str(root):
                raise Blocked("no completed retained run at this path")
        else:
            self.work.mkdir(mode=0o700)
            self.evidence.mkdir(mode=0o700)
            self.data = {"root": str(root), "identity": identity(self.work), "started_ns": time.time_ns(),
                         "timeout": seconds, "state": "running", "stages": [], "errors": []}

    def save(self):
        pending = self.evidence / ".result.tmp"
        pending.write_text(json.dumps(self.data, indent=2) + "\n")
        pending.replace(self.receipt)

    def call(self, name, argv, limit, *, cwd=None, env=None, expect=0, departure=False):
        global launching
        if CANCELLED and not departure:
            raise Blocked("cancelled", 128 + CANCELLED)
        if time.monotonic() >= limit:
            raise TimeoutError(f"no time for {name}")
        log = self.evidence / f"{name}.log"
        row = {"stage": name, "started_ns": time.time_ns(), "cwd": str(cwd or self.root),
               "expected": expect, "log": log.name, "rc": None}
        self.data["stages"].append(row)
        with log.open("xb") as output:
            launching = True
            try:
                proc = subprocess.Popen(argv, cwd=cwd or self.root, env=env or self.host, stdin=subprocess.DEVNULL,
                                        stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            except OSError:
                launching = False
                raise
            try:
                row.update(pid=proc.pid, pgid=proc.pid)
                launching = False
                self.save()
                while proc.poll() is None and (departure or not CANCELLED) and time.monotonic() < limit:
                    time.sleep(0.03)
            finally:
                try:
                    timed_out = time.monotonic() >= limit
                    leftover = proc.poll() is not None and group_pending(row)
                    absent = reap(proc, self.end, row)
                except Deadline:
                    group_pending(row, signal.SIGKILL)
                    raise
                row.update(rc=proc.returncode, finished_ns=time.time_ns(), timed_out=timed_out,
                           leftover=leftover, group_absent=absent)
                self.save()
        if timed_out:
            raise TimeoutError(f"deadline during {name}")
        if CANCELLED and not departure:
            raise Blocked("cancelled", 128 + CANCELLED)
        if leftover or not absent:
            raise Blocked(f"{name} left a process group")
        if proc.returncode != expect:
            code = proc.returncode if name.startswith("test-") and proc.returncode else 125
            raise Blocked(f"{name} returned {proc.returncode}, expected {expect}", code if code > 0 else 128 - code)
        return log

    def check_host(self, phase, guard, limit):
        if sys.platform == "linux":
            free = shutil.disk_usage("/").free
            self.data[f"{phase}_free_bytes"] = free
            if guard is None:
                raise Blocked("missing host guard")
        if guard:
            self.call(phase, [str(guard), phase], limit, departure=phase == "after",
                      env={**self.host, "ISOLATED_PORT": os.getenv("ISOLATED_PORT", "")})
        if sys.platform == "linux" and free < 100 * 2**30:
            raise Blocked(f"{phase}: less than 100 GiB free on /")

    def execute(self, ref, plan, inputs, limit):
        git = ["/usr/bin/git", "-C", str(REPO)]
        for key, expression in (("commit", f"{ref}^{{commit}}"), ("tree", None)):
            revision = expression or self.data["commit"] + "^{tree}"
            log = self.call(key, [*git, "rev-parse", "--verify", "--end-of-options", revision], limit)
            sha = log.read_text().strip()
            if not re.fullmatch(r"[a-f0-9]{40}", sha):
                raise Blocked(f"invalid {key}")
            self.data[key] = sha
        src = self.work / "src"
        src.mkdir()
        archive = self.work / "source.tar"
        self.call("archive", [*git, "archive", "--format=tar", f"--output={archive}", self.data["commit"]], limit)
        self.call("extract", ["/usr/bin/tar", "-xf", str(archive)], limit, cwd=src)
        archive.unlink()
        if inputs:
            inputs = unpack_inputs(inputs, self.work, limit)
        env = environment(self.work, inputs)
        prefix = sandbox(self.work, inputs)
        children, port = mac_options() if sys.platform == "darwin" else (False, 0)
        if port:
            env["ISOLATED_PORT"] = str(port)
        for name, argv, expect in plan:
            marker = self.work / f"started-{name}"
            if os.path.lexists(marker):
                raise Blocked("unexpected step marker")
            launch = ["/bin/sh", "-c", 'set -C; : > "$1" || exit 125; shift; exec "$@"', "step", str(marker)]
            try:
                self.call(f"test-{name}", [*prefix, *launch, *argv], limit, cwd=src, env=env, expect=expect)
            finally:
                if children:
                    self.call(f"depart-{name}", [str(guard_path()), "depart", str(self.receipt), name],
                              min(self.end - 4, max(limit, time.monotonic() + 2)), departure=True)
            if not marker.is_file():
                raise Blocked(f"{name} did not reach the sandbox")

    def finalize(self, approve):
        if identity(self.work) != self.data["identity"]:
            raise Blocked("work directory changed")
        if any(row.get("group_absent") is not True for row in self.data["stages"] if "pgid" in row):
            raise Blocked("process departure unresolved")
        index = len(self.data["stages"])
        self.call(f"approve-{index}", [str(approve), str(self.evidence), str(self.work)], self.end - 3, departure=True)
        if identity(self.work) != self.data["identity"]:
            raise Blocked("work directory changed during approval")
        self.call(f"clean-{index}", ["/bin/rm", "-rf", str(self.work)], self.end - 1, departure=True)
        if os.path.lexists(self.work):
            raise Blocked("work directory still present")
        self.data["state"] = "cleaned"
        self.save()

    def attempt(self, action):
        try:
            action()
        except (OSError, ValueError, Blocked) as exc:
            self.data["errors"].append(str(exc))
            return 124 if isinstance(exc, TimeoutError) else getattr(exc, "code", 125)
        return 0

    def start(self, ref, plan, inputs, guard, approve):
        limit = self.end - min(30, max(7, self.data["timeout"] // 5))
        code = self.attempt(lambda: self.check_host("before", guard, limit))
        if not code:
            code = self.attempt(lambda: self.execute(ref, plan, inputs, limit))
        post = self.attempt(lambda: self.check_host("after", guard, self.end - (5 if approve else 2)))
        code = post or code or (128 + CANCELLED if CANCELLED else 0)
        self.data.update(state="retained", rc=code, finished_ns=time.time_ns())
        self.save()
        if approve and not post:
            code = self.attempt(lambda: self.finalize(approve)) or code
        return code


def main(action):
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, cancel)
    if os.geteuid() == 0:
        raise ValueError("use an ordinary account")
    seconds = int(os.getenv("TIMEOUT") or "300")
    if not 15 <= seconds <= 86400:
        raise ValueError("TIMEOUT must be 15..86400 seconds")
    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    end = time.monotonic() + seconds
    resume = action == "clean-isolated"
    approve = site_path("ISOLATED_FINALIZE", required=resume)
    if resume:
        root = Path(os.getenv("RUN") or "")
        if root.parent != TEMP or not re.fullmatch(r"isolated-[a-z0-9_]{8}", root.name):
            raise ValueError("RUN must be the original ticket path")
        ticket = Run(root, seconds, resume=True)
        ticket.end = end
        code = ticket.attempt(lambda: ticket.finalize(approve))
    elif action == "test-isolated":
        guard = guard_path()
        plan = steps(os.getenv("CMD", ""), os.getenv("PLAN", ""))
        inputs = Path(os.environ["ISOLATED_INPUTS"]).resolve(strict=True) if os.getenv("ISOLATED_INPUTS") else None
        if sys.platform == "darwin":
            mac_options()
        root = Path(tempfile.mkdtemp(prefix="isolated-", dir=TEMP))
        print(f"RUN={root}", flush=True)
        ticket = Run(root, seconds)
        ticket.end = end
        ticket.data.update(ref=os.getenv("REF") or "HEAD", plan=plan, inputs=str(inputs) if inputs else None)
        ticket.save()
        code = ticket.start(ticket.data["ref"], plan, inputs, guard, approve)
    else:
        raise ValueError("expected test-isolated or clean-isolated")
    if resume:
        ticket.data.update(cleanup_code=code, cleanup_ns=time.time_ns())
    else:
        ticket.data.update(exit_code=code, ended_ns=time.time_ns())
    ticket.save()
    print(f"{ticket.receipt} ({ticket.data['state']}, exit {code})")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except Deadline:
        print("HARD TIMEOUT: verify the last recorded stage independently", file=sys.stderr)
        sys.exit(124)
    except (OSError, ValueError, Blocked) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        sys.exit(125)
