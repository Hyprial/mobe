"""The request catalog uses the adapter classifier without loading platform implementations at startup."""

__all__ = ["is_adapter_provider"]


def is_adapter_provider(value: object) -> bool:
    from .spec import is_adapter_platform

    return is_adapter_platform(value)
