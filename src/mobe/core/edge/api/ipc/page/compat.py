"""The number a desktop page and a daemon compare before they can talk at all.

It covers only the handshake and the envelope of a call.  Raise it when an older page could
no longer open a window or send a call.  A changed method never raises it: that method has
its own number, and only that method is switched off.
"""

PAGE_COMPAT = 1

__all__ = ["PAGE_COMPAT"]
