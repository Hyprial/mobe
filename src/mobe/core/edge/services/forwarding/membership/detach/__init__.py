"""The private handoff from confirmed local org departure to the membership store owner."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import Lock

from mobe.kernel import fsync_directory, inspect_private_file, ipc_errors, secure_private_directory

from ...policy import ForwardingSidecarError
from ..settings import durable_json_write, tailnet_settings

redemption_files_lock = Lock()
redemption_retry_lock = Lock()


def local_detach_path(home: Path, tailnet_id: str) -> Path:
    store = tailnet_settings(home)['membershipStore']
    digest = hashlib.sha256(tailnet_id.encode()).hexdigest()
    return Path(store + '.detach') / (digest + '.json')


def _intent(path: Path) -> dict | None:
    try:
        inspect_private_file(path)
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise ForwardingSidecarError('Invalid local Tailnet detach intent.', code='MEMBERSHIP_STORE_INVALID')
    return value


def authority_fingerprint(pin: dict) -> str:
    """Hash the six pin fields as UTF-8 values prefixed by decimal byte lengths."""
    fields = [pin.get(key) for key in ('owner', 'deviceId', 'masterPublic', 'serverPublic', 'address')]
    port = pin.get('controlPort')
    if not all(isinstance(field, str) for field in fields) or type(port) is not int:
        raise ForwardingSidecarError('Invalid local Tailnet authority binding.', code='AUTHORITY_PIN_MISMATCH')
    digest = hashlib.sha256()
    for field in [*fields, str(port)]:
        value = field.encode('utf-8')
        digest.update(str(len(value)).encode('ascii') + b':' + value)
    return digest.hexdigest()


def _store_pin(store: str, tailnet_id: str) -> dict | None:
    path = Path(store)
    try:
        inspect_private_file(path)
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    return data['tailnets'].get(tailnet_id, {}).get('authority')


def prepare_local_detach(
    home: Path, tailnet_id: str, operation_id: str, owner: str, device_id: str, authority_device_id: str,
) -> None:
    from ..migration import clear_degraded_redemption, receipt_path

    path = local_detach_path(home, tailnet_id)
    with redemption_files_lock:
        settings = tailnet_settings(home)
        stored_pin = _store_pin(settings['membershipStore'], tailnet_id)
        authority = settings['authorities'].get(tailnet_id, stored_pin)
        existing = _intent(path)
        if authority is None and existing is not None:
            fingerprint = existing.get('authorityFingerprint')
        elif (isinstance(authority, dict) and authority.get('deviceId') == authority_device_id
                and (stored_pin is None or stored_pin == authority)):
            fingerprint = authority_fingerprint(authority)
        else:
            raise ForwardingSidecarError('Local Tailnet authority binding changed.', code='AUTHORITY_PIN_MISMATCH')
        record = {'tailnetId': tailnet_id, 'operationId': operation_id, 'owner': owner,
                  'deviceId': device_id, 'authorityDeviceId': authority_device_id, 'authorityFingerprint': fingerprint}
        if existing is not None and {k: v for k, v in existing.items() if k != 'consumed'} != record:
            raise ForwardingSidecarError('A different local Tailnet departure is pending.', code='MEMBER_CONFLICT')
        receipt = receipt_path(home, tailnet_id)
        if receipt.exists():
            receipt.unlink()
            fsync_directory(receipt.parent)
        clear_degraded_redemption(home, tailnet_id=tailnet_id)
        if existing is None:
            secure_private_directory(path.parent, create=True)
            durable_json_write(path, record)
            fsync_directory(path.parent.parent)


def settle_local_detach(home: Path, tailnet_id: str, rpc, *, operation_id: str | None) -> bool:
    """Acknowledge a confirmed departure or retire its fence before explicit rejoin."""
    path = local_detach_path(home, tailnet_id)
    record = _intent(path)
    if record is None and operation_id is None:
        return False
    if (record is None or record.get('tailnetId') != tailnet_id or not isinstance(record.get('operationId'), str)
            or (operation_id is not None and record['operationId'] != operation_id)):
        raise ForwardingSidecarError('Invalid local Tailnet detach intent.', code='MEMBERSHIP_STORE_INVALID')
    params = {'tailnetId': tailnet_id, 'operationId': record['operationId']}
    if operation_id is not None:
        if rpc is None:
            return False
        try:
            rpc('tailnet-detach-local', params)
        except ForwardingSidecarError as error:
            if error.code != ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT:
                raise
            observed = _intent(path)
            if observed != {**record, 'consumed': True} or observed.get('consumed') is not True:
                raise
        return True
    if rpc is None or not redemption_retry_lock.acquire(blocking=False):
        raise ForwardingSidecarError('Local Tailnet departure has not settled.', code='AUTHORITY_UNREACHABLE')
    try:
        rpc('tailnet-detach-local', params)
        path.unlink()
        fsync_directory(path.parent)
        return True
    finally:
        redemption_retry_lock.release()
