"""Inspect and explicitly approve a signed device event for this owner home."""

import json
from pathlib import Path

import typer

from mobe.cli.commands.agent.provider.commands import refuse_owner_key_in_worker_shell
from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.output import CliResult
from mobe.error import codes

device_app = group(help="Inspect and approve this home's device membership.", no_args_is_help=True)


def _device_request(method, parameters, json_output):
    services = get_services()

    def operation():
        refuse_owner_key_in_worker_shell(services, command_label="user device")
        result = services.runtime.request(method, parameters())
        return CliResult({"ok": True, **result}, render=lambda data: (
            f"{data['device']} {data['state']} (local, login generation {data['loginGeneration']})"
        ))

    services.runtime.execute(operation, json_output=json_output)


@device_app.command("status")
def status(device: str, json_output: bool = typer.Option(False, "--json")):
    """Read this device's locally corroborated state and current login generation."""
    _device_request("user.device.status", lambda: {"device": device}, json_output)


@device_app.command("approve")
def approve(
    event_file: Path = typer.Option(..., "--event-file", help="Signed public device membership event, in JSON."),
    login_generation: int = typer.Option(..., "--login-generation", min=1, help="Generation from user device status."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Approve the exact device, key, generation and state in the signed event."""
    def parameters():
        try:
            with event_file.open("rb") as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                raise ValueError
            event = json.loads(data)
        except (OSError, ValueError) as error:
            raise get_services().CliError(codes.INVALID_ARGUMENT, "A readable signed device JSON event is required.") from error
        return {"event": event, "loginGeneration": login_generation}

    _device_request("user.device.approve", parameters, json_output)


@device_app.command("register-local")
def register_local(
    device: str,
    key_id: str = typer.Option(..., "--key-id", help="Expected public key ID from mobe user key status."),
    generation: int = typer.Option(..., "--generation", min=1, help="Generation of this device membership event."),
    state: str = typer.Option(..., "--state", help="Explicitly choose active or revoked."),
    login_generation: int = typer.Option(..., "--login-generation", min=1, help="Generation from user device status."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Sign and approve one membership event for this provisioned local device."""
    _device_request("user.device.registerLocal", lambda: {
        "device": device, "state": state, "keyId": key_id, "generation": generation, "loginGeneration": login_generation,
    }, json_output)
