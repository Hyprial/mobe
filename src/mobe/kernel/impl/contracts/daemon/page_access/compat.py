"""The one number a desktop page and a daemon compare before they work together.

Raise it only for a change that breaks an older page: a method removed, a parameter that
became required, a result field removed.  An addition does not count.
"""

PAGE_COMPAT = 1

__all__ = ["PAGE_COMPAT"]
