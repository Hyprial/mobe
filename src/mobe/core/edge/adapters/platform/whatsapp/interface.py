"""Public face of the WhatsApp adapter for the app process roots."""

from .worker.tryx_driver import create_driver

__all__ = ["create_driver"]
