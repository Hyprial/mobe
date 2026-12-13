"""Signed UID delivery and original receipts for the bound receiving home."""

from dataclasses import replace
from typing import Any

from mobe.core.runtime.ports.interface import UserDeliveryRequest, UserDeliveryResult
from mobe.kernel import canonical_user_uri, is_user_id_segment


def _bound_owner_target(app: Any, owner: str) -> str | None:
    if not isinstance(owner, str) or not is_user_id_segment(owner) or owner != app._bound_inbox_uid():
        return None
    return canonical_user_uri(owner)


def accepts_owner_copy(app: Any, owner: str) -> bool:
    """Only the selected device accepts new deliveries to this bound UID."""
    target = _bound_owner_target(app, owner)
    return target is not None and app._owner_copy_policy(target) is not None


def original_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Read a signed receipt in the receiving home's current identity scope."""
    target = _bound_owner_target(app, request.owner)
    if target is None:
        return None
    return app._original_owner_device_copy(replace(request, owner=target))


def push_owner_copy(app: Any, request: UserDeliveryRequest) -> UserDeliveryResult | None:
    """Forward an outer UID request through the selected owner's signed hop."""
    target = _bound_owner_target(app, request.owner)
    if target is None:
        return None
    return app._submit_owner_device_copy(replace(request, owner=target))
