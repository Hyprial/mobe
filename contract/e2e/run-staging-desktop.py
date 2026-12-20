"""macOS desktop staging login acceptance for one pinned DMG on a hosted macOS arm64 runner.

Decision record (file header; no inline comments below per repository rule):
- Only a dev workflow_dispatch on a GitHub-hosted macOS arm64 runner may run this. The current
  directory is the checkout of TARGET_SHA. The DMG, bootstrap-manifest.json and SHA256SUMS come
  from $RUNNER_TEMP/macos-out and must name TARGET_SHA and this checkout's install.sh.
- Unpacking, the isolated tool environment and the receipt and service checks reuse
  scripts/verify/dmg_visual/probe.py from the same checkout, without its packet filter or window
  capture; the reopen repeats the first-launch checks. The app is launched unmodified and installs its sealed wheel
  and launchd service itself. The GUI host listens in a child of the `mobe gui` process, a
  grandchild of the app, so health is probed through probe.health on that process.
- Ownership: nothing on the runner is registered for cleanup until the copied app names its
  service label and HOME, LaunchAgents, logs and launchd were shown to hold no product state.
  A refused runner is never booted out or unlinked. Cleanup is PASS only after every owned
  item is confirmed gone: defaults, logout, service, daemon, launchd variables, home and logs.
- profile.json naming the staging issuer and autoUpgrade=false are written before the first
  launch, so neither the daemon nor its updater uses the built-in production profile. The profile
  is read back through the installed CLI before login. The verification URI must match the
  staging issuer and differ from the production issuer before approval runs.
- MOBE_STAGING_ACCOUNTS_JSON is read once and removed from os.environ before any child process.
  validate_accounts checks issuers and accounts; slot 2 is used. RunDefaultTracker refuses a
  retained personal default before login and removes only the run-created default afterwards.
  Approval and registry calls run in this process; children get an allowlisted environment, and
  the launchd daemon gets MOBE_USAGE_DISABLE=1 and MOBE_PEER_DISCOVERY=0 through launchctl.
- The login uses the daemon requests behind the GUI login action (auth.login.begin with
  until=serving, then auth.operation.get). It does not click the GUI button and does not observe
  a browser opening; both stay in UNCOVERED.
- The result is one JSON object of fixed keys and enumerated values. A value outside the
  enumerations or any protected literal turns it into FAIL. Skipped, unexecuted or failed
  cleanup is never PASS.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from mobe.error import codes

if (siblings := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, siblings)

from _org_network_membership_approval import ScenarioFailure, approve_device_code  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    STAGING_ACCOUNTS_ENV, PrerequisiteUnavailable, RegistryFatalFailure, validate_accounts,
)

ACCOUNT_INDEX = 2
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
LAUNCH_ENV = {"MOBE_USAGE_DISABLE": "1", "MOBE_PEER_DISCOVERY": "0"}
CHECKS = (
    "inputs", "dmg", "install", "firstLaunch", "service", "profileIssuer", "signedOut", "defaultsBefore",
    "daemonLoginBegin", "challengeIssuer", "approval", "daemonLoginComplete", "signedIn", "identityIssuer",
    "personalOrg", "guiSessionKept", "serviceKept", "reopen", "defaultsCleanup", "logout", "cleanup",
)
UNCOVERED = (
    "guiLoginButtonClick", "browserAutoOpen", "reopenAuthorizationPage", "forwardingTimeoutRecovery",
    "issuerDeviceRevocation", "developerIdGatekeeper", "windowPixels",
)
CHECK_VALUES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN")
STATUS_VALUES = ("PASS", "FAIL", "BLOCKED")
STEPS = (*CHECKS, "complete", "redaction")
STATES = (
    "pending", "authorizing", "promoting", "authenticated", "serving", "stopped", "denied", "expired",
    "cancelled", "accepted", "completed", "ready", "failed", "unknown", "timeout", "other",
)
BOOTSTRAP_STAGES = ("install", "init")
BOOTSTRAP_CODES = frozenset({
    "SEED_UNAVAILABLE", "SIGNATURE_INVALID", "NONZERO", "INVALID_RECEIPT", "SERVICE_INSTALL_FAILED",
    "NOT_READY", "PROCESS_IO", "TIMEOUT", "OUTPUT_TOO_LARGE", "RETRY_INSTALL", "RETRY_INIT",
})
CODES = BOOTSTRAP_CODES | frozenset({
    "NONE", "UNEXPECTED", "DEV_DISPATCH_REQUIRED", "INPUTS_INVALID", "DMG_INVALID", "RUNNER_NOT_CLEAN",
    "APP_INVALID", "APP_EXITED", "STARTUP_TIMEOUT", "GUI_UNHEALTHY",
    "BOOTSTRAP_REPAIR", "APP_HOME_INVALID", "BOOTSTRAP_LOCK",
    "RECEIPT_INVALID", "SERVICE_NOT_SUPERVISED", "PROFILE_NOT_STAGING", "SIGNED_OUT_MISMATCH",
    "DEFAULT_ORG_LEFTOVER", "DEFAULTS_CHECK_FAILED", "LOGIN_BEGIN_FAILED", "CHALLENGE_ORIGIN_MISMATCH",
    "EMAIL_NOT_VERIFIED", "STAGING_SIGN_IN_FAILED", "STAGING_SESSION_MISMATCH", "STAGING_DEVICE_NOT_FOUND",
    "STAGING_DEVICE_APPROVE_FAILED", "LOGIN_FAILED", "LOGIN_TIMEOUT", "SIGNED_IN_MISMATCH", "ISSUER_MISMATCH",
    "PERSONAL_ORG_MISSING", "GUI_SESSION_CHANGED", "REOPEN_FAILED", "DEFAULTS_CLEANUP_FAILED",
    "LOGOUT_FAILED", "CLEANUP_INCOMPLETE", codes.SUBMIT_OUTCOME_UNKNOWN, "AUTHORITY_UNREACHABLE",
    codes.IPC_TIMEOUT, codes.DAEMON_UNAVAILABLE, "IDENTITY_SOURCE_UNAVAILABLE", "GUI_START_FAILED", "GUI_RUNTIME_BUSY",
})
CHILD_KEYS = frozenset({
    "HOME", "USER", "LOGNAME", "LC_ALL", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "UV_INSTALL_DIR",
    "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", *LAUNCH_ENV,
})
RUNTIME = {}


class Blocked(Exception):
    def __init__(self, check, code):
        super().__init__(code)
        self.check = check
        self.code = code


class CheckFailed(Exception):
    def __init__(self, check, code):
        super().__init__(code)
        self.check = check
        self.code = code


def hosted_macos_arm64():
    import platform

    return sys.platform == "darwin" and platform.machine() == "arm64"


def checkout_head():
    result = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30,
                            stdin=subprocess.DEVNULL, env={"PATH": SYSTEM_PATH})
    return result.stdout.strip() if result.returncode == 0 else ""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def origin_of(value):
    if not isinstance(value, str) or not value:
        return None
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None:
        return None
    return f"https://{parts.hostname.rstrip('.').lower()}" + ("" if port in (None, 443) else f":{port}")


def challenge_matches(uri, issuer, prod_issuer):
    origin = origin_of(uri)
    return origin is not None and origin == origin_of(issuer) and origin != origin_of(prod_issuer)


def configuration(environ):
    raw = dict(environ)
    os.environ.pop(STAGING_ACCOUNTS_ENV, None)
    if (
        raw.get("GITHUB_ACTIONS") != "true" or raw.get("GITHUB_REF") != "refs/heads/dev"
        or raw.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or raw.get("RUNNER_ENVIRONMENT") != "github-hosted" or not hosted_macos_arm64()
    ):
        raise Blocked("inputs", "DEV_DISPATCH_REQUIRED")
    target = raw.get("TARGET_SHA", "")
    if not re.fullmatch("[0-9a-f]{40}", target) or checkout_head() != target:
        raise Blocked("inputs", "INPUTS_INVALID")
    checkout = Path.cwd().resolve()
    if not (checkout / "install.sh").is_file() or (checkout / "install.sh").is_symlink():
        raise Blocked("inputs", "INPUTS_INVALID")
    try:
        staging, prod, accounts = validate_accounts(raw)
    except (PrerequisiteUnavailable, ValueError):
        raise Blocked("inputs", "INPUTS_INVALID") from None
    if origin_of(staging) in (None, origin_of(prod)):
        raise Blocked("inputs", "INPUTS_INVALID")
    return SimpleNamespace(target=target, staging_issuer=staging, prod_issuer=prod,
                           accounts=(accounts[ACCOUNT_INDEX],), temp=Path(raw["RUNNER_TEMP"]).resolve(),
                           checkout=checkout)


def locate_dmg(config):
    out = config.temp / "macos-out"
    images = sorted(out.glob("*.dmg"))
    manifest_path = out / "bootstrap-manifest.json"
    sums = out / "SHA256SUMS"
    if len(images) != 1 or not manifest_path.is_file() or not sums.is_file():
        raise Blocked("dmg", "DMG_INVALID")
    image = images[0]
    expected = sorted(f"{sha256(p)}  {p.name}" for p in (image, manifest_path))
    if sorted(line for line in sums.read_text().splitlines() if line.strip()) != expected:
        raise Blocked("dmg", "DMG_INVALID")
    try:
        manifest = json.loads(manifest_path.read_text())
    except ValueError:
        raise Blocked("dmg", "DMG_INVALID") from None
    if (
        not isinstance(manifest, dict) or manifest.get("sourceCommit") != config.target
        or manifest.get("track") != "stable" or manifest.get("target") != "aarch64-apple-darwin"
        or manifest.get("installerSha256") != sha256(config.checkout / "install.sh")
    ):
        raise Blocked("dmg", "DMG_INVALID")
    return image


def child_env(work):
    env = {"HOME": os.environ.get("HOME", str(Path.home())), "USER": os.environ.get("USER", ""),
           "LOGNAME": os.environ.get("USER", ""), "LC_ALL": "C", "PATH": f"{work}/bin:{SYSTEM_PATH}", **LAUNCH_ENV}
    for key, leaf in {"XDG_CONFIG_HOME": "xc", "XDG_DATA_HOME": "xd", "XDG_CACHE_HOME": "xk",
                      "XDG_STATE_HOME": "xs", "XDG_RUNTIME_DIR": "xr", "TMPDIR": "tmp", "UV_TOOL_DIR": "tools",
                      "UV_TOOL_BIN_DIR": "bin", "UV_INSTALL_DIR": "bin", "UV_CACHE_DIR": "cache",
                      "UV_PYTHON_INSTALL_DIR": "py"}.items():
        env[key] = str(work / leaf)
    return env


def launchctl(*args):
    return subprocess.run(["/bin/launchctl", *map(str, args)], env={"PATH": SYSTEM_PATH}, capture_output=True,
                          text=True, errors="replace", timeout=60, stdin=subprocess.DEVNULL)


def wait_operation(request, operation_id, *, budget, now=time.monotonic, sleep=time.sleep, states=None):
    seen = states if states is not None else []
    deadline = now() + budget
    interval = 2.0
    while now() < deadline:
        try:
            reply = request("auth.operation.get", {"operationId": operation_id}, timeout=30)
        except Exception:
            sleep(interval)
            continue
        operation = reply.get("operation") if isinstance(reply, dict) else None
        if not isinstance(operation, dict):
            sleep(interval)
            continue
        state = operation.get("state")
        completion = operation.get("completion") if isinstance(operation.get("completion"), dict) else None
        stage = completion.get("stage") if completion else None
        label = stage if state == "authenticated" and stage not in (None, "serving") else state
        label = label if label in STATES else "other"
        if not seen or seen[-1] != label:
            seen.append(label)
        if state == "authenticated" and stage in (None, "serving"):
            return "PASS", "authenticated"
        if state == "authenticated" and stage == "stopped":
            return "FAIL", "stopped"
        if state not in ("pending", "authenticated"):
            return "FAIL", label
        verification = operation.get("verification")
        if isinstance(verification, dict) and isinstance(verification.get("intervalSeconds"), int):
            interval = max(1.0, min(10.0, float(verification["intervalSeconds"])))
        sleep(interval)
    seen.append("timeout")
    return "FAIL", "timeout"


def initial_evidence():
    return {"status": "BLOCKED", "step": "inputs", "code": "NONE", "states": [], "firstLaunchStage": None,
            "checks": dict.fromkeys(CHECKS, "NOT_RUN"), "sourceCommit": None}


def render(evidence, *, forbidden=()):
    clean = evidence.get("status") in STATUS_VALUES and evidence.get("step") in STEPS
    checks = {}
    for name in CHECKS:
        value = evidence.get("checks", {}).get(name, "NOT_RUN")
        if value not in CHECK_VALUES:
            clean, value = False, "FAIL"
        checks[name] = value
    commit = evidence.get("sourceCommit")
    stage = evidence.get("firstLaunchStage")
    document = {
        "firstLaunchStage": stage if stage in BOOTSTRAP_STAGES else None,
        "status": evidence["status"] if clean else "FAIL",
        "step": evidence.get("step") if evidence.get("step") in STEPS else "redaction",
        "code": evidence.get("code") if evidence.get("code") in CODES else "UNEXPECTED",
        "checks": checks, "uncovered": list(UNCOVERED),
        "states": [s if s in STATES else "other" for s in evidence.get("states", []) if isinstance(s, str)][:32],
        "sourceCommit": commit if isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit) else None,
    }
    text = json.dumps(document, sort_keys=True)
    if any(isinstance(item, str) and len(item) >= 4 and item in text for item in forbidden):
        text = json.dumps({**initial_evidence(), "status": "FAIL", "step": "redaction", "code": "UNEXPECTED",
                           "uncovered": list(UNCOVERED)}, sort_keys=True)
    return text


def load_probe(checkout):
    folder = checkout / "scripts/verify/dmg_visual"
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location("dmg_visual_probe", folder / "probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Desktop:
    def __init__(self, config, evidence, work, probe):
        self.config = config
        self.account = config.accounts[0]
        self.evidence = evidence
        self.work = work
        self.probe = probe
        self.case = None
        self.proc = None
        self.session = None
        self.owned = False
        self.login_attempted = False
        self.tracker = None
        self.default_id = None
        self.device_id = None
        self.protected = RUNTIME.setdefault("protected", set())
        self.protected.update({str(Path.home()), str(work), os.environ.get("USER", "")})

    def mark(self, check, value="PASS"):
        self.evidence["step"] = check
        self.evidence["checks"][check] = value

    def require(self, check, condition, code):
        if not condition:
            raise CheckFailed(check, code)

    def request(self, method, params, timeout=30):
        from mobe.kernel import daemon_request_once

        result = daemon_request_once(method, params, socket_path=self.case.state / "daemon.sock", timeout=timeout)
        if not isinstance(result, dict):
            raise CheckFailed(self.evidence["step"], "UNEXPECTED")
        return result

    def cli(self, *args, timeout=150):
        try:
            result = subprocess.run([str(self.case.python), "-I", "-m", "mobe.cli", *args, "--json"],
                                    env=self.case.env, cwd=self.work, stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, errors="replace", timeout=timeout)
            data = json.loads(result.stdout)
        except (subprocess.TimeoutExpired, ValueError):
            return {"ok": False}
        return data if isinstance(data, dict) else {"ok": False}

    def install(self, image):
        self.evidence["step"] = "install"
        folder = self.work / "in"
        folder.mkdir(mode=0o700)
        for source in (image, image.parent / "bootstrap-manifest.json", image.parent / "SHA256SUMS"):
            shutil.copyfile(source, folder / source.name)
        shutil.copyfile(self.config.checkout / "install.sh", folder / "install.sh")
        try:
            app = self.probe.unpack("seeded", folder, self.work, {"sourceCommit": self.config.target}, sha256(image))
        except self.probe.Invalid:
            raise CheckFailed("install", "APP_INVALID") from None
        case = self.probe.Case(app, self.work, self.config.temp, {"steps": {}})
        case.env = child_env(self.work)
        case.gui = [case.python, *self.probe.CLI, *self.probe.GUI]
        self.case = case
        present = any(p.exists() or p.is_symlink() for p in (case.product, case.receipt, case.plist, case.log))
        loaded = launchctl("print", case.domain).returncode != 0 or launchctl("print", case.job).returncode != 113
        preset = any(launchctl("getenv", key).stdout.strip() for key in (*LAUNCH_ENV, "MOBE_NETWORK_ISOLATED"))
        if present or loaded or preset:
            raise Blocked("install", "RUNNER_NOT_CLEAN")
        self.owned = True
        RUNTIME["desktop"] = self
        for key, value in LAUNCH_ENV.items():
            self.require("install", launchctl("setenv", key, value).returncode == 0, "APP_INVALID")
        self.mark("install")

    def seed_profile(self):
        from mobe.core.app.updates.installation import write_auto_upgrade
        from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE
        from mobe.core.app.configuration.network_profile import NetworkProfile, write_profile

        self.case.product.mkdir(mode=0o700)
        write_profile(NetworkProfile(org="desktop-staging", issuer=self.config.staging_issuer,
                                     client_id=CLIENT_AUDIENCE), mobe_home=self.case.product)
        write_auto_upgrade(False, self.case.product)

    def session_pid(self):
        if self.proc is None or self.proc.poll() is not None:
            return None
        expected = " ".join(map(str, self.case.gui))
        sessions = [pid for pid in self.probe.children(self.proc.pid) if self.probe.argv(pid) == expected]
        return sessions[0] if len(sessions) == 1 and self.probe.health(sessions[0]) else None

    def launch(self, check, budget):
        self.evidence["step"] = check
        baseline = self.case.log.read_text(errors="replace") if self.case.log.is_file() else ""
        self.proc = subprocess.Popen([str(self.case.binary)], cwd=self.work, env=self.case.env,
                                     start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.session = None
        deadline = time.monotonic() + budget
        while time.monotonic() < deadline:
            exited = self.proc.poll() is not None
            if self.case.log.is_file():
                current = self.case.log.read_text(errors="replace")
                found = re.search(r"^stage=(\S+) error=(\S+)", current.removeprefix(baseline), re.MULTILINE)
                if found:
                    stage, code = found.groups()
                    if stage not in BOOTSTRAP_STAGES:
                        raise CheckFailed(check, "UNEXPECTED")
                    if check == "firstLaunch":
                        self.evidence["firstLaunchStage"] = stage
                    raise CheckFailed(check, code if code in BOOTSTRAP_CODES else "UNEXPECTED")
            self.require(check, not exited, "APP_EXITED")
            self.session = self.session_pid()
            if self.session:
                break
            time.sleep(1)
        self.require(check, self.session is not None, "STARTUP_TIMEOUT")
        try:
            self.case.installed({})
        except (self.probe.Invalid, KeyError, ValueError, OSError):
            raise CheckFailed(check, "RECEIPT_INVALID") from None
        self.mark(check)

    def supervised(self, check):
        self.evidence["step"] = check
        try:
            self.case.service({})
        except (self.probe.Invalid, KeyError, ValueError, OSError):
            raise CheckFailed(check, "SERVICE_NOT_SUPERVISED") from None
        self.mark(check)

    def status(self):
        return self.request("onboarding.status", {})

    def wait_for(self, check, probe, budget, code):
        deadline = time.monotonic() + budget
        while time.monotonic() < deadline:
            try:
                if probe():
                    self.mark(check)
                    return
            except CheckFailed:
                raise
            except Exception:
                pass
            time.sleep(3)
        raise CheckFailed(check, code)

    def before_login(self):
        self.evidence["step"] = "profileIssuer"
        shown = self.cli("profile", "show")
        profile = shown.get("profile") if isinstance(shown.get("profile"), dict) else {}
        self.require("profileIssuer", shown.get("ok") is True and shown.get("source") != "built-in default"
                     and origin_of(profile.get("issuer")) == origin_of(self.config.staging_issuer),
                     "PROFILE_NOT_STAGING")
        self.mark("profileIssuer")
        self.evidence["step"] = "signedOut"
        status = self.status()
        self.require("signedOut", status.get("ok") is True and status.get("authenticated") is False
                     and status.get("owner") is None and "login" in (status.get("nextActions") or []),
                     "SIGNED_OUT_MISMATCH")
        self.mark("signedOut")
        self.evidence["step"] = "defaultsBefore"
        from _org_network_membership_defaults import RunDefaultTracker

        self.tracker = RunDefaultTracker()
        try:
            self.tracker.ensure_account_before_login(self.config.staging_issuer, self.account,
                                                     protected=self.protected, step="desktop-prelogin")
        except RegistryFatalFailure as error:
            if error.code == "DEFAULT_ORG_LEFTOVER":
                raise Blocked("defaultsBefore", "DEFAULT_ORG_LEFTOVER") from None
            raise CheckFailed("defaultsBefore", "DEFAULTS_CHECK_FAILED") from None
        except ScenarioFailure:
            raise CheckFailed("defaultsBefore", "DEFAULTS_CHECK_FAILED") from None
        self.mark("defaultsBefore")

    def login(self):
        self.evidence["step"] = "daemonLoginBegin"
        key = "desktop-" + secrets.token_hex(12)
        self.login_attempted = True
        try:
            begin = self.request("auth.login.begin", {"intent": "login", "operationKey": key, "until": "serving"},
                                 timeout=90)
        except Exception as error:
            code = getattr(error, "code", None)
            raise CheckFailed("daemonLoginBegin", code if code in CODES else "LOGIN_BEGIN_FAILED") from None
        verification = begin.get("verification") if isinstance(begin.get("verification"), dict) else {}
        operation = begin.get("operationId")
        uri, code = verification.get("verificationUri"), verification.get("userCode")
        self.protected.update(v for v in (uri, code, operation) if isinstance(v, str) and v)
        self.require("daemonLoginBegin", begin.get("ok") is True and begin.get("state") == "pending"
                     and isinstance(operation, str) and isinstance(code, str) and code, "LOGIN_BEGIN_FAILED")
        self.evidence["states"].append("pending")
        self.mark("daemonLoginBegin")
        self.evidence["step"] = "challengeIssuer"
        self.require("challengeIssuer", challenge_matches(uri, self.config.staging_issuer, self.config.prod_issuer),
                     "CHALLENGE_ORIGIN_MISMATCH")
        self.mark("challengeIssuer")
        self.evidence["step"] = "approval"
        try:
            approve_device_code(self.config.staging_issuer, self.account, code, account_index=self.account.index)
        except PrerequisiteUnavailable:
            raise Blocked("approval", "EMAIL_NOT_VERIFIED") from None
        except ScenarioFailure as error:
            raise CheckFailed("approval", error.code if error.code in CODES else "UNEXPECTED") from None
        self.mark("approval")
        self.evidence["step"] = "daemonLoginComplete"
        outcome, state = wait_operation(self.request, operation, budget=420, states=self.evidence["states"])
        self.require("daemonLoginComplete", outcome == "PASS", "LOGIN_TIMEOUT" if state == "timeout" else "LOGIN_FAILED")
        self.mark("daemonLoginComplete")

    def after_login(self):
        self.evidence["step"] = "signedIn"

        def ready():
            status = self.status()
            return (status.get("ok") is True and status.get("authenticated") is True
                    and status.get("deviceReady") is True and status.get("initialized") is True
                    and status.get("nextActions") == [])

        self.wait_for("signedIn", ready, 240, "SIGNED_IN_MISMATCH")
        from mobe.identity import read_onboarding_identity

        self.evidence["step"] = "identityIssuer"
        snapshot, device, subject = read_onboarding_identity(self.case.product)
        self.protected.update(v for v in (getattr(snapshot, "owner", None), getattr(snapshot, "user_id", None),
                                          getattr(device, "device_id", None)) if isinstance(v, str) and v)
        self.device_id = getattr(device, "device_id", None)
        staging = origin_of(self.config.staging_issuer)
        self.require("identityIssuer", device is not None and subject is not None
                     and origin_of(getattr(snapshot, "issuer", None)) == staging
                     and origin_of(getattr(subject, "issuer", None)) == staging, "ISSUER_MISMATCH")
        self.mark("identityIssuer")
        self.evidence["step"] = "personalOrg"

        self.wait_for("personalOrg", self.personal_org, 300, "PERSONAL_ORG_MISSING")
        self.evidence["step"] = "guiSessionKept"
        self.require("guiSessionKept", self.session_pid() == self.session, "GUI_SESSION_CHANGED")
        self.mark("guiSessionKept")
        self.supervised("serviceKept")

    def personal_org(self):
        from _org_network_membership_registry import parse_default_read_uuid, registry_get_default

        listing = self.request("org.list", {})
        if listing.get("ok") is not True or not listing.get("orgs"):
            return False
        if self.default_id is None:
            issuer = self.config.staging_issuer
            token = self.tracker.token_for(issuer, self.account, protected=self.protected)
            status, row = registry_get_default(issuer, token)
            space = parse_default_read_uuid(status, row, step="personalOrg", item="default", protected=self.protected)
            if space is None:
                return False
            self.require("personalOrg", row.get("type") == "personal", "PERSONAL_ORG_MISSING")
            self.default_id = space
        return any(org.get("spaceId") == self.default_id for org in listing["orgs"])

    def reopen(self):
        self.evidence["step"] = "reopen"
        self.require("reopen", self.stop_app(), "REOPEN_FAILED")
        self.launch("reopen", 180)
        self.supervised("serviceKept")
        self.require("reopen", self.status().get("authenticated") is True and self.personal_org(), "REOPEN_FAILED")
        self.mark("reopen")

    def clean_defaults(self):
        from _org_network_membership_defaults import verify_final_defaults
        from mobe.identity import read_onboarding_identity

        self.evidence["step"] = "defaultsCleanup"
        authority = self.work / "authority"
        authority.mkdir()
        (authority / "home").symlink_to(self.case.product)
        (authority / "state").symlink_to(self.case.state)
        if self.device_id is None:
            _, device, _ = read_onboarding_identity(self.case.product)
            self.device_id = getattr(device, "device_id", None)
        local = SimpleNamespace(root=authority, node_id=self.device_id)
        try:
            result = self.tracker.cleanup_run_created_default(
                self.config.staging_issuer, self.account, [("desktop", local)], protected=self.protected,
                step="desktop-cleanup", expected_uuid=self.default_id,
            )
            self.require("defaultsCleanup", result.get("absenceVerified") is True, "DEFAULTS_CLEANUP_FAILED")
            verify_final_defaults(self.tracker, self.config, protected=self.protected)
        except CheckFailed:
            raise
        except Exception:
            raise CheckFailed("defaultsCleanup", "DEFAULTS_CLEANUP_FAILED") from None
        self.mark("defaultsCleanup")

    def logout(self):
        self.evidence["step"] = "logout"
        self.require("logout", self.cli("logout", "--yes").get("ok") is True, "LOGOUT_FAILED")

        def signed_out():
            return self.status().get("authenticated") is False

        self.wait_for("logout", signed_out, 120, "LOGOUT_FAILED")

    def stop_app(self):
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return True
        proc.terminate()
        try:
            proc.wait(timeout=40)
            return True
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            return False

    def run(self, image):
        self.install(image)
        self.seed_profile()
        self.launch("firstLaunch", 900)
        self.supervised("service")
        self.before_login()
        self.login()
        self.after_login()
        self.reopen()
        self.clean_defaults()
        self.logout()

    def attempt(self, action):
        try:
            action()
            return True
        except Exception:
            return False

    def teardown(self):
        checks = self.evidence["checks"]
        original = self.evidence["step"]
        results = {"app": self.stop_app()}
        if self.login_attempted:
            for check, action in (("defaultsCleanup", self.clean_defaults), ("logout", self.logout)):
                if checks[check] == "NOT_RUN" and not self.attempt(action):
                    checks[check] = "FAIL"
            results["defaults"] = checks["defaultsCleanup"] == "PASS"
            results["logout"] = checks["logout"] == "PASS"
            self.evidence["step"] = original
        if self.case.python.is_file():
            self.cli("daemon", "service", "uninstall", "--yes")
            self.cli("daemon", "stop")
        if launchctl("print", self.case.job).returncode == 0:
            launchctl("bootout", self.case.job)
        results["service"] = self.probe.service_absent(self.case.job, {}) and not self.case.plist.exists()
        results["daemon"] = not (self.case.state / "daemon.sock").exists() or self.cli("daemon", "status").get(
            "daemon", {}).get("running") is False
        for key in LAUNCH_ENV:
            launchctl("unsetenv", key)
        results["launchEnv"] = not any(launchctl("getenv", key).stdout.strip() for key in LAUNCH_ENV)
        self.case.log.unlink(missing_ok=True)
        if self.case.product.is_symlink():
            self.case.product.unlink()
        elif self.case.product.exists():
            shutil.rmtree(self.case.product)
        results["files"] = not any(p.exists() for p in (self.case.product, self.case.log))
        return results


def execute(config, evidence, work):
    image = locate_dmg(config)
    Desktop(config, evidence, work, load_probe(config.checkout)).run(image)


def cleanup(work, evidence):
    desktop = RUNTIME.pop("desktop", None)
    results = {}
    if desktop is not None and desktop.owned:
        try:
            results = desktop.teardown()
        except Exception:
            results = {"teardown": False}
    shutil.rmtree(work, ignore_errors=True)
    results["work"] = not work.exists()
    evidence["checks"]["cleanup"] = "PASS" if all(results.values()) else "FAIL"


def main():
    evidence = initial_evidence()
    temp = os.environ.get("RUNNER_TEMP", "")
    path = Path(temp) / "desktop-login/result.json" if temp else None
    protected = RUNTIME.setdefault("protected", set())
    work = None
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            raw = os.environ.get(STAGING_ACCOUNTS_ENV, "")
            protected.add(raw)
            for key in ("MOBE_STAGING_ISSUER", "MOBE_PROD_ISSUER"):
                value = os.environ.get(key, "")
                protected.update({value, urlsplit(value).hostname or ""})
            if path is None:
                os.environ.pop(STAGING_ACCOUNTS_ENV, None)
                raise Blocked("inputs", "INPUTS_INVALID")
            config = configuration(os.environ)
            for account in config.accounts:
                protected.update(account.secret_literals())
            evidence["sourceCommit"] = config.target
            evidence["checks"]["inputs"] = "PASS"
            evidence["step"] = "dmg"
            locate_dmg(config)
            evidence["checks"]["dmg"] = "PASS"
            work = Path(tempfile.mkdtemp(dir="/private/tmp" if Path("/private/tmp").is_dir() else None, prefix="mdl-"))
            execute(config, evidence, work)
            evidence.update(step="complete", code="NONE", status="PASS")
        except Blocked as error:
            evidence.update(status="BLOCKED", step=error.check, code=error.code)
            evidence["checks"][error.check] = "BLOCKED"
        except CheckFailed as error:
            evidence.update(status="FAIL", step=error.check, code=error.code)
            evidence["checks"][error.check] = "FAIL"
        except Exception as error:
            code = getattr(error, "code", None)
            evidence.update(status="FAIL", code=code if code in CODES else "UNEXPECTED")
            if evidence["step"] in CHECKS:
                evidence["checks"][evidence["step"]] = "FAIL"
        finally:
            if work is not None:
                try:
                    cleanup(work, evidence)
                except Exception:
                    evidence["checks"]["cleanup"] = "FAIL"
                if evidence["checks"]["cleanup"] != "PASS":
                    evidence["status"] = "FAIL"
                    if evidence["code"] == "NONE":
                        evidence.update(step="cleanup", code="CLEANUP_INCOMPLETE")
            if evidence["status"] == "PASS" and any(v != "PASS" for v in evidence["checks"].values()):
                evidence.update(status="FAIL", code="UNEXPECTED")
    text = render(evidence, forbidden=tuple(protected))
    if path is not None:
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(text + "\n", encoding="utf-8")
        except OSError:
            text = render({**evidence, "status": "FAIL", "step": "redaction", "code": "UNEXPECTED"})
    print(text, flush=True)
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 3}[json.loads(text)["status"]]


if __name__ == "__main__":
    sys.exit(main())
