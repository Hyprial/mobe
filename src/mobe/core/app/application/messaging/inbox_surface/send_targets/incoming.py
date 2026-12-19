"""Signed UID delivery and original receipts for the bound receiving home."""

from dataclasses import replace
from typing import Any

from mobe.core.runtime.ports.interface import UserDeliveryRequest, UserDeliveryResult, is_user_target
from mobe.core.app.application.messaging.direct_users import owner_device_status
from mobe.kernel import canonical_user_uri, is_user_id_segment


def _bound_owner_target(app: Any, owner: str) -> str | None:
    if not isinstance(owner, str) or not is_user_id_segment(owner) or owner != app._bound_inbox_uid():
        return None
    return canonical_user_uri(owner)


def accepts_owner_copy(app: Any, owner: str) -> bool:
    """Only the selected device accepts new deliveries to this bound UID."""
    target = _bound_owner_target(app, owner)
    return target is not None and app._owner_copy_policy(target) is not None


def status_owns_user_delivery(app: Any, owner: str) -> bool:
    """Answer old-operation status only from the selected or sole UID device."""
    target = _bound_owner_target(app, owner)
    if target is None:
        return False
    if app._owner_copy_policy(target) is not None:
        return True
    return owner_device_status(app, owner) is True


def _relay_request(app: Any, request: UserDeliveryRequest) -> UserDeliveryRequest | None:
    if is_user_target(request.sender) or is_user_id_segment(request.sender):
        return None
    target = _bound_owner_target(app, request.owner)
    return replace(request, owner=target) if target is not None else None


def original_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Read a signed receipt in the receiving home's current identity scope."""
    admitted = _relay_request(app, request)
    return app._original_owner_device_copy(admitted) if admitted is not None else None


def push_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Forward an outer UID request through the selected owner's signed hop."""
    admitted = _relay_request(app, request)
    return app._submit_owner_device_copy(admitted) if admitted is not None else None
