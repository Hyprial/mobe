"""E2E-R2: group members with two accounts, real daemons and two browsers (#2132, #2433).

Decisions:

* The sign-in service is an input: ``MOBE_E2E_ISSUER``, ``MOBE_E2E_CA_FILE`` and ``MOBE_E2E_ACCOUNTS_FILE``, as for the
  invitation runners. The service and its data are disposable, so nothing on it is cleaned up afterwards.
* Without a model key no Agent is started. The two question items are then NOT_RUN, never PASS.
* The model key leaves the environment before any child process starts. It is written once, on the standard input of
  ``mobe agent secret set``, and granted to the one Agent of this run. The daemon environment, the browser and the
  other account never receive it. The home that holds it is a temporary directory.
* Videos are kept only when no protected string appeared on a page. With a recipient certificate they are encrypted to
  it before they reach the artifact directory. Plain videos need ``--plain-video`` and are refused on a hosted runner.
* Whether a first private message shows in the recent list by itself is recorded and does not decide the verdict.
* After the removal, that member's daemon must refuse a group message, before and after it restarts, and the group must
  hold no new entry and none of the texts tried. The member stays in the organisation. These decide the verdict.
* CONVERSATION_NOT_FOUND alone would also fit a device that lost its copies. So the same member stays in a second group:
  that group must be there and take a message next to each refusal, and come back after the restart.
* This shows that no path a member has leads into the group. It does not send forged frames past the member's own daemon;
  the tests of group sharing cover the owner's check on those.
* Whether the member's page and daemon also say that the member was removed is recorded and does not decide it (#2693).
* A failure's traceback goes to standard error only with ``--plain-video``, so a hosted log never holds it. Address
  fragments and the names, addresses and secrets of the run are cut out first.
* The artifact directory must be empty or absent, and never part of a mobe home.
* ``MOBE_E2E_SIGNIN_STAND_IN=1`` says that the sign-in service is a stand-in. The report and the opening card of each
  video repeat it, together with the tested commit. The runner takes the caller's word for it, and does not check which
  service answers.
* Pages are searched for the accounts, the short host name, the service address and the secrets of this run. Other
  private text is not recognised, so somebody still has to watch a video before it is passed on.
* The report names steps, counts and video seconds. It never holds a name, an address, a message or a model answer.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import traceback
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

if (siblings := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, siblings)

from mobe.kernel import RequestPortError, ipc_errors

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint, resolve_mobe, short_temp_root
from _deepseek import API_KEY_ENV, MODEL, PROVIDER
from _org_network_membership_auth import PrerequisiteUnavailable, SegmentVerdict, load_verified_invite_accounts
from _org_network_membership_device_start import configure_and_start_daemon
from _org_network_membership_gui_bridge import (
    REPO_ROOT, _unique_object_pairs, build_browser_child_env, invoke_browser_acceptance, start_isolated_gui_host,
    stop_gui_host,
)
from _org_network_membership_probes import (
    TAILCAT, ScenarioTimeout, daemon_request, join_via_org_request, stop_daemons, wait_until,
)
from _tailcat_isolation import require_tailcat_forwarding_isolation

SCRIPT = REPO_ROOT / "gui/scripts/group-members-acceptance.mjs"
RECIPIENT_ENV = "MOBE_E2E_RECORDING_CERTIFICATE"
STAND_IN_ENV = "MOBE_E2E_SIGNIN_STAND_IN"
RECORDING = "recording.cms"
AGENT = "Code"
TITLE = "示例服务群"
LATE = "移除后直接向后台发出。"
LATE_PAGES = ("移除后从旧页面发出。", "移除后重新打开再发。")
THINGS = ("茶杯", "雨伞", "台灯", "书签", "钥匙", "围巾")
QUESTIONS = ("10", "10B")
ITEMS = ("04", "05", "06", "07", "09", "10", "10B", "T5", "R1", "R2", "REMOVE")
CLOCKS = ("startA", "endA", "startB", "endB")
STEP = re.compile(r"input|browser|open[AB]|organisation|cleanup|complete|" + "|".join(ITEMS))
BROWSER_SECONDS = 900.0


def require(condition: object) -> None:
    if not condition:
        raise AssertionError("group member evidence incomplete")


def take_settings() -> tuple[str, str]:
    """Remove the key and the certificate from the environment, before anything else runs."""
    return os.environ.pop(API_KEY_ENV, "").strip(), os.environ.pop(RECIPIENT_ENV, "").strip()


def check_settings(key: str, encoded: str) -> tuple[str, bytes | None]:
    """Refuse a certificate that cannot encrypt the videos."""
    if not encoded:
        return key, None
    try:
        pem = base64.b64decode("".join(encoded.split()), validate=True)
        if not isinstance(x509.load_pem_x509_certificate(pem).public_key(), RSAPublicKey):
            raise ValueError
    except ValueError:
        raise PrerequisiteUnavailable("invalid certificate", item="RECORDING_CERTIFICATE_INVALID") from None
    return key, pem


def parse_report(text: str, *, segment: str, exit_code: int, answers: bool = True, **_: Any) -> tuple[SegmentVerdict, dict[str, Any]]:
    require(len(text.splitlines()) == 1)
    data = json.loads(text, object_pairs_hook=_unique_object_pairs)
    require(set(data) == {"status", "step", "leak", "video", "addRequests", "removeRequests", "items", "firstMessageListed",
                          "removedNotice", "lateSends"})
    status = data["status"]
    require({"PASS": 0, "FAIL": 1, "BLOCKED": 2}.get(status) == exit_code)
    require(isinstance(data["step"], str) and STEP.fullmatch(data["step"]))
    require(type(data["leak"]) is bool and type(data["video"]) is bool and not (data["leak"] and data["video"]))
    require(all(data[name] is None or type(data[name]) is bool for name in ("firstMessageListed", "removedNotice")))
    require(all(type(data[name]) is int and data[name] >= 0 for name in ("addRequests", "removeRequests")))
    require(set(data["items"]) == set(ITEMS))
    for row in data["items"].values():
        require(set(row) == {"status", *CLOCKS} and row["status"] in ("NOT_RUN", "PASS", "FAIL"))
        require(all(row[name] is None or type(row[name]) in (int, float) for name in CLOCKS))
    require(isinstance(data["lateSends"], list) and len(data["lateSends"]) <= 2)
    require(all(value in ("NO_BOX", "NOT_SENT", "NOT_LISTED", "REFUSED") for value in data["lateSends"]))
    if status == "PASS":
        require(data["step"] == "complete" and not data["leak"])
        require(all(row["status"] == ("PASS" if answers or item not in QUESTIONS else "NOT_RUN")
                    for item, row in data["items"].items()))
        require((data["addRequests"], data["removeRequests"]) == (1, 1) and len(data["lateSends"]) == 2)
    return SegmentVerdict(segment, status), data


def start_agent(daemon: Any, key: str, workspace: Path) -> str:
    """Create the one Agent of this run. With a key, give it the key as its own secret and start it."""
    created = daemon.command("agent", "create", "--name", AGENT, "--provider", PROVIDER, "--model", MODEL,
                             "--preferred-harness", "pi", "--json")["agent"]
    if not key:
        return created["agentId"]
    daemon.command("agent", "secret", "set", "--agent", AGENT, "--service", PROVIDER, "--field", API_KEY_ENV,
                   "--no-validate", "--json", stdin=key + "\n")
    daemon_request(daemon, "agent.secret.grant", {
        "actor": AGENT, "grantId": "group-members", "source": "agent-private", "entryId": PROVIDER,
        "fieldName": API_KEY_ENV, "environmentNames": [API_KEY_ENV], "revision": 1,
    })
    require(API_KEY_ENV not in daemon.env and key not in json.dumps(daemon.env))
    workspace.mkdir(mode=0o700)
    subprocess.run(["git", "init", "-q", str(workspace)], env=daemon.env, stdin=subprocess.DEVNULL,
                   capture_output=True, check=True, timeout=30)
    started = daemon.command("agent", "start", "pi", "--name", AGENT, "--headless", "--cwd", str(workspace),
                             "--provider", PROVIDER, "--model", MODEL, "--approve", "--json", timeout=180)
    require(started.get("running") is True)
    return created["agentId"]


def members(daemon: Any, account: str, group: str) -> set[str]:
    detail = daemon_request(daemon, "conversations.get", {"from": "user:" + account, "conversationId": group})
    return {row["memberId"] for row in detail["members"]}


def refused_post(daemon: Any, account: str, group: str) -> dict[str, str]:
    """How this device refuses a group message from its own account; empty while it cannot tell yet. Accepting one fails the run."""
    try:
        daemon_request(daemon, "conversations.post", {"from": "user:" + account, "conversationId": group,
                       "message": LATE, "summary": LATE, "idempotencyKey": str(uuid4()), "mentions": []})
    except ipc_errors.TransientDaemonError:
        return {}
    except RequestPortError as error:
        require(error.code in (ipc_errors.CONVERSATION_NOT_MEMBER, ipc_errors.CONVERSATION_NOT_FOUND))
        reason = error.data.get("reason") if isinstance(error.data, dict) else None
        return {"code": error.code, "reason": "removed" if reason == "removed" else ""}
    raise AssertionError("a removed member's message was accepted")


def entries(daemon: Any, account: str, group: str) -> list[tuple[str, str]]:
    page = daemon_request(daemon, "conversations.history",
                          {"from": "user:" + account, "conversationId": group, "limit": 100})
    require(page["nextCursor"] is None and page["entries"])
    rows = [(row["messageId"], row["message"]) for row in page["entries"]]
    require(not any(late in message for _, message in rows for late in (LATE, *LATE_PAGES)))
    return rows


def takes_post(daemon: Any, account: str, group: str) -> bool:
    """Whether this device holds the group and gets a message into it."""
    try:
        if "user:" + account not in members(daemon, account, group):
            return False
        return daemon_request(daemon, "conversations.post", {
            "from": "user:" + account, "conversationId": group, "message": "对照", "summary": "对照",
            "idempotencyKey": str(uuid4()), "mentions": []})["ok"] is True
    except ipc_errors.TransientDaemonError:
        return False
    except RequestPortError as error:
        if error.code == ipc_errors.CONVERSATION_NOT_FOUND:
            return False
        raise


def evidence_folder(raw: str) -> Path:
    """The artifact directory: empty or absent, and outside every mobe home, also through a link."""
    folder = Path(raw).resolve()
    homes = [Path.home() / ".mobe", *(Path(os.environ[name]) for name in ("MOBE_HOME",) if os.environ.get(name))]
    if any(folder.is_relative_to(home.resolve()) for home in homes):
        raise PrerequisiteUnavailable("the artifact directory is inside a mobe home", item="ARTIFACT_DIRECTORY_REFUSED")
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise PrerequisiteUnavailable("the artifact directory is not empty", item="ARTIFACT_DIRECTORY_REFUSED")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def redact(text: str, private: set[str]) -> str:
    text = re.sub(r"#[^\s\"')]+", "#…", text)
    for item in sorted((value for value in private if value), key=len, reverse=True):
        text = re.sub(re.escape(item), "…", text, flags=re.IGNORECASE)
    return text.replace(str(Path.home()), "~")


def keep_plain(videos: Path, output: Path, facts: dict[str, Any], private: set[str]) -> None:
    """Copy the two finished videos, and only when no page showed a protected string."""
    if facts.get("video") is True and facts.get("leak") is False:
        (output / "videos").mkdir(mode=0o700)
        for side in "AB":
            shutil.copyfile(videos / f"{side}.webm", output / "videos" / f"{side}.webm")
    if (videos / "error.txt").is_file():
        print(redact((videos / "error.txt").read_text(encoding="utf-8"), private), file=sys.stderr)


def keep_recording(videos: Path, certificate: bytes, root: Path, output: Path) -> dict[str, Any]:
    """Encrypt both videos to the recipient; only the encrypted file reaches the artifact directory."""
    plain, recipient, sealed = root / "recording.tar", root / "recipient.pem", root / RECORDING
    recipient.write_bytes(certificate)

    def anonymous(entry: tarfile.TarInfo) -> tarfile.TarInfo:
        entry.uid = entry.gid = entry.mtime = 0
        entry.uname = entry.gname = ""
        entry.mode = 0o600
        return entry

    with tarfile.open(plain, "w") as archive:
        for side in "AB":
            archive.add(videos / f"{side}.webm", arcname=f"{side}.webm", filter=anonymous)
    subprocess.run(["openssl", "cms", "-encrypt", "-binary", "-aes-256-cbc", "-outform", "DER", "-in", str(plain),
                    "-out", str(sealed), str(recipient)], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=300)
    shutil.move(sealed, output)
    return {"sha256": hashlib.sha256(plain.read_bytes()).hexdigest(), "bytes": plain.stat().st_size}


def roster(daemon: Any, space: str) -> set[str]:
    rows = daemon_request(daemon, "orgfs.members", {"spaceId": space})["members"]
    return {row["user"].removeprefix("user:") for row in rows}


def run_browsers(root: Path, daemons: Any, payload: dict[str, Any], protected: set[str], *, answers: bool):
    def report(text: str, **options: Any):
        return parse_report(text, **{**options, "answers": answers})

    with ExitStack() as hosts:
        urls = {}
        for side, daemon in zip("AB", daemons, strict=True):
            host = start_isolated_gui_host(daemon.executable, daemon, base_env=daemon.env, protected=protected)
            hosts.callback(stop_gui_host, host)
            urls["url" + side] = host.launch_url
        return invoke_browser_acceptance(
            SCRIPT, segment="group-members", browser_root=root / "browser", protected=protected,
            timeout=BROWSER_SECONDS, report_parser=report, require_chromium_pid=True,
            stdin_payload={**urls, **payload, "answers": answers},
        )


def exercise(root: Path, daemons: Any, identities: Any, accounts: Any, protected: set[str], evidence: dict[str, Any],
             key: str, certificate: bytes | None, plain: bool, output: Path, restart: Any,
             private: set[str]) -> None:
    a, b = daemons
    names = tuple(identity.owner for identity in identities)
    private.update(names)
    evidence["step"] = "create"
    space = str(uuid4())
    org = "group-" + space
    created = daemon_request(a, "org.create", {"spaceId": space, "name": "示例组织"}, timeout=90)
    require(created["spaceId"] == space and created["devicePublished"] is True)
    daemon_request(a, "org.request_policy.set", {"org": org, "accept": True}, timeout=30)
    evidence["step"] = "join"
    joined, _, code = join_via_org_request(b, daemon_request(a, "org.address", {"org": org})["address"])
    if not joined:
        raise RequestPortError(code or "JOIN_FAILED", "join failed")
    wait_until("both rosters", lambda: [roster(daemon, space) for daemon in daemons],
               lambda rows: all(row == set(names) for row in rows), timeout=180, step="group-join", item="roster")
    for daemon in daemons:
        daemon.command("org", "use", org, "--json")
    evidence["step"] = "agent"
    agent = start_agent(a, key, root / "workspace")
    evidence["step"] = "group"
    group = a.command("message", "group", "create", "--title", TITLE, "--member", AGENT, "--json")["conversationId"]
    first, second = secrets.SystemRandom().sample(THINGS, 2)
    device = socket.gethostname().split(".")[0]
    emails = tuple(account.email for account in accounts.accounts)
    hidden = sorted({*names, *emails, urlsplit(accounts.profile.issuer).netloc, device})
    videos = root / "videos"
    evidence["step"] = "browser"
    verdict, facts = run_browsers(root, daemons, {
        "nameA": names[0], "nameB": names[1], "emailA": emails[0], "emailB": emails[1], "host": device,
        "orgId": org, "groupId": group, "groupTitle": TITLE, "agentId": agent, "agentName": AGENT,
        "firstItem": first, "secondItem": second, "commit": evidence["sha"], "protected": hidden,
        "signInStandIn": evidence["signInStandIn"], "lateTexts": list(LATE_PAGES),
        "video": str(videos) if certificate or plain else None,
    }, protected, answers=bool(key))
    evidence["groupMembers"] = {name: facts[name] for name in (
        "status", "step", "leak", "video", "addRequests", "removeRequests", "items", "firstMessageListed",
        "removedNotice", "lateSends") if name in facts}
    if certificate and facts.get("video") is True:
        evidence["recording"] = keep_recording(videos, certificate, root, output / RECORDING)
    elif plain and videos.is_dir():
        keep_plain(videos, output, facts, private)
    if verdict.status == "BLOCKED":
        raise PrerequisiteUnavailable("browser unavailable", item="BROWSER_UNAVAILABLE")
    require(verdict.status == "PASS")
    evidence["step"] = "readback"
    require(members(a, names[0], group) == {"user:" + names[0], agent})
    before = entries(a, names[0], group)
    other = a.command("message", "group", "create", "--title", "对照群", "--member", AGENT, "--json")["conversationId"]
    daemon_request(a, "conversations.members.add", {
        "from": "user:" + names[0], "conversationId": other, "member": f"org/{org}/user:{names[1]}",
        "idempotencyKey": str(uuid4())})

    def still_shared() -> None:
        wait_until("the group this member is still in", lambda: takes_post(b, names[1], other), bool,
                   timeout=120, step="group-control", item="control-group")

    evidence["step"] = "control"
    still_shared()
    evidence["step"] = "refusal"

    def refusal() -> dict[str, str]:
        return wait_until("the refused message", lambda: refused_post(b, names[1], group), bool,
                          timeout=60, step="group-readback", item="removed-member")

    answers = [refusal()]
    evidence["step"] = "restart"
    restart()
    wait_until("the organisation after the restart", lambda: roster(b, space), lambda rows: rows == set(names),
               timeout=180, step="group-restart", item="roster")
    still_shared()
    answers.append(refusal())
    evidence["removedMemberAnswers"] = answers
    evidence["controlGroupKept"] = True
    evidence["step"] = "after-restart"
    require(entries(a, names[0], group) == before and members(a, names[0], group) == {"user:" + names[0], agent})


def run(accounts: Any, evidence: dict[str, Any], key: str, certificate: bytes | None, plain: bool, output: Path,
        private: set[str]) -> None:
    binary, relay_binary = (os.environ.get(name, "") for name in ("MOBE_TAILCAT_BINARY", "MOBE_TAILCAT_LABRELAY"))
    if not (binary and relay_binary and SCRIPT.is_file() and shutil.which("node")):
        raise PrerequisiteUnavailable("binaries missing", item="BINARIES_MISSING")
    if key and not shutil.which("pi"):
        raise PrerequisiteUnavailable("pi unavailable", item="AGENT_RUNTIME_MISSING")
    accounts.require_reachable()
    resolution = resolve_mobe()
    require(resolution.src_dir == REPO_ROOT)
    evidence["sha"] = resolution.tree_head
    protected = {value for account in accounts.accounts for value in account.secret_literals()} | ({key} if key else set())
    private.update(protected, (account.email for account in accounts.accounts),
                   (urlsplit(accounts.profile.issuer).netloc, socket.gethostname().split(".")[0]))

    def expired(_signum: int, _frame: Any) -> None:
        raise ScenarioTimeout("group members deadline or stop request")

    signal.signal(signal.SIGALRM, expired)
    signal.signal(signal.SIGTERM, expired)
    signal.alarm(1800)
    daemons: list[Any] = []
    identities: list[Any] = []
    with tempfile.TemporaryDirectory(prefix="gm-", dir=short_temp_root()) as temp:
        root = Path(temp)
        relay, derp = TAILCAT["_start_labrelay"](relay_binary)
        try:
            for index, slot in enumerate("ab"):
                evidence["step"] = "login"
                listen = free_tcp_endpoint()
                daemon = IsolatedDaemon(resolution.path, root / slot, slot, listen=listen, tailcat_forwarding=True)
                daemon.env.update(build_browser_child_env(daemon.root / "os"))
                daemon.env.update(MOBE_SERVICE_AUTOINSTALL="0", MOBE_DAEMON_AUTOSTART="0")
                daemons.append(daemon)
                identity = accounts.login(daemon, index, binary, derp, protected=protected, keep_running=True)
                configure_and_start_daemon(daemon, identity, listen=listen, binary=binary, derp=derp,
                                           issuer=accounts.profile.issuer, protected=protected)
                require_tailcat_forwarding_isolation(daemon)
                identities.append(identity)

            def restart() -> None:
                daemons[1].stop()
                daemons[1].wait_stopped(60)
                daemons[1].start()

            exercise(root, daemons, identities, accounts, protected, evidence, key, certificate, plain, output, restart,
                     private)
        finally:
            private.update(protected)
            signal.alarm(0)
            stop_daemons(daemons[::-1])
            for daemon in daemons:
                daemon.wait_stopped()
            TAILCAT["_stop_labrelay"](relay)


def main(argv: Any = ()) -> int:
    evidence: dict[str, Any] = {"step": "preflight", "status": "BLOCKED"}
    private: set[str] = set()
    plain = "--plain-video" in argv
    try:
        output = evidence_folder(os.environ["MOBE_E2E_ARTIFACTS"])
        if set(argv) - {"--plain-video"} or os.environ.get(STAND_IN_ENV, "1") != "1":
            raise PrerequisiteUnavailable("unknown argument or stand-in setting", item="ARGUMENTS_INVALID")
    except PrerequisiteUnavailable as error:
        print(json.dumps({**evidence, "code": error.item}, sort_keys=True))
        return 2
    try:
        key, encoded = take_settings()
        if plain and os.environ.get("GITHUB_ACTIONS") == "true":
            raise PrerequisiteUnavailable("plain video on a hosted runner", item="PLAIN_VIDEO_REFUSED")
        key, certificate = check_settings(key, encoded)
        evidence["answers"] = bool(key)
        evidence["signInStandIn"] = os.environ.get(STAND_IN_ENV) == "1"
        run(load_verified_invite_accounts(os.environ, count=2), evidence, key, certificate, plain, output, private)
        evidence.update(status="PASS", step="complete")
    except PrerequisiteUnavailable as error:
        evidence["code"] = error.item or "SETUP_INVALID"
        print(f"BLOCKED {error}", file=sys.stderr)
    except Exception as error:
        evidence["status"] = "FAIL"
        code = getattr(error, "code", None)
        evidence["code"] = code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", code) else "FAILED"
        evidence["error"] = type(error).__name__
        if plain:
            print(redact(traceback.format_exc(), private), file=sys.stderr)
    text = json.dumps(evidence, sort_keys=True, ensure_ascii=False)
    (output / "result.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[evidence["status"]]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
