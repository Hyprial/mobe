"""One rule for how the CLI's own urllib traffic reaches the internet.

urllib reads ``ALL_PROXY`` into ``getproxies()`` as an ``all`` entry that
``ProxyHandler`` never applies to http or https, so a shell exporting only
``ALL_PROXY`` sent the CLI's requests DIRECT -- while curl, which honours
``ALL_PROXY``, went through the proxy.  Observed on a member's macOS host
during the self-hosted headscale cutover: the sidecar download failed with
Python "SSL: UNEXPECTED_EOF" and the login poll to the issuer kept being
reset, both on the direct route curl never took.

The rule is the workers' one (:func:`mobe.agents.environment.
derived_proxy_environment`): an explicit per-scheme proxy wins; otherwise an
http(s) ``ALL_PROXY`` covers both schemes.  Only that derived case needs its
own opener (it also proxies redirects).  Every other case keeps urllib's
default opener, unchanged.  urllib cannot speak SOCKS, so a SOCKS
``ALL_PROXY`` is reported as a fixed unsupported route category instead
of including the raw proxy value.
"""

from __future__ import annotations

import os
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from mobe.core.runtime.ports import derived_proxy_environment

__all__ = ["proxy_opener", "url_opener"]


def proxy_opener(
    environ: Mapping[str, str] | None = None,
) -> tuple[urllib.request.OpenerDirector | None, str]:
    """A custom opener only where urllib gets the route wrong, plus a note.

    Returns ``(None, note)`` when urllib's default opener already routes
    correctly; the note says which route a request takes, for error text.
    """

    env = os.environ if environ is None else environ
    derived = derived_proxy_environment(env)
    if derived:
        proxy = derived["HTTPS_PROXY"]
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(handler), "environment_all_proxy"
    explicit = (
        env.get("HTTPS_PROXY") or env.get("https_proxy")
        or env.get("HTTP_PROXY") or env.get("http_proxy")
    )
    if explicit:
        return None, "environment_proxy"
    catch_all = env.get("ALL_PROXY") or env.get("all_proxy")
    if catch_all:
        return None, "unsupported_all_proxy"
    return None, "platform_default"


def url_opener(
    environ: Mapping[str, str] | None = None,
    *,
    follow_redirects: bool = True,
) -> tuple[Callable[..., Any], str]:
    """``(open, note)``: ``urllib.request.urlopen`` unless a route is needed."""

    opener, note = proxy_opener(environ)
    if not follow_redirects:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
                return None

        handlers: list[Any] = [_NoRedirect()]
        if opener is not None:
            handlers.extend(
                handler
                for handler in opener.handlers
                if isinstance(handler, urllib.request.ProxyHandler)
            )
        return urllib.request.build_opener(*handlers).open, note
    return (opener.open if opener is not None else urllib.request.urlopen), note
