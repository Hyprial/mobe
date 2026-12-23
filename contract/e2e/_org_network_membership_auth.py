# Decision record (E2E-034 org network membership staging acceptance, 2026-12-11):
# - Implements preconditions, staging login, verdict mapping, redaction, and
#   local/authority membership inspection for
#   docs/design/org-network-staging-handoff-2026-12-11.md
#   ("执行位置与证据", "账号形态与已知限制", "N1", "N2").
# - Ports the exact issuer exclusion checks, account shape regex
#   (^tester-[1-5]@[a-z0-9.-]+$), and BetterAuth device approval sequence
#   (/api/auth/sign-in/email -> /api/auth/get-session -> /api/auth/device ->
#   /api/auth/device/approve) from scripts/ci/staging-oidc-e2e.mjs into a
#   pure-stdlib Python helper so the runner needs no Node subprocess and
#   never diverges on issuer validation.
# - Never reads or references any IMAP secret: EMAIL_NOT_VERIFIED or
#   emailVerified != True raises PrerequisiteUnavailable with
#   "accounts[<i>] email not verified", yielding BLOCKED rather than FAIL.
# - Accounts are addressed strictly by index (0, 1, 2). Error messages, RESULT
#   lines, and evidence files never contain usernames, emails (not even the
#   local part), passwords, one-time codes, invite links, tokens, private keys,
#   raw status output, or unfiltered logs.
# - Exit code rule (F2): 0 only when every segment reports PASS; 1 if any
#   segment reports FAIL (including MEMBER_CONFLICT on S1; the temporary N1a
#   FAIL(KP-365) / revisit=P6 exemption is removed); 3 if any segment reports
#   BLOCKED with no FAIL.
# - Login-time environment: staging_login_account sets MOBE_FORWARDING=on with
#   a private Unix inbound listener/target under <home>/net/zenoh.sock, pins
#   MOBE_TAILCAT_DERP to the run's private labrelay when supplied, starts the
#   isolated ownerless bootstrap daemon before mobe login so in-process
#   promotion carries the pinned DERP into E2 default-org provisioning/join,
#   and mints the home node ID used by both the daemon and the GUI.
# - Stop-on-first-registry-error: RegistryFatalFailure marks fatal BetterAuth
#   registry failures (HTTP 5xx, missing-table responses, or E2 login returning
#   the sanitized ORG_REGISTRY_UNAVAILABLE code) so the runner halts later
#   segments while preserving owned cleanup and existing auth-error handling.
# - Redacted diagnostics: LOGIN_FAILED, LOGIN_TIMEOUT, BetterAuth approval
#   failures, and cf-mitigated edge challenges attach allowlisted key=value
#   detail tokens formatted by _org_network_membership_login_reason.py so
#   public RESULT lines stay diagnosable without leaking URLs or account data.
# - Per-node joined positive control checks tailnetCount, rosterPresent,
#   memberReady, and registeredPeerAdmitted (returned state still carries
#   assignedSlotCount); forwarding slot assignment is checked per pair in
#   _org_network_membership_control.py because only the dialing side of a pair
#   holds an assigned slot.
"""Preconditions, staging device approval, verdicts, redaction, and state probes for E2E-034."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from tempfile import TemporaryFile
from threading import Thread
from typing import Any
from urllib.parse import urlsplit

from mobe.core.app.configuration.network_profile import (
    DEFAULT_PROFILE,
    NetworkProfile,
    write_profile,
)
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE
from mobe.identity import DeviceRecord, read_onboarding_identity
from mobe.kernel import RequestPortError
from mobe.kernel.impl.primitives.node_identity import mint_node_id, node_id_path

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _org_network_membership_approval import (  # noqa: E402
    HttpRequestFn as HttpRequestFn,
    PrerequisiteUnavailable as PrerequisiteUnavailable,
    ScenarioFailure as ScenarioFailure,
    StagingAccount as StagingAccount,
    approve_device_code as approve_device_code,
    controlled_issuer_opener,
    default_http_request as default_http_request,
)
from _org_network_membership_fixtures import active_fixture_run, staging_device_flow_slot  # noqa: E402
from _org_network_membership_login_reason import (  # noqa: E402
    format_login_failure_detail, format_login_timeout_detail,
    is_login_registry_unavailable,
    reap_bootstrap_daemon as reap_bootstrap_daemon,
    start_bootstrap_daemon_for_login as _start_bootstrap_daemon_impl,
)

TAILCAT_BINARY_ENV = "MOBE_TAILCAT_BINARY"
LABRELAY_ENV = "MOBE_TAILCAT_LABRELAY"
STAGING_ISSUER_ENV = "MOBE_STAGING_ISSUER"
PROD_ISSUER_ENV = "MOBE_PROD_ISSUER"
STAGING_ACCOUNTS_ENV = "MOBE_STAGING_ACCOUNTS_JSON"

REQUIRED_ACCOUNTS = 3
LOGIN_TIMEOUT_SECONDS = 180
SEGMENT_NAMES = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10")

_EMAIL_RE = re.compile(r"^tester-[1-5]@[a-z0-9.-]+$", re.IGNORECASE)
_BEARER_OR_INVITE_RE = re.compile(
    r"(?:mobe://join#[^\s\"']+|\b(?:mobe-invite:v[34]:|v[34]\.)[A-Za-z0-9_.=-]+|mobe-org:v[12]:[^\s\"']+|Bearer\s+\S+|nodekey:[0-9a-fA-F]{16,}|tc[A-Za-z0-9_-]{16,}|-----BEGIN [^-]+-----[\s\S]*?-----END [^-]+-----)"
)


class RegistryFatalFailure(ScenarioFailure):
    """Fatal registry failure (5xx, missing table, or login ORG_REGISTRY_UNAVAILABLE) that halts later segments."""

    stop_run: bool = True
    stop_reason: str = "registry_unavailable"


class TeardownOutcomeUnknown(ScenarioFailure):
    """Ambiguous confirmed org.delete or folded teardown outcome that halts further registry work."""

    stop_run: bool = True
    stop_reason: str = "teardown_outcome_unknown"


class RegistryOutcomeUnknown(ScenarioFailure):
    """Folded registry-touching org RPC or claim-leg unavailable with unknown registry outcome."""

    stop_run: bool = True
    stop_reason: str = "registry_outcome_unknown"

    def __init__(
        self, message: str, *, step: str, item: str, code: str = "REGISTRY_OUTCOME_UNKNOWN",
        detail: str = "", cause: BaseException | None = None,
    ) -> None:
        super().__init__(message, step=step, item=item, code=code, detail=detail)
        self.cause = cause


def unexpected_error_code(error: BaseException) -> str:
    """Derive a secret-free public failure code from any foreign exception."""

    if isinstance(error, RequestPortError):
        raw_code = getattr(error, "code", None)
        if isinstance(raw_code, str) and raw_code.strip():
            return raw_code.strip()
    return f"UNEXPECTED_{type(error).__name__}"


@dataclass(frozen=True, slots=True)
class PreconditionConfig:
    """Validated startup inputs for E2E-034."""

    tailcat_binary: str
    labrelay_binary: str
    staging_issuer: str
    prod_issuer: str
    accounts: tuple[StagingAccount, ...]

    def secret_literals(self) -> tuple[str, ...]:
        values: list[str] = []
        for account in self.accounts:
            values.extend(account.secret_literals())
        return tuple(values)


@dataclass(frozen=True, slots=True)
class LoggedInIdentity:
    """Committed identity adopted after non-interactive staging login."""

    account_index: int
    owner: str
    user_id: str
    device_id: str
    device: DeviceRecord

    def secret_literals(self) -> tuple[str, ...]:
        values = [self.owner, self.user_id, self.device_id]
        if self.device.client_public:
            values.append(self.device.client_public)
        if self.device.server_public:
            values.append(self.device.server_public)
        return tuple(item for item in values if item)


@dataclass(frozen=True, slots=True)
class SegmentVerdict:
    """Structured verdict for one E2E-034 segment (S1..S6)."""

    segment: str
    status: str
    step: str = ""
    item: str = ""
    code: str = ""
    detail: str = ""
    elapsed_seconds: float | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


def _canonical_https_origin(value: object) -> str | None:
    if not isinstance(value, str) or not value.startswith("https://"):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", )
        or parts.query
        or parts.fragment
    ):
        return None
    netloc = parts.hostname if port is None else f"{parts.hostname}:{port}"
    origin = f"https://{netloc}"
    return origin if origin == value else None


def _controlled_origin(value: str, production: str = DEFAULT_PROFILE.issuer) -> str:
    origin = _canonical_https_origin(value)
    if origin is None:
        raise PrerequisiteUnavailable(f"invalid or missing {STAGING_ISSUER_ENV} issuer")
    if origin == production:
        raise PrerequisiteUnavailable(
            f"duplicate issuer: {STAGING_ISSUER_ENV} equals {PROD_ISSUER_ENV} (production issuer)"
        )
    host = (urlsplit(origin).hostname or "").rstrip(".")
    for denied in (DEFAULT_PROFILE.issuer, production):
        if host == (urlsplit(denied).hostname or "").rstrip("."):
            raise PrerequisiteUnavailable(f"{STAGING_ISSUER_ENV} matches a production issuer")
    return origin


def validate_preconditions(environ: Mapping[str, str]) -> PreconditionConfig:
    """Validate binaries, issuers, and staging accounts; raise PrerequisiteUnavailable."""

    binary = environ.get(TAILCAT_BINARY_ENV, "").strip()
    if not binary or not Path(binary).is_file():
        raise PrerequisiteUnavailable(f"missing {TAILCAT_BINARY_ENV}")

    labrelay = environ.get(LABRELAY_ENV, "").strip()
    if not labrelay or not Path(labrelay).is_file():
        raise PrerequisiteUnavailable(f"missing {LABRELAY_ENV}")

    staging, prod, accounts = validate_accounts(environ)
    return PreconditionConfig(binary, labrelay, staging, prod, accounts)


def validate_accounts(
    environ: Mapping[str, str], *, count: int = REQUIRED_ACCOUNTS,
) -> tuple[str, str, tuple[StagingAccount, ...]]:
    """Check the staging issuer and account slots independently of the test topology."""
    staging_raw = environ.get(STAGING_ISSUER_ENV, "").strip()
    prod_raw = environ.get(PROD_ISSUER_ENV, "").strip()
    prod_issuer = _canonical_https_origin(prod_raw)
    if prod_issuer is None:
        raise PrerequisiteUnavailable(f"invalid or missing {PROD_ISSUER_ENV} issuer")
    staging_issuer = _controlled_origin(staging_raw, prod_issuer)

    raw_accounts = environ.get(STAGING_ACCOUNTS_ENV, "").strip()
    if not raw_accounts:
        raise PrerequisiteUnavailable(f"missing {STAGING_ACCOUNTS_ENV}")
    try:
        parsed = json.loads(raw_accounts)
    except ValueError:
        raise PrerequisiteUnavailable(f"unparseable {STAGING_ACCOUNTS_ENV}") from None
    if not isinstance(parsed, dict):
        raise PrerequisiteUnavailable(f"invalid {STAGING_ACCOUNTS_ENV} object")

    origin = parsed.get("origin")
    if not isinstance(origin, str) or origin != staging_issuer or origin == prod_issuer:
        raise PrerequisiteUnavailable(
            f"{STAGING_ACCOUNTS_ENV} origin does not match {STAGING_ISSUER_ENV}"
        )

    items = parsed.get("accounts")
    if not isinstance(items, list) or len(items) < count:
        found = len(items) if isinstance(items, list) else 0
        raise PrerequisiteUnavailable(
            f"{STAGING_ACCOUNTS_ENV} requires at least {count} accounts (found {found})"
        )

    validated: list[StagingAccount] = []
    for index in range(count):
        entry = items[index]
        if not isinstance(entry, dict):
            raise PrerequisiteUnavailable(f"accounts[{index}] is not an object")
        email = entry.get("email")
        password = entry.get("password")
        username = entry.get("username")
        if not isinstance(email, str) or _EMAIL_RE.fullmatch(email) is None:
            raise PrerequisiteUnavailable(f"accounts[{index}] invalid email shape")
        if not isinstance(password, str) or not password:
            raise PrerequisiteUnavailable(f"accounts[{index}] missing password")
        validated.append(
            StagingAccount(
                index=index,
                email=email,
                password=password,
                username=username if isinstance(username, str) else "",
            )
        )

    return staging_issuer, prod_issuer, tuple(validated)


@dataclass(frozen=True, slots=True)
class VerifiedInviteAccounts:
    profile: NetworkProfile
    ca_file: Path
    accounts: tuple[StagingAccount, ...] = field(repr=False)

    def http_request(self) -> HttpRequestFn:
        try:
            opener = controlled_issuer_opener(self.ca_file)
        except (OSError, ValueError):
            raise PrerequisiteUnavailable("invalid MOBE_E2E_CA_FILE") from None
        return partial(default_http_request, opener=opener)

    def require_reachable(self) -> None:
        issuer = _controlled_origin(self.profile.issuer)
        try:
            status, health, _ = self.http_request()(
                issuer + "/healthz", method="GET", headers={}, body=None,
            )
        except ScenarioFailure:
            raise PrerequisiteUnavailable("controlled HTTPS issuer is unreachable or untrusted") from None
        if status != 200:
            raise PrerequisiteUnavailable("controlled HTTPS issuer health check failed")
        if health.get("environment") == "production":
            raise PrerequisiteUnavailable("health check identified a production issuer")

    def login(self, daemon: Any, index: int, binary: str, derp: Mapping[str, Any], **kwargs: Any) -> LoggedInIdentity:
        from _service_grant_runtime import checked_result

        daemon.env["SSL_CERT_FILE"] = str(self.ca_file)
        identity = staging_login_account(
            daemon, self.profile, binary, self.accounts[index], derp=derp,
            checked_result_fn=checked_result,
            approve_fn=partial(approve_device_code, http_request=self.http_request()),
            **kwargs,
        )
        daemon.use_committed_tailcat_identity(identity.owner, identity.user_id, self.profile.issuer)
        return identity


def load_verified_invite_accounts(
    environ: Mapping[str, str], *, count: int = REQUIRED_ACCOUNTS,
) -> VerifiedInviteAccounts:
    names = ("MOBE_E2E_ISSUER", "MOBE_E2E_CA_FILE", "MOBE_E2E_ACCOUNTS_FILE")
    missing = [name for name in names if not environ.get(name)]
    if missing:
        raise PrerequisiteUnavailable(f"missing {', '.join(missing)}")
    issuer, ca_file, accounts_file = (environ[name] for name in names)
    try:
        raw_accounts = Path(accounts_file).read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise PrerequisiteUnavailable("cannot read MOBE_E2E_ACCOUNTS_FILE") from None
    try:
        issuer, _, accounts = validate_accounts({
            STAGING_ISSUER_ENV: issuer,
            PROD_ISSUER_ENV: environ.get(PROD_ISSUER_ENV) or DEFAULT_PROFILE.issuer,
            STAGING_ACCOUNTS_ENV: raw_accounts,
        }, count=count)
    except PrerequisiteUnavailable:
        raise PrerequisiteUnavailable(f"requires a controlled HTTPS issuer and {count} matching test accounts") from None
    if len({account.email.casefold() for account in accounts}) != count:
        raise PrerequisiteUnavailable(f"requires {count} distinct test accounts")
    return VerifiedInviteAccounts(
        NetworkProfile(org="e2e-verified-invite", issuer=issuer, client_id=CLIENT_AUDIENCE),
        Path(ca_file).resolve(), accounts,
    )


def start_bootstrap_daemon_for_login(daemon: Any, *, timeout: float = 30.0) -> Any:
    """Launch an isolated ownerless bootstrap daemon with pinned forwarding env before login."""

    return _start_bootstrap_daemon_impl(daemon, failure_cls=ScenarioFailure, timeout=timeout)


def staging_login_account(
    daemon: Any,
    profile: NetworkProfile,
    binary: str,
    account: StagingAccount,
    *,
    checked_result_fn: Callable[[subprocess.CompletedProcess[str], str], dict[str, Any]],
    approve_fn: Callable[..., None] = approve_device_code,
    protected: set[str] | None = None,
    derp: Mapping[str, Any] | None = None,
    keep_running: bool = False,
    fixture_node_id: str | None = None,
    protect_identity: bool = True,
) -> LoggedInIdentity:
    """Authenticate each isolated fixture home once and check its identity on reuse."""

    fixtures = active_fixture_run()
    if fixtures is not None:
        previous = fixtures.identities.get(daemon.root)
        if previous is not None:
            return _reuse_staging_identity(daemon, profile, account, previous, protected=protected if protect_identity else None)
        if daemon.root in fixtures.attempted:
            raise ScenarioFailure(
                "fixture home already attempted login", step="login", item="fixture-home",
                code="STAGING_FIXTURE_LOGIN_INCOMPLETE",
            )
        if daemon.root in fixtures.reused_homes or (daemon.root / "home").exists():
            raise ScenarioFailure(
                "fixture home has no verified login from this run", step="login", item="fixture-home",
                code="STAGING_FIXTURE_LOGIN_INCOMPLETE",
            )
        fixtures.attempted.add(daemon.root)
    with staging_device_flow_slot():
        started = time.monotonic()
        identity = _fresh_staging_login_account(
            daemon, profile, binary, account, checked_result_fn=checked_result_fn,
            approve_fn=approve_fn, protected=protected, derp=derp, keep_running=keep_running,
            fixture_node_id=fixture_node_id, protect_identity=protect_identity,
        )
        if fixtures is not None:
            fixtures.identities[daemon.root] = identity
            fixtures.login_windows[daemon.root] = (started, time.monotonic())
    return identity


def _reuse_staging_identity(
    daemon: Any, profile: NetworkProfile, account: StagingAccount, previous: LoggedInIdentity,
    *, protected: set[str] | None,
) -> LoggedInIdentity:
    snapshot, device, subject = read_onboarding_identity(daemon.root / "home")
    if (
        previous.account_index != account.index or snapshot.issuer != profile.issuer
        or snapshot.owner != previous.owner or snapshot.user_id != previous.user_id
        or device is None or subject is None or device.device_id != previous.device_id
        or device.owner != previous.owner or subject.user_id != previous.user_id
        or subject.issuer != profile.issuer
    ):
        raise ScenarioFailure(
            "reused fixture home did not match its committed device and account",
            step="login", item="fixture-home", code="IDENTITY_MISMATCH",
        )
    daemon.use_committed_tailcat_identity(snapshot.owner, snapshot.user_id, profile.issuer)
    daemon.node_id = device.device_id
    daemon.env["MOBE_NODE_ID"] = device.device_id
    fixtures = active_fixture_run()
    if fixtures is not None:
        fixtures.pending_clean_checks.add(daemon.root)
    if protected is not None:
        protected.update(previous.secret_literals())
    return previous


def _fresh_staging_login_account(
    daemon: Any, profile: NetworkProfile, binary: str, account: StagingAccount,
    *, checked_result_fn: Callable[[subprocess.CompletedProcess[str], str], dict[str, Any]],
    approve_fn: Callable[..., None], protected: set[str] | None, derp: Mapping[str, Any] | None,
    keep_running: bool, fixture_node_id: str | None = None, protect_identity: bool = True,
) -> LoggedInIdentity:
    home = daemon.root / "home"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    net_dir = home / "net"
    net_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    net_dir.chmod(0o700)
    (daemon.root / "state").mkdir(mode=0o700, parents=True, exist_ok=True)
    write_profile(profile, mobe_home=home)
    for stale_key in (
        "MOBE_OWNER",
        "MOBE_USER_ID",
        "MOBE_ZENOH_CONNECT",
        "MOBE_FORWARDING_COMMAND",
        "MOBE_FORWARDING_UP",
    ):
        daemon.env.pop(stale_key, None)
    if fixture_node_id is None:
        login_node_id = mint_node_id(home)
    else:
        login_node_id = fixture_node_id
        with node_id_path(home).open("x", encoding="utf-8") as stream:
            stream.write(login_node_id + "\n")
    daemon.node_id = login_node_id
    zenoh_sock = net_dir / "zenoh.sock"
    daemon.env.update(
        HOME=str(daemon.root),
        XDG_CONFIG_HOME=str(daemon.root / "config"),
        XDG_CACHE_HOME=str(daemon.root / "cache"),
        XDG_STATE_HOME=str(daemon.root / "local-state"),
        MOBE_TAILCAT_BINARY=binary,
        MOBE_INIT_READY_TIMEOUT="90",
        MOBE_FORWARDING="on",
        MOBE_ZENOH_LISTEN=f"unixsock-stream/{zenoh_sock}",
        MOBE_FORWARDING_INBOUND_TARGET=f"unix:{zenoh_sock}",
        MOBE_NETWORK_ISOLATED="0",
        MOBE_PEER_DISCOVERY="0",
        MOBE_ZENOH_GOSSIP="0",
        MOBE_USAGE_DISABLE="1",
        MOBE_NODE_ID=login_node_id,
    )
    if derp is not None:
        daemon.env["MOBE_TAILCAT_DERP"] = json.dumps(dict(derp), separators=(",", ":"))
        start_bootstrap_daemon_for_login(daemon)
    argv = [str(daemon.executable), "login", "--no-open", "--json"]
    approval_errors: list[BaseException] = []
    approved_once = [False]
    challenge_seen = [False]
    approval_done = [False]

    def consume_challenge(stream: Any) -> None:
        if stream is None:
            return
        for raw_line in stream:
            try:
                event = json.loads(raw_line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("event") != "device":
                continue
            challenge_seen[0] = True
            uri = event.get("verificationUri")
            user_code = event.get("userCode")
            if isinstance(user_code, str) and user_code and protected is not None:
                protected.add(user_code)
            if isinstance(uri, str) and uri and protected is not None:
                protected.add(uri)
            if approved_once[0]:
                continue
            if not isinstance(uri, str) or not isinstance(user_code, str) or not user_code:
                approval_errors.append(
                    ScenarioFailure(
                        f"accounts[{account.index}] missing device verification challenge",
                        step="login",
                        item=f"accounts[{account.index}].challenge",
                        code="INVALID_DEVICE_CHALLENGE",
                    )
                )
                return
            parts = urlsplit(uri)
            origin = _canonical_https_origin(
                f"{parts.scheme}://{parts.hostname}"
                + (f":{parts.port}" if parts.port is not None else "")
                if parts.scheme == "https" and parts.hostname
                else ""
            )
            if origin != profile.issuer or parts.username is not None or parts.password is not None:
                approval_errors.append(
                    PrerequisiteUnavailable(
                        f"accounts[{account.index}] verification URI origin mismatch"
                    )
                )
                return
            approved_once[0] = True
            try:
                approve_fn(
                    profile.issuer,
                    account,
                    user_code,
                    account_index=account.index,
                )
            except BaseException as error:
                approval_errors.append(error)
            else:
                approval_done[0] = True

    login_succeeded = False
    try:
        with TemporaryFile(mode="w+t", encoding="utf-8", dir=daemon.root) as stdout:
            with subprocess.Popen(
                argv,
                env=daemon.env,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            ) as process:
                reader = Thread(target=consume_challenge, args=(process.stderr,), daemon=True)
                reader.start()
                timed_out = False
                status = -1
                try:
                    deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
                    while process.poll() is None:
                        if approval_errors:
                            process.terminate()
                            break
                        if time.monotonic() >= deadline:
                            process.kill()
                            timed_out = True
                            break
                        time.sleep(0.1)
                    if not timed_out:
                        status = process.wait(timeout=10)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    reader.join(timeout=5)
            if timed_out:
                raise ScenarioFailure(
                    f"accounts[{account.index}] login timed out",
                    step="login",
                    item=f"accounts[{account.index}].timeout",
                    code="LOGIN_TIMEOUT",
                    detail=format_login_timeout_detail(
                        challenge_seen=challenge_seen[0],
                        approval_done=approval_done[0],
                    ),
                )
            stdout.seek(0)
            completed = subprocess.CompletedProcess(argv, status, stdout.read())

        if approval_errors:
            raise approval_errors[0]
        try:
            result = checked_result_fn(completed, "auth.login.begin")
        except AssertionError:
            failure_cls = (
                RegistryFatalFailure
                if is_login_registry_unavailable(completed.stdout)
                else ScenarioFailure
            )
            raise failure_cls(
                f"accounts[{account.index}] login failed",
                step="login",
                item=f"accounts[{account.index}].login",
                code="LOGIN_FAILED",
                detail=format_login_failure_detail(
                    completed.stdout,
                    completed.returncode,
                    challenge_seen=challenge_seen[0],
                    approval_done=approval_done[0],
                ),
            ) from None

        identity, reported_device = result.get("identity"), result.get("device")
        snapshot, device, subject = read_onboarding_identity(home)
        if (
            not isinstance(identity, dict)
            or identity.get("status") != "authenticated"
            or identity.get("committed") is not True
            or identity.get("issuer") != profile.issuer
            or snapshot.issuer != profile.issuer
            or identity.get("owner") != snapshot.owner
            or not isinstance(reported_device, dict)
            or reported_device.get("ready") is not True
            or reported_device.get("deviceId") != login_node_id
            or device is None
            or device.device_id != login_node_id
            or subject is None
            or snapshot.owner != device.owner
        ):
            raise ScenarioFailure(
                f"accounts[{account.index}] login receipt and committed identity disagree",
                step="login",
                item=f"accounts[{account.index}].identity",
                code="IDENTITY_MISMATCH",
            )
        daemon.node_id = device.device_id
        daemon.env.update(
            MOBE_NODE_ID=device.device_id,
            MOBE_OWNER=snapshot.owner,
            MOBE_USER_ID=snapshot.user_id,
        )
        if keep_running:
            use_committed = getattr(daemon, "use_committed_tailcat_identity", None)
            if callable(use_committed):
                use_committed(snapshot.owner, snapshot.user_id, profile.issuer)
        else:
            daemon.stop()
            reap_bootstrap_daemon(daemon)
            daemon.wait_stopped()
        login_succeeded = True
        logged = LoggedInIdentity(
            account_index=account.index,
            owner=snapshot.owner,
            user_id=snapshot.user_id,
            device_id=device.device_id,
            device=device,
        )
        if protected is not None and protect_identity:
            protected.update(logged.secret_literals())
        return logged
    finally:
        if not login_succeeded:
            try:
                daemon.stop()
            except Exception:
                pass
            reap_bootstrap_daemon(daemon)
            try:
                daemon.wait_stopped()
            except Exception:
                pass


def classify_s1_join_error(code: str, *, item: str = "org.request") -> SegmentVerdict:
    """Classify an S1 same-account join rejection as a hard FAIL (KP-365 exemption removed)."""

    normalized = code or "UNCLASSIFIED"
    detail = "kp365-regression" if normalized == "MEMBER_CONFLICT" else "unexpected-join-failure"
    return SegmentVerdict(
        segment="S1",
        status="FAIL",
        step="join",
        item=item,
        code=normalized,
        detail=detail,
    )


def blocked_for_prerequisite(segment: str, prerequisite: str, *, reason: str = "") -> SegmentVerdict:
    """Build a BLOCKED verdict for a segment whose prerequisite did not pass."""

    detail = f"prerequisite={prerequisite}"
    if reason:
        detail = f"{detail} {reason}"
    return SegmentVerdict(
        segment=segment,
        status="BLOCKED",
        step="precondition",
        item=prerequisite,
        code="PREREQUISITE_UNMET",
        detail=detail,
    )


def redact_text(text: str, forbidden: Iterable[str]) -> str:
    """Scrub any known sensitive literals and credential patterns from text."""

    cleaned = _BEARER_OR_INVITE_RE.sub("[redacted]", text)
    ordered = sorted({item for item in forbidden if isinstance(item, str) and len(item) >= 3}, key=len, reverse=True)
    for token in ordered:
        if token in cleaned:
            cleaned = cleaned.replace(token, "[redacted]")
    return cleaned


def redact_structure(value: Any, forbidden: Iterable[str]) -> Any:
    """Recursively redact every string inside a JSON-compatible structure."""

    tokens = tuple(sorted({item for item in forbidden if isinstance(item, str) and len(item) >= 3}, key=len, reverse=True))

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            return redact_text(node, tokens)
        if isinstance(node, dict):
            return {redact_text(str(k), tokens): _walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return [_walk(item) for item in node]
        return node

    return _walk(value)


def format_result_line(verdict: SegmentVerdict, *, forbidden: Iterable[str] = ()) -> str:
    """Render one canonical RESULT <segment> <status> ... line."""

    parts = [f"RESULT {verdict.segment} {verdict.status}"]
    if verdict.step:
        parts.append(f"step={verdict.step}")
    if verdict.item:
        parts.append(f"item={verdict.item}")
    if verdict.code:
        parts.append(f"code={verdict.code}")
    if verdict.elapsed_seconds is not None:
        parts.append(f"elapsed={verdict.elapsed_seconds:.2f}s")
    if verdict.detail:
        parts.append(verdict.detail)
    return redact_text(" ".join(parts), forbidden)


def compute_exit_code(verdicts: Sequence[SegmentVerdict]) -> int:
    """Return 0 only when every segment is PASS, 1 on any FAIL, and 3 on BLOCKED without FAIL."""

    if not verdicts:
        return 1
    if any(v.status == "FAIL" or v.status.startswith("FAIL(") for v in verdicts):
        return 1
    if any(v.status == "BLOCKED" for v in verdicts):
        return 3
    if all(v.status == "PASS" for v in verdicts):
        return 0
    return 1


def read_membership_store(home: Path) -> dict[str, Any]:
    """Read the isolated home's sidecar membership.json store if present."""

    path = home / "tailnet" / "membership.json"
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def inspect_local_membership_state(
    home: Path,
    ps_snapshot: Mapping[str, Any],
    *,
    space_id: str | None = None,
    registered_peer_device_id: str | None = None,
    registered_peer_derived_keys: Iterable[str] = (),
) -> dict[str, Any]:
    """Derive secret-free membership probes from daemon.status and membership.json."""

    forwarding = ps_snapshot.get("forwarding")
    forwarding_map = forwarding if isinstance(forwarding, Mapping) else {}
    readiness = forwarding_map.get("readiness")
    readiness_map = readiness if isinstance(readiness, Mapping) else {}
    slots = forwarding_map.get("slots")
    slots_map = slots if isinstance(slots, Mapping) else {}
    assigned = slots_map.get("assigned")
    peers = forwarding_map.get("peers")

    store = read_membership_store(home)
    raw_tailnets = store.get("tailnets")
    tailnets = raw_tailnets if isinstance(raw_tailnets, dict) else {}

    roster_present = False
    tailnet_row: dict[str, Any] | None = None
    if space_id is not None:
        candidate = tailnets.get(space_id)
        if isinstance(candidate, dict):
            roster_present = True
            tailnet_row = candidate
    else:
        roster_present = len(tailnets) > 0

    member_ready = readiness_map.get("member") is True
    if tailnet_row is not None and tailnet_row.get("closed") is True:
        member_ready = False

    wanted_keys = {k for k in registered_peer_derived_keys if isinstance(k, str) and k}
    peer_admitted = False
    if member_ready and tailnet_row is not None:
        raw_members = tailnet_row.get("members")
        member_values = (
            raw_members.values()
            if isinstance(raw_members, dict)
            else raw_members
            if isinstance(raw_members, list)
            else ()
        )
        for member in member_values:
            if not isinstance(member, dict) or member.get("state") != "active":
                continue
            if registered_peer_device_id and member.get("deviceId") == registered_peer_device_id:
                peer_admitted = True
                break
            by_server = member.get("clientPublicByServer")
            if wanted_keys and isinstance(by_server, dict) and any(
                val in wanted_keys for val in by_server.values()
            ):
                peer_admitted = True
                break

    return {
        "tailnetCount": len(tailnets),
        "rosterPresent": roster_present,
        "memberReady": member_ready,
        "assignedSlotCount": len(assigned) if isinstance(assigned, list) else 0,
        "candidateCount": len(peers) if isinstance(peers, list) else 0,
        "registeredPeerAdmitted": peer_admitted,
    }


def read_authority_member_state(home: Path, space_id: str, device_id: str) -> str:
    """Return 'active', 'revoked', or 'absent' for device_id in authority's membership.json."""

    store = read_membership_store(home)
    tailnets = store.get("tailnets")
    if not isinstance(tailnets, dict):
        return "absent"
    tailnet = tailnets.get(space_id)
    if not isinstance(tailnet, dict):
        return "absent"
    raw_members = tailnet.get("members")
    if isinstance(raw_members, dict):
        row = raw_members.get(device_id)
    elif isinstance(raw_members, list):
        row = next(
            (item for item in raw_members if isinstance(item, dict) and item.get("deviceId") == device_id),
            None,
        )
    else:
        row = None
    if not isinstance(row, dict):
        return "absent"
    state = row.get("state")
    if state == "active":
        return "active"
    if state in ("tombstone", "revoked"):
        return "revoked"
    return "absent"


def extract_peer_derived_keys(home: Path, space_id: str, device_id: str) -> tuple[str, ...]:
    """Read a member's derived client keys from membership.json for local admission comparison."""

    store = read_membership_store(home)
    tailnets = store.get("tailnets")
    if not isinstance(tailnets, dict):
        return ()
    tailnet = tailnets.get(space_id)
    if not isinstance(tailnet, dict):
        return ()
    members = tailnet.get("members")
    row = members.get(device_id) if isinstance(members, dict) else None
    if not isinstance(row, dict):
        return ()
    by_server = row.get("clientPublicByServer")
    if not isinstance(by_server, dict):
        return ()
    return tuple(val for val in by_server.values() if isinstance(val, str) and val)


def assert_joined_membership_control(
    home: Path,
    ps_snapshot: Mapping[str, Any],
    *,
    space_id: str,
    registered_peer_device_id: str,
    registered_peer_derived_keys: Iterable[str] = (),
    baseline_tailnet_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Positive control: verify inspect_local_membership_state reads joined state as true."""

    state = inspect_local_membership_state(
        home,
        ps_snapshot,
        space_id=space_id,
        registered_peer_device_id=registered_peer_device_id,
        registered_peer_derived_keys=registered_peer_derived_keys,
    )
    baseline_set = {tid for tid in baseline_tailnet_ids if isinstance(tid, str) and tid}
    store = read_membership_store(home)
    raw_tailnets = store.get("tailnets")
    tailnets = raw_tailnets if isinstance(raw_tailnets, dict) else {}
    added_count = len(set(tailnets.keys()) - baseline_set) if baseline_set else state["tailnetCount"]
    state["addedTailnetCount"] = added_count
    count_ok = added_count == 1 if baseline_set else state.get("tailnetCount") == 1
    checks: tuple[tuple[str, bool], ...] = (
        ("tailnetCount", count_ok),
        ("rosterPresent", state.get("rosterPresent") is True),
        ("memberReady", state.get("memberReady") is True),
        ("registeredPeerAdmitted", state.get("registeredPeerAdmitted") is True),
    )
    for field_name, passed in checks:
        if not passed:
            raise PrerequisiteUnavailable(f"probe-control.{field_name} did not read joined state", item=f"probe-control.{field_name}")
    return state


def assert_authority_member_active_control(authority_home: Path, space_id: str, device_id: str) -> str:
    """Positive control: verify read_authority_member_state reads 'active' before leave."""

    state = read_authority_member_state(authority_home, space_id, device_id)
    if state != "active":
        raise PrerequisiteUnavailable("probe-control.authority-member-state did not read active", item="probe-control.authority-member-state")
    return state
