"""Local capabilities required to compose one organization-scoped sync channel."""

from collections.abc import Iterable
from typing import Protocol


class DeviceAuthenticationRejected(Exception):
    """A device seal could not authenticate an incoming packet."""


class DeviceSeal(Protocol):
    """Bound to the channel's organization and local device by its provider."""

    def seal(self, recipient: str, content: bytes) -> bytes:
        """Encrypt and authenticate the content for the recipient's device."""
        ...

    def open(self, packet: bytes) -> tuple[str, bytes] | None:
        """Return the authenticated sender and plaintext, or reject authentication.

        Return None or translate the provider's authentication failure to
        DeviceAuthenticationRejected.
        """
        ...


class SyncAdmission(Protocol):
    """Read current local authority independently of the synchronized document."""

    def device_active(self, device: str) -> bool:
        """Require an in-use device in the local signed organization roster."""
        ...

    def can_sync(self, peer: str, conversation: str) -> bool:
        """Require both members, including authority for the local Agent if applicable."""
        ...


class SyncDocuments(Protocol):
    """Resolve local files and arrival indexes by logical conversation ID.

    Raise the runtime port's StorageError on storage failures. A merge whose
    outcome is unknown is retried using the vector that actually reached disk.
    """

    def list_conversations(self) -> Iterable[str]: ...

    def state_vector(self, conversation: str) -> bytes:
        """Return the durable vector, or b'' for a missing local document."""
        ...

    def delta(self, conversation: str, vector: bytes) -> bytes | None:
        """Return one snapshot's delta, b'' for no changes, or None if missing."""
        ...

    def merge(self, conversation: str, delta: bytes) -> None:
        """Atomically apply only to this document, preserving unknown entries.

        Resolve the local home, record arrival before notification, and leave the
        document unchanged if the update fails before committing. The caller may
        retry by reading the durable vector again.
        """
        ...
