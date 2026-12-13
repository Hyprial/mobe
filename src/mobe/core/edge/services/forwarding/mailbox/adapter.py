# Decision record:
# - Provides actor commands (_MailboxSealSidecar, _MailboxOpenSidecar),
#   ForwardingMailboxMixin for ForwardingSidecarSupervisor, and the unified
#   injectable SidecarMailboxAdapter for both authority and requester paths.
"""Unified injectable Python adapter for P2 sidecar mailbox operations."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Self

from ..policy import ForwardingSidecarError
from .wire import MAILBOX_CANCELLED, validate_bound_invite_params


@dataclass(frozen=True, slots=True)
class _MailboxSealSidecar:
    operation_id: str
    binding: Mapping[str, Any]
    payload: str
    timeout: float | None = None
    deadline: float | None = None
    cancel: threading.Event | None = None


@dataclass(frozen=True, slots=True)
class _MailboxOpenSidecar:
    operation_id: str
    authority_server_public: str
    binding: Mapping[str, Any]
    ciphertext: str
    timeout: float | None = None
    deadline: float | None = None
    cancel: threading.Event | None = None


class ForwardingMailboxMixin:
    """Supervisor forwarding methods for mailbox-seal, mailbox-open, bound invite."""

    def mailbox_seal(
        self,
        *,
        binding: Mapping[str, Any],
        payload: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, str]:
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar mailbox-seal operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running",
                code="AUTHORITY_UNREACHABLE",
            )
        return backend.controller.mailbox_seal(
            binding=binding,
            payload=payload,
            timeout=timeout,
            cancel=cancel,
        )

    def mailbox_open(
        self,
        *,
        authority_server_public: str,
        binding: Mapping[str, Any],
        ciphertext: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar mailbox-open operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running",
                code="AUTHORITY_UNREACHABLE",
            )
        return backend.controller.mailbox_open(
            authority_server_public=authority_server_public,
            binding=binding,
            ciphertext=ciphertext,
            timeout=timeout,
            cancel=cancel,
        )

    def create_bound_invite(
        self,
        *,
        operation_id: str,
        tailnet_id: str,
        space_id: str,
        expires_at_ms: int,
        bound_owner: str,
        bound_subject: str,
        bound_client_public: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar create-bound-invite operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        params = validate_bound_invite_params(
            operation_id=operation_id,
            tailnet_id=tailnet_id,
            space_id=space_id,
            expires_at_ms=expires_at_ms,
            bound_owner=bound_owner,
            bound_subject=bound_subject,
            bound_client_public=bound_client_public,
        )
        return self.membership_request("invite-create", params, timeout=timeout)


@dataclass(frozen=True, slots=True)
class SidecarMailboxAdapter:
    """Unified injectable sidecar stdio adapter for authority and requester."""

    derive_client_key: Callable[..., str]
    mailbox_seal: Callable[..., dict[str, str]]
    mailbox_open: Callable[..., dict[str, Any]]
    create_bound_invite: Callable[..., dict[str, Any]]

    @classmethod
    def from_supervisor(cls, supervisor: Any) -> Self:
        return cls(
            derive_client_key=supervisor.derive_client_key,
            mailbox_seal=supervisor.mailbox_seal,
            mailbox_open=supervisor.mailbox_open,
            create_bound_invite=supervisor.create_bound_invite,
        )

    @classmethod
    def from_controller(cls, controller: Any) -> Self:
        return cls(
            derive_client_key=controller.derive_client_key,
            mailbox_seal=controller.mailbox_seal,
            mailbox_open=controller.mailbox_open,
            create_bound_invite=controller.create_bound_invite,
        )
