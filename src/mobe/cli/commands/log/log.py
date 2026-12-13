"""The ``mobe log`` structured-history query command.

Decision (t1rd 2026-12-08): the command gets an ``--event`` filter that keeps
an entry when its ``event`` starts with the given text. Doctor's zenoh and
route-session rows told the user to read ``zenoh.session.*`` entries, and
before this the only narrowing the command offered for them was the level, so
the action printed every info-level daemon entry. It is a prefix and not an
exact match because a session's events share one stem (``zenoh.session.``)
and a row names several of them at once. An empty value is rejected: it would
match everything and read as a filter that was applied. The entry field is a
string by the reader's own envelope check, so no other shape reaches here.
"""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

from datetime import datetime
from mobe.error import codes
import typer

from mobe.cli.commands.common.root import app
from mobe.cli.commands.common.support import JsonObject
from mobe.cli.commands.log.history import (
    RFC3339,
    _entry_timestamp,
    _read_log_history,
)


def _parse_boundary(flag: str, value: str | None) -> datetime | None:
    services = get_services()
    if value is None:
        return None
    if not RFC3339.fullmatch(value):
        raise services.CliError(
            codes.INVALID_ARGUMENT,
            f"{flag} requires an RFC 3339 timestamp with a timezone",
        )
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise services.CliError(
            codes.INVALID_ARGUMENT, f"{flag} requires a valid RFC 3339 timestamp"
        ) from error


def _log_result(
    *,
    component: str | None,
    name: str | None,
    level: str | None,
    actor: str | None,
    conversation: str | None,
    since: str | None,
    until: str | None,
    correlation_id: str | None,
    event: str | None = None,
) -> JsonObject:
    services = get_services()
    if level is not None and level not in {"debug", "info", "warn", "error"}:
        raise services.CliError(
            codes.INVALID_ARGUMENT, "--level must be debug, info, warn, or error"
        )
    if event == "":
        raise services.CliError(
            codes.INVALID_ARGUMENT, "--event must not be empty"
        )
    since_at = _parse_boundary("--since", since)
    until_at = _parse_boundary("--until", until)
    if since_at is not None and until_at is not None and since_at > until_at:
        raise services.CliError(
            codes.INVALID_ARGUMENT, "--since must not be later than --until"
        )

    history, skipped = _read_log_history()
    entries: list[JsonObject] = []
    for entry in history:
        entry_at = _entry_timestamp(entry)
        assert entry_at is not None
        actor_matches = (
            actor is None
            or any(
                entry.get(field) == actor
                for field in ("sender", "target", "recipient", "actorId", "actor")
            )
            or entry.get("route") == f"delivered:{actor}"
        )
        if (
            (component is None or entry.get("component") == component)
            and (name is None or entry.get("name") == name)
            and (level is None or entry.get("level") == level)
            and actor_matches
            and (conversation is None or entry.get("conversationId") == conversation)
            and (correlation_id is None or entry.get("correlationId") == correlation_id)
            and (event is None or entry["event"].startswith(event))
            and (since_at is None or entry_at >= since_at)
            and (until_at is None or entry_at <= until_at)
        ):
            entries.append(entry)
    return {"ok": True, "entries": entries, "skippedLines": skipped}


@app.command("log")
def log_command(
    component: str | None = typer.Option(
        None, "--component", help="Exact component scope (for example daemon)."
    ),
    name: str | None = typer.Option(
        None, "--name", help="Exact daemon, adapter, or worker name scope."
    ),
    level: str | None = typer.Option(
        None, "--level", help="Exact level: debug, info, warn, or error."
    ),
    actor: str | None = typer.Option(None, "--actor"),
    conversation: str | None = typer.Option(None, "--conversation"),
    since: str | None = typer.Option(None, "--since"),
    until: str | None = typer.Option(None, "--until"),
    correlation_id: str | None = typer.Option(None, "--correlation-id"),
    event: str | None = typer.Option(
        None,
        "--event",
        help="Keep entries whose event starts with this text (for example zenoh.session).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Query all structured daemon, adapter, and worker JSONL history."""
    services = get_services()

    services.runtime.execute(
        lambda: _log_result(
            component=component,
            name=name,
            level=level,
            actor=actor,
            conversation=conversation,
            since=since,
            until=until,
            correlation_id=correlation_id,
            event=event,
        ),
        json_output=json_output,
    )
