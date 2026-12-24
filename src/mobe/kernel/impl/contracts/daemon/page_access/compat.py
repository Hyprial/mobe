"""The numbers an installed app and a daemon compare: one for talking at all, one per method.

``PAGE_COMPAT`` covers only the handshake and the envelope of a call.  Raise it when an older
page could no longer open a window or send a call.

``METHOD_COMPAT`` lists the methods whose number is no longer 1.  Raise a method's number when
an app built before the change would fail or show something wrong: only that method and its
preview are switched off there.  ``scripts/ci/check_method_compat.py`` asks for it; a field
that keeps its shape and changes its meaning is invisible to that check, so whoever changes
it raises the number.  Never lower or delete a number, not even with its method: a method
that comes back under the same name must not match an older app.
"""

from collections.abc import Mapping
from types import MappingProxyType

PAGE_COMPAT = 1
METHOD_COMPAT: Mapping[str, int] = MappingProxyType({})

__all__ = ["METHOD_COMPAT", "PAGE_COMPAT"]
