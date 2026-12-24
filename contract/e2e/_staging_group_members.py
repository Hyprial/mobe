"""Group member management on staging: two accounts, one Agent with a real model, clicks in two browsers (#2433).

Decisions:

* The scenario reuses the login, organisation, cleanup and recovery of ``run-staging-user-dm.py`` and replaces only
  what happens after both accounts are members.
* The model key leaves the environment before any child process starts. It is written once, on the standard input of
  ``mobe agent secret set``, and granted to the one Agent of this run. The daemon environment, the browser and the
  other account never receive it. The home that holds it is a temporary directory.
* Videos are kept only when a recipient certificate was given and no protected string appeared on a page. They are
  encrypted to that certificate before they reach the artifact directory; plain videos stay in the temporary root.
  The certificate must hold an RSA key, which is what the encryption needs, so a wrong one stops the run at the start.
* Whether a first private message shows in the recent list by itself is recorded and does not decide the verdict.
* Whether staging issues a verified invitation is a separate observation. It records an outcome and a public code,
  does not decide the verdict, and says nothing about joining with such an invitation.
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
import socket
import subprocess
import tarfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from mobe.kernel import RequestPortError, ipc_errors

from _deepseek import API_KEY_ENV, MODEL, PROVIDER
from _org_network_membership_auth import PrerequisiteUnavailable, SegmentVerdict
from _org_network_membership_gui_bridge import (
    REPO_ROOT, _unique_object_pairs, invoke_browser_acceptance, start_isolated_gui_host, stop_gui_host,
)
from _org_network_membership_probes import ScenarioFailure, daemon_request, join_via_org_request, wait_until

SCRIPT = REPO_ROOT / "gui/scripts/group-members-acceptance.mjs"
RECIPIENT_ENV = "MOBE_E2E_RECORDING_CERTIFICATE"
RECORDING = "recording.cms"
AGENT = "Code"
TITLE = "示例服务群"
THINGS = ("茶杯", "雨伞", "台灯", "书签", "钥匙", "围巾")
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
    """Refuse to start without a key or with a certificate that cannot encrypt the videos."""
    if not key:
        raise PrerequisiteUnavailable("model key missing", item="MODEL_KEY_MISSING")
    if not encoded:
        return key, None
    try:
        pem = base64.b64decode("".join(encoded.split()), validate=True)
        if not isinstance(x509.load_pem_x509_certificate(pem).public_key(), RSAPublicKey):
            raise ValueError
    except ValueError:
        raise PrerequisiteUnavailable("invalid certificate", item="RECORDING_CERTIFICATE_INVALID") from None
    return key, pem


def parse_report(text: str, *, segment: str, exit_code: int, **_: Any) -> tuple[SegmentVerdict, dict[str, Any]]:
    require(len(text.splitlines()) == 1)
    data = json.loads(text, object_pairs_hook=_unique_object_pairs)
    require(set(data) == {"status", "step", "leak", "video", "addRequests", "removeRequests", "items", "firstMessageListed"})
    status = data["status"]
    require({"PASS": 0, "FAIL": 1, "BLOCKED": 2}.get(status) == exit_code)
    require(isinstance(data["step"], str) and STEP.fullmatch(data["step"]))
    require(type(data["leak"]) is bool and type(data["video"]) is bool and not (data["leak"] and data["video"]))
    require(data["firstMessageListed"] is None or type(data["firstMessageListed"]) is bool)
    require(all(type(data[name]) is int and data[name] >= 0 for name in ("addRequests", "removeRequests")))
    require(set(data["items"]) == set(ITEMS))
    for row in data["items"].values():
        require(set(row) == {"status", *CLOCKS} and row["status"] in ("NOT_RUN", "PASS", "FAIL"))
        require(all(row[name] is None or type(row[name]) in (int, float) for name in CLOCKS))
    if status == "PASS":
        require(data["step"] == "complete" and not data["leak"])
        require(all(row["status"] == "PASS" for row in data["items"].values()))
        require((data["addRequests"], data["removeRequests"]) == (1, 1))
    return SegmentVerdict(segment, status), data


def start_agent(daemon: Any, key: str, workspace: Path) -> str:
    """Create the one Agent of this run, give it the key as its own secret, and start it."""
    created = daemon.command("agent", "create", "--name", AGENT, "--provider", PROVIDER, "--model", MODEL,
                             "--preferred-harness", "pi", "--json")["agent"]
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


def left(daemon: Any, account: str, group: str) -> bool:
    """True when this device no longer counts its own account as a member."""
    try:
        return "user:" + account not in members(daemon, account, group)
    except RequestPortError as error:
        return error.code == ipc_errors.CONVERSATION_NOT_MEMBER


def observe_invitation(daemon: Any, org: str, protected: set[str]) -> dict[str, Any]:
    try:
        result = daemon_request(daemon, "org.invite", {"org": org, "verifyAccount": True}, timeout=60.0)
    except RequestPortError as error:
        code = error.code if isinstance(error.code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", error.code) else None
        return {"status": "REFUSED", "code": code or "UNCLASSIFIED"}
    except (ScenarioFailure, ipc_errors.TransientDaemonError, OSError):
        return {"status": "UNKNOWN", "code": None}
    link = result.get("link")
    if not isinstance(link, str) or not link:
        return {"status": "INVALID", "code": None}
    protected.update(value for key, value in result.items() if key in ("link", "deepLink", "command", "invite")
                     and isinstance(value, str))
    return {"status": "ISSUED" if link.startswith("mobe://join#v4.") else "INVALID", "code": None}


def keep_recording(videos: Path, certificate: bytes, root: Path, output: Path) -> dict[str, Any]:
    """Encrypt both videos to the recipient; only the encrypted file reaches the artifact directory."""
    plain, recipient, sealed = root / "recording.tar", root / "recipient.pem", root / RECORDING
    recipient.write_bytes(certificate)
    with tarfile.open(plain, "w") as archive:
        for side in "AB":
            archive.add(videos / f"{side}.webm", arcname=f"{side}.webm")
    subprocess.run(["openssl", "cms", "-encrypt", "-binary", "-aes-256-cbc", "-outform", "DER", "-in", str(plain),
                    "-out", str(sealed), str(recipient)], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=300)
    shutil.move(sealed, output)
    return {"sha256": hashlib.sha256(plain.read_bytes()).hexdigest(), "bytes": plain.stat().st_size}


def scenario(dm: Any, config: Any, key: str, certificate: bytes | None):
    """Return the replacement for the private-message exercise."""

    evidence_directory = Path(os.environ["MOBE_E2E_ARTIFACTS"])

    def exercise(stack, root, daemons, identities, issuer, protected, evidence, presence, checkpoint):
        a, b = daemons
        protected.add(key)
        if not SCRIPT.is_file():
            raise PrerequisiteUnavailable("browser runner unavailable", item="BROWSER_UNAVAILABLE")
        if not shutil.which("pi", path=a.env["PATH"]):
            raise PrerequisiteUnavailable("pi unavailable", item="AGENT_RUNTIME_MISSING")
        uids = tuple("u." + identity.user_id for identity in identities)
        name = "group-" + secrets.token_hex(8)
        evidence["step"] = "create"
        space, address, remove = dm.create_org(stack, a, name, identities[1].owner, presence, evidence, checkpoint)
        evidence["step"] = "join"
        joined, _, code = join_via_org_request(b, address)
        if not joined:
            raise RequestPortError(code or "JOIN_FAILED", "join failed")
        evidence["admitted"] = True
        names = wait_until("both active rosters", lambda: dm.verify_pair(daemons, space, name, uids), bool,
                           timeout=180, step="group-join", item="roster")
        require(names == tuple(identity.owner for identity in identities))
        org = "group-" + space
        for daemon in daemons:
            daemon.command("org", "use", org, "--json")
        evidence["joined"] = True
        evidence["step"] = "agent"
        agent_id = start_agent(a, key, root / "workspace")
        evidence["step"] = "group"
        group = a.command("message", "group", "create", "--title", TITLE, "--member", AGENT, "--json")["conversationId"]
        first, second = secrets.SystemRandom().sample(THINGS, 2)
        device = socket.gethostname().split(".")[0]
        hidden = sorted({*names, *(account.email for account in config.accounts), urlsplit(issuer).hostname,
                         device})
        videos = root / "videos"
        evidence["step"] = "browser"
        with dm.ExitStack() as hosts:
            urls = {}
            for side, daemon in zip("AB", daemons, strict=True):
                host = start_isolated_gui_host(daemon.executable, daemon, base_env=daemon.env, protected=protected)
                hosts.callback(stop_gui_host, host)
                urls["url" + side] = host.launch_url
            verdict, facts = invoke_browser_acceptance(
                SCRIPT, segment="group-members", browser_root=root / "browser", protected=protected,
                timeout=BROWSER_SECONDS, report_parser=parse_report, require_chromium_pid=True,
                stdin_payload={
                    **urls, "nameA": names[0], "nameB": names[1],
                    "emailA": config.accounts[0].email, "emailB": config.accounts[1].email,
                    "host": device, "orgId": org, "groupId": group, "groupTitle": TITLE,
                    "agentId": agent_id, "agentName": AGENT, "firstItem": first, "secondItem": second,
                    "protected": hidden, "video": str(videos) if certificate else None,
                },
            )
        evidence["groupMembers"] = {k: facts[k] for k in (
            "status", "step", "leak", "video", "addRequests", "removeRequests", "items",
            "firstMessageListed") if k in facts}
        checkpoint()
        if certificate and facts.get("video") is True:
            output = evidence_directory / RECORDING
            evidence["recording"] = keep_recording(videos, certificate, root, output)
        if verdict.status == "BLOCKED":
            raise PrerequisiteUnavailable("browser unavailable", item="BROWSER_UNAVAILABLE")
        require(verdict.status == "PASS")
        evidence["step"] = "readback"
        require(members(a, names[0], group) == {"user:" + names[0], agent_id})
        wait_until("removal on the other device", lambda: left(b, names[1], group), bool,
                   timeout=60, step="group-readback", item="removed-member")
        evidence["verifiedInvitation"] = observe_invitation(a, org, protected)
        checkpoint()
        evidence["step"] = "remove"
        remove()

    return exercise
