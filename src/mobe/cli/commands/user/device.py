"""Inspect and explicitly approve a signed device event for this owner home."""

from io import FileIO
import json
from pathlib import Path
from typing import Annotated

import typer

from mobe.cli.commands.common.support import require_operator_shell
from mobe.cli.commands.common.groups import group
from mobe.cli.commands.common.services import get_services
from mobe.cli.output import CliResult
from mobe.error import codes

device_app = group(help="Inspect and approve this home's device membership.", no_args_is_help=True)
pairing_app = group(help="Pair devices with an operator-confirmed public record.", no_args_is_help=True)


def _state_summary(data):
    return f"{data['device']} {data['state']} (local, login generation {data['loginGeneration']})"


def _device_request(perform, json_output, render=_state_summary):
    services = get_services()

    def operation():
        require_operator_shell(services, "user device")
        result = perform(services.runtime)
        return CliResult({"ok": True, **result}, render=render)

    services.runtime.execute(operation, json_output=json_output)


_Device = Annotated[str, typer.Argument(help="Device UID of the owner member.")]
_JsonOutput = Annotated[bool, typer.Option("--json", help="Write the result as a single JSON object.")]


@device_app.command("status")
def status(device: _Device, json_output: _JsonOutput = False):
    """Read this device's locally corroborated state and current login generation."""
    _device_request(lambda runtime: runtime.request("user.device.status", {"device": device}), json_output)


@device_app.command("approve")
def approve(
    event_file: Path = typer.Option(..., "--event-file", help="Signed public device membership event, in JSON."),
    login_generation: int = typer.Option(..., "--login-generation", min=1, help="Generation from user device status."),
    json_output: _JsonOutput = False,
):
    """Approve the exact device, key, generation and state in the signed event."""
    def parameters():
        try:
            with FileIO(event_file, mode="r") as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                raise ValueError
            event = json.loads(data)
        except (OSError, ValueError) as error:
            raise get_services().CliError(codes.INVALID_ARGUMENT, "A readable signed device JSON event is required.") from error
        return {"event": event, "loginGeneration": login_generation}

    _device_request(lambda runtime: runtime.request("user.device.approve", parameters()), json_output)


@device_app.command("register-local")
def register_local(
    device: _Device,
    key_id: str = typer.Option(..., "--key-id", help="Expected public key ID from mobe user key status."),
    generation: int = typer.Option(..., "--generation", min=1, help="Generation of this device membership event."),
    state: str = typer.Option(..., "--state", help="Explicitly choose active or revoked."),
    login_generation: int = typer.Option(..., "--login-generation", min=1, help="Generation from user device status."),
    json_output: _JsonOutput = False,
):
    """Sign and approve one membership event for this provisioned local device."""
    _device_request(lambda runtime: runtime.request("user.device.registerLocal", {
        "device": device, "state": state, "keyId": key_id, "generation": generation, "loginGeneration": login_generation,
    }), json_output)


_LoginGeneration = Annotated[int, typer.Option("--login-generation", min=1, help="Generation from user device status.")]
_Fingerprint = Annotated[str, typer.Option("--fingerprint", help="Pairing fingerprint independently checked by the owner.")]


def _public_record(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


@pairing_app.command("propose")
def pairing_propose(
    device: _Device, key_id: Annotated[str, typer.Option("--key-id", help="Expected local device key ID.")],
    login_generation: _LoginGeneration, json_output: _JsonOutput = False,
):
    """Show the first device's public pairing proposal and fingerprint."""
    _device_request(lambda runtime: runtime.request("user.device.pairing.propose", {
        "device": device, "keyId": key_id, "loginGeneration": login_generation,
    }), json_output, _public_record)


def _pair_parameters(record_file, fingerprint, login_generation):
    try:
        envelope = json.loads(record_file.read_text(encoding="utf-8"))
        if not isinstance(envelope, dict) or not isinstance(envelope.get("record"), dict):
            raise ValueError
    except (OSError, ValueError) as error:
        raise get_services().CliError(codes.INVALID_ARGUMENT, "A readable pairing result with a public record is required.") from error
    return {"record": envelope["record"], "fingerprint": fingerprint, "loginGeneration": login_generation}


@pairing_app.command("confirm")
def pairing_confirm(
    record_file: Annotated[Path, typer.Option("--record-file", help="JSON output from pairing propose.")],
    fingerprint: _Fingerprint, login_generation: _LoginGeneration, json_output: _JsonOutput = False,
):
    """Confirm the first device's pairing proposal and return its signed confirmation."""
    _device_request(lambda runtime: runtime.request(
        "user.device.pairing.confirm", _pair_parameters(record_file, fingerprint, login_generation),
    ), json_output, _public_record)


@pairing_app.command("join")
def pairing_join(
    record_file: Annotated[Path, typer.Option("--record-file", help="JSON output from pairing confirm.")],
    fingerprint: _Fingerprint, login_generation: _LoginGeneration, json_output: _JsonOutput = False,
):
    """Pin the first device's confirmed pairing record on this device."""
    _device_request(lambda runtime: runtime.request(
        "user.device.pairing.join", _pair_parameters(record_file, fingerprint, login_generation),
    ), json_output, _public_record)
