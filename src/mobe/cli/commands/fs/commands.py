# Decision record (OrgFS package D4b, 2026-11-25, design §1.2): ``fs rm``
# sends ``permanent: true`` only with ``--permanent``; ``fs trash restore``
# takes no version argument.
"""``mobe fs`` organization folder commands."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

from collections.abc import Callable, Mapping
from typing import Any
from pathlib import Path
import json
import os
from mobe.kernel import ipc_errors, parse_orgfs_uri, redact_turn_excerpt
import typer
from mobe.cli.commands.common.groups import group

from mobe.cli.commands.common.support import CliError, JsonObject, _local_operator_identity, _message_claim_params
from mobe.cli.output import CliResult, confirm as ask, render_generic
from mobe.error import codes
fs_app = group(help="Share and synchronize organization folders.")
space_app = group(help="Organization folders: list, create, join, status, web, checkout.")
member_app = group(help="Read and change organization folder membership.")
trash_app = group(help="List and restore deleted nodes.")
purge_app = group(help="Remove this node's local replica of a space.")
fs_app.add_typer(space_app, name="space")
fs_app.add_typer(member_app, name="member")
fs_app.add_typer(trash_app, name="trash")
fs_app.add_typer(purge_app, name="purge")


_DIRECTORY_CHECK = "ls <space> <directory>"
_MEMBER_CHECK = "member list <space>"
_TRASH_CHECK = "trash list <space>"
_OUTCOME_CHECKS = {
    "orgfs.create": "space list",
    "orgfs.write": "read <space> <node>",
    "orgfs.import": _DIRECTORY_CHECK,
    "orgfs.mkdir": _DIRECTORY_CHECK,
    "orgfs.move": _DIRECTORY_CHECK,
    "orgfs.remove": _TRASH_CHECK,
    "orgfs.restore": _DIRECTORY_CHECK,
    "orgfs.invite": _MEMBER_CHECK,
    "orgfs.remove_member": _MEMBER_CHECK,
}


def _fs_outcome_error(check: str, message: str, data: JsonObject) -> CliError:
    command = f"mobe org fs {check}"
    return CliError(
        codes.SUBMIT_OUTCOME_UNKNOWN,
        f"{message} Check with `{command}`.",
        {**data, "nextSteps": [command]},
    )


def _answer_lost(error: Exception) -> bool:
    """Whether the request was sent and no usable answer came back."""

    if isinstance(error, CliError):
        return error.response_missing
    if isinstance(error, ipc_errors.IpcTimeoutError):
        return not error.before_send
    return isinstance(error, ipc_errors.DaemonDisconnectedError)


def _fs_request(method: str, params: JsonObject) -> Any:
    try:
        return get_services().runtime.request(method, params)
    except (CliError, ipc_errors.IpcTimeoutError, ipc_errors.DaemonDisconnectedError) as error:
        check = _OUTCOME_CHECKS.get(method)
        lost = _answer_lost(error)
        if check is None or not (lost or error.code == codes.SUBMIT_OUTCOME_UNKNOWN):
            raise
        if method == "orgfs.remove" and params.get("permanent") is True:
            check = _DIRECTORY_CHECK
        data = error.data if isinstance(error.data, dict) else {}
        if lost:
            data = {"commitState": "unknown"}
        message = (
            "The OrgFS write was saved but follow-up work failed."
            if data.get("commitState") == "saved"
            else "The OrgFS write outcome is unknown."
        )
        if method == "orgfs.remove" and params.get("permanent") is True:
            message += " A node that is no longer listed was removed."
        raise _fs_outcome_error(check, message, data) from error


def _invite_notification_outcome(error: Exception) -> str:
    if isinstance(error, CliError):
        if error.code == codes.SUBMIT_OUTCOME_UNKNOWN:
            if isinstance(error.data, dict) and error.data.get("commitState") == "saved":
                return "was saved but follow-up work failed"
            return "outcome is unknown"
        if error.response_missing:
            return "outcome is unknown"
    if isinstance(error, (ipc_errors.DaemonUnavailableError, ipc_errors.IpcTimeoutError)):
        if not error.before_send:
            return "outcome is unknown"
    if isinstance(error, (ipc_errors.DaemonDisconnectedError, OSError)):
        return "outcome is unknown"
    return "did not complete"


def _fs_run(
    method: str, params: JsonObject | Callable[[], JsonObject], *, json_output: bool
) -> None:
    services = get_services()

    def render(data: Mapping[str, Any]) -> str:
        # Human output is the one surface that derives the per-tailnet web
        # link (design docs/notes/orgfs-uri/design.md §7a): the wire form carries
        # the host-free URI alone.
        from mobe.daemon import with_human_web_urls

        home = get_services().require_initialized_mobe_home()
        return render_generic(with_human_web_urls(dict(data), home))

    def operation() -> CliResult:
        values = params() if callable(params) else params
        return CliResult(_fs_request(method, values), render=render)

    services.runtime.execute(operation, json_output=json_output)


@space_app.command("list")
def fs_spaces(json_output: bool = typer.Option(False, "--json", help="Emit JSON only.")) -> None:
    """List spaces joined on this node."""

    _fs_run("orgfs.spaces", {}, json_output=json_output)


@space_app.command("create")
def fs_create(
    name: str = typer.Argument(..., help="Space display name."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Create a space owned by the current user."""

    _fs_run("orgfs.create", {"name": name}, json_output=json_output)


@fs_app.command("ls")
def fs_ls(
    space_id: str = typer.Argument(..., help="Space UUID."),
    path: str = typer.Argument("", help="Directory path, id:<nodeId>, or orgfs: URI."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """List one directory."""

    _fs_run("orgfs.ls", {"spaceId": space_id, "path": path}, json_output=json_output)


@fs_app.command("resolve")
def fs_resolve(
    target: str = typer.Argument(..., help="Space UUID, or a full orgfs:<owner>:<spaceId>:<nodeId> URI."),
    path: str | None = typer.Argument(None, help="Path, id:<nodeId>, or orgfs: URI to resolve; omit when target is an orgfs: URI."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Resolve a path without rejecting same-name ambiguity."""

    parsed = parse_orgfs_uri(target)
    if parsed is not None:
        if path is not None:
            raise typer.BadParameter(
                "path must be omitted when target is an orgfs: URI"
            )
        # The daemon re-checks the owner/spaceId binding in _resolve_ids, so
        # client and server can never disagree; the CLI uses the one reader
        # (parse_orgfs_uri), never manual splitting.
        _fs_run(
            "orgfs.resolve",
            {"spaceId": parsed[1], "path": target},
            json_output=json_output,
        )
        return
    if path is None:
        raise typer.BadParameter("path is required when target is a space UUID")
    _fs_run("orgfs.resolve", {"spaceId": target, "path": path}, json_output=json_output)


@fs_app.command("read")
def fs_read(
    space_id: str = typer.Argument(..., help="Space UUID."),
    path: str = typer.Argument(..., help="Path, id:<nodeId>, or orgfs: URI."),
    wait: float = typer.Option(10.0, "--wait", min=0.0, max=120.0, help="Seconds to wait for verified content."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Read a text or small binary node."""

    _fs_run(
        "orgfs.read",
        {"spaceId": space_id, "path": path, "waitSeconds": wait},
        json_output=json_output,
    )


@fs_app.command("write")
def fs_write(
    space_id: str = typer.Argument(..., help="Space UUID."),
    path: str = typer.Argument(..., help="Path, id:<nodeId>, or orgfs: URI."),
    text: str = typer.Argument(..., help="Complete desired text."),
    base_version: str | None = typer.Option(None, "--base-version", help="Version used as the merge baseline."),
    expect_version: str | None = typer.Option(None, "--expect-version", help="Reject unless this is the current version."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Write text, optionally against a merge or strict baseline."""

    params: JsonObject = {"spaceId": space_id, "path": path, "text": text}
    if base_version is not None:
        params["baseVersion"] = base_version
    if expect_version is not None:
        params["expectVersion"] = expect_version
    _fs_run("orgfs.write", params, json_output=json_output)


@fs_app.command("mkdir")
def fs_mkdir(
    space_id: str = typer.Argument(..., help="Space UUID."),
    path: str = typer.Argument(..., help="Directory path to create."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Create a directory."""
    _fs_run("orgfs.mkdir", {"spaceId": space_id, "path": path}, json_output=json_output)


@fs_app.command("mv")
def fs_mv(
    space_id: str = typer.Argument(..., help="Space UUID."),
    source: str = typer.Argument(..., help="Source path, id:<nodeId>, or orgfs: URI."),
    destination: str = typer.Argument(..., help="Destination path, directory id:<nodeId>, or orgfs: URI."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Move or rename a node."""
    _fs_run(
        "orgfs.move",
        {"spaceId": space_id, "sourcePath": source, "destinationPath": destination},
        json_output=json_output,
    )


@fs_app.command("rm")
def fs_rm(
    space_id: str = typer.Argument(..., help="Space UUID."),
    path: str = typer.Argument(..., help="Path, id:<nodeId>, or orgfs: URI."),
    permanent: bool = typer.Option(
        False, "--permanent", help="Delete for good instead of moving the node to the trash."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Move a node to the trash, or delete it for good with --permanent."""
    params: JsonObject = {"spaceId": space_id, "path": path}
    if permanent:
        params["permanent"] = True
    _fs_run("orgfs.remove", params, json_output=json_output)


@fs_app.command("watch")
def fs_watch(
    space_id: str = typer.Argument(..., help="Space UUID."),
    glob: str = typer.Option("*", "--glob", help="Path glob to match."),
    since_version: str | None = typer.Option(None, "--since-version", help="Poll changes after this version."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Poll a batch of matching changes."""
    params: JsonObject = {"spaceId": space_id, "glob": glob}
    if since_version is not None:
        params["sinceVersion"] = since_version
    _fs_run("orgfs.watch", params, json_output=json_output)


def _local_file_caller() -> JsonObject:
    """Who asks the daemon to touch a local file (#1169 path rule).

    Inside a worker the worker's own claim, so its workspace and cwd apply;
    at the terminal the local operator.
    """

    worker = os.environ.get("MOBE_WORKER_ACTOR")
    return _message_claim_params(worker) if worker else {"from": _local_operator_identity()}


@fs_app.command("import")
def fs_import(
    space_id: str = typer.Argument(..., help="Space UUID."),
    path: str = typer.Argument(..., help="Destination path, id:<nodeId>, or orgfs: URI."),
    source: Path = typer.Argument(..., exists=True, dir_okay=False, help="Local file to import."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Import a local file as immutable blob content."""
    _fs_run(
        "orgfs.import",
        {
            **_local_file_caller(),
            "spaceId": space_id,
            "path": path,
            "source": str(source.resolve()),
        },
        json_output=json_output,
    )


@fs_app.command("export")
def fs_export(
    space_id: str = typer.Argument(..., help="Space UUID."),
    node: str = typer.Argument(..., help="Path, id:<nodeId>, or orgfs: URI."),
    destination: Path = typer.Argument(..., help="Local destination file."),
    wait: float = typer.Option(10.0, "--wait", min=0.0, max=120.0, help="Seconds to wait for verified content."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Replace an existing destination file."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Export a node to a local file inside your workspace or working directory."""
    _fs_run(
        "orgfs.export",
        {
            **_local_file_caller(),
            "spaceId": space_id,
            "node": node,
            "destination": str(destination.resolve()),
            "waitSeconds": wait,
            "overwrite": overwrite,
        },
        json_output=json_output,
    )


@member_app.command("invite")
def fs_invite(
    space_id: str = typer.Argument(..., help="Space UUID."),
    user: str = typer.Argument(..., help="Invited user URI."),
    mode: str = typer.Option("rw", "--mode", help="Member mode: ro or rw."),
    no_notify: bool = typer.Option(False, "--no-notify", help="Update membership without sending an inbox invitation."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Add a member and, by default, send the frozen inbox invitation."""
    services = get_services()

    def operation() -> JsonObject:
        member = _fs_request("orgfs.invite", {"spaceId": space_id, "user": user, "mode": mode})
        if no_notify:
            return {"member": member, "notified": False}
        sending = False
        try:
            spaces = services.runtime.request("orgfs.spaces", {})
            name = next(
                (
                    item.get("name")
                    for item in spaces.get("spaces", [])
                    if isinstance(item, dict) and item.get("space_id", item.get("spaceId")) == space_id
                ),
                space_id,
            )
            owner = member.get("added_by", member.get("addedBy", "")) if isinstance(member, dict) else ""
            payload = json.dumps(
                {
                    "schemaVersion": 1,
                    "type": "orgfs-invite",
                    "spaceId": space_id,
                    "name": name,
                    "owner": owner,
                    "mode": mode,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            from mobe.daemon import summary_from_text

            notification = {
                **(
                    _message_claim_params(os.environ["MOBE_WORKER_ACTOR"])
                    if os.environ.get("MOBE_WORKER_ACTOR")
                    else {"from": _local_operator_identity()}
                ),
                "to": [user],
                "message": payload,
                "summary": summary_from_text(f"orgfs 邀请：{name}"),
            }
            sending = True
            services.runtime.request("message.send", notification)
        except AssertionError:
            raise
        except Exception as error:
            code = getattr(error, "code", codes.DAEMON_ERROR)
            reason = redact_turn_excerpt(str(error))
            outcome = _invite_notification_outcome(error) if sending else "did not complete"
            raise _fs_outcome_error(
                _MEMBER_CHECK,
                f"The OrgFS membership was saved but invitation notification {outcome}. ({code}) {reason}",
                {"commitState": "saved", "cause": {"code": code, "message": reason}},
            ) from error
        return {"member": member, "notified": True}

    services.runtime.execute(operation, json_output=json_output)


@member_app.command("remove")
def fs_remove_member(
    space_id: str = typer.Argument(..., help="Space UUID."),
    user: str = typer.Argument(..., help="Member user URI."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Remove a member from future writes."""
    _fs_run("orgfs.remove_member", {"spaceId": space_id, "user": user}, json_output=json_output)


@member_app.command("list")
def fs_members(
    space_id: str = typer.Argument(..., help="Space UUID."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """List current space members."""
    _fs_run("orgfs.members", {"spaceId": space_id}, json_output=json_output)


@space_app.command("join")
def fs_join(
    space_id: str = typer.Argument(..., help="Invited space UUID."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Clone and join a space from an online holder."""
    _fs_run("orgfs.join", {"spaceId": space_id}, json_output=json_output)


@space_app.command("web")
def fs_web(
    listen: str = typer.Option(
        ...,
        "--listen",
        help=(
            "host:port (loopback or an explicit non-wildcard address; "
            "wildcards are refused) or unix:/absolute/path."
        ),
    ),
    host: str = typer.Option(
        ..., "--host", help="The host name this service answers as (never guessed)."
    ),
    cert: Path = typer.Option(..., "--cert", help="TLS certificate chain (PEM)."),
    key: Path = typer.Option(..., "--key", help="TLS private key (PEM)."),
    client_address: str = typer.Option(
        "proxy-v2",
        "--client-address",
        help=(
            "socket: the TCP peer is the client (tailscale-container front). "
            "proxy-v2: require a PROXY v2 header (forwarding sidecar front; "
            "pair with a unix listener — loopback TCP is spoofable by "
            "same-OS-user processes)."
        ),
    ),
    daemon_socket: Path | None = typer.Option(
        None,
        "--daemon-socket",
        help=(
            "proxy-v2 mode only: the daemon socket whose org directory "
            "resolves the TLV 0xE0 nodekey to an owner. Defaults to this "
            "environment's daemon socket."
        ),
    ),
    retry_after: int = typer.Option(
        5, "--retry-after", help="Retry-After seconds on 503 content-pending."
    ),
    check: bool = typer.Option(
        False, "--check", help="Verify listen address, cert/key readability and expiry, then exit."
    ),
    json_output: bool = typer.Option(False, "--json", help="With --check: emit JSON only."),
) -> None:
    """Run the read-only orgfs HTTPS web service (docs/notes/orgfs-web/brief.md)."""

    from mobe.daemon import (
        WebServiceConfig,
        check_config,
        serve,
    )

    config = WebServiceConfig(
        host=host,
        listen=listen,
        cert=cert,
        key=key,
        client_address=client_address,
        retry_after_seconds=retry_after,
        daemon_socket=daemon_socket,
    )
    if check:
        def render(data: Mapping[str, Any]) -> str:
            if not data["problems"]:
                return "ok: listen address, certificate and key verified"
            return "\n".join(f"not ok: {problem}" for problem in data["problems"])

        def operation() -> CliResult:
            problems = [str(problem) for problem in check_config(config)]
            return CliResult({"ok": not problems, "problems": problems}, render=render)

        get_services().runtime.execute(operation, json_output=json_output, allow_missing_home=True)
        return
    # The service runs in the foreground until stopped; its exit status is the
    # server's, and its log is not a command result (output discipline allowlist).
    # proxy-v2 resolves the TLV 0xE0 nodekey through the daemon's org
    # directory (serve wires the IPC-backed resolver); socket mode has no
    # resolver here and fails closed, as before.
    raise typer.Exit(serve(config, resolver=None))


@trash_app.command("list")
def fs_trash(
    space_id: str = typer.Argument(..., help="Space UUID."),
    limit: int = typer.Option(100, "--limit", help="Maximum deleted nodes."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """List deleted nodes that can still be restored."""
    _fs_run("orgfs.trash", {"spaceId": space_id, "limit": limit}, json_output=json_output)


@trash_app.command("restore")
def fs_restore(
    space_id: str = typer.Argument(..., help="Space UUID."),
    node: str = typer.Argument(..., help="Path, id:<nodeId>, or orgfs: URI."),
    recursive: bool = typer.Option(True, "--recursive/--no-recursive", help="Restore directory descendants too."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Restore a removed node from the trash as a new operation."""
    _fs_run(
        "orgfs.restore",
        {"spaceId": space_id, "node": node, "recursive": recursive},
        json_output=json_output,
    )


@space_app.command("status")
def fs_status(
    space_id: str = typer.Argument(..., help="Space UUID."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show whether the space is synced, online holders, pending content and rejected updates."""
    _fs_run("orgfs.status", {"spaceId": space_id}, json_output=json_output)


@space_app.command("checkout")
def fs_checkout(
    space_id: str = typer.Argument(..., help="Space UUID."),
    enabled: bool = typer.Option(
        True,
        "--enable/--disable",
        help="Enable or remove the read-only materialized checkout.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Manage the read-only checkout projection.

    The checkout only shows the space. Files you change or add in it are
    replaced or removed by the space's content. To change content, use
    `mobe org fs write` or `mobe org fs import`.
    """
    _fs_run(
        "orgfs.checkout",
        {"spaceId": space_id, "enabled": enabled},
        json_output=json_output,
    )


@purge_app.command("run")
def fs_purge(
    space_id: str = typer.Argument(..., help="Space UUID."),
    yes: bool = typer.Option(
        False, "--yes", help="Confirm local replica removal without a prompt."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Purge this node's local replica of a space.

    This removes only this node's replica. It does not broadcast a deletion
    to peers.
    """
    services = get_services()

    def render(result: Mapping[str, Any]) -> str:
        local_only = "This local-only purge did not broadcast deletion to peers."
        if result.get("purged"):
            return (
                f"Purged local replica {space_id!r}. {local_only} "
                "Joining again may require a new invitation."
            )
        return f"Local replica {space_id!r} was already absent. {local_only}"

    def operation() -> CliResult:
        if not yes:
            if json_output or not services._stdin_isatty():
                raise services.CliError(
                    "USER_ACTION_REQUIRED",
                    f"purging space {space_id!r} permanently removes only this "
                    "node's local replica; re-run with --yes to confirm",
                )
            if not ask(
                f"Purge only this node's local replica for space {space_id!r}?"
            ):
                raise services.CliError(
                    "PURGE_DECLINED", f"space {space_id!r} was not purged"
                )
        result = services.runtime.request(
            "orgfs.space_purge", {"spaceId": space_id}
        )
        if not isinstance(result, dict):
            raise services.CliError(
                "INVALID_RESPONSE", "orgfs.space_purge must return an object"
            )
        return CliResult(result, render=render)

    services.runtime.execute(operation, json_output=json_output)
