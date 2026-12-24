"""Measure package sources by downloading the same small sample from each.

Latency alone misleads: a slow source can answer quickly.  Each source must
deliver one index page and the first bytes of a real package file.  The first
one to finish wins, except that the official source runs alone for the head
start, so a user it serves well never contacts a mirror.

A sample the official source refuses or serves with other bytes has expired.
Nothing can be measured then and the official source is used, as before this
feature existed.  A mirror in that state is only left out.

A download that lost is told to stop, but one blocked read cannot be cut short:
its thread ends when that read returns or reaches the limit it started with.
Looking up a host name has no such limit.  The threads are daemons and their
late results are dropped, so neither a start nor an exit waits for them.

The proxies are those of the environment uv gets.  A proxy urllib cannot use,
such as SOCKS, leaves every source unavailable rather than measured directly.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import unescape
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from mobe.kernel.impl.manysys import system_proxy_settings
from mobe.kernel.impl.package_source.catalog import PackageSample, PackageSource
from mobe.kernel.impl.primitives.outbound import user_agent, with_user_agent

OFFICIAL_ALONE_SECONDS = 1.0
LIMIT_SECONDS = 3.0

_INDEX_BYTES = 1 << 20
_CHUNK_BYTES = 64 * 1024
_ACCEPT = "application/vnd.pypi.simple.v1+json, text/html;q=0.5"
_LINK = re.compile(r"""\bhref\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'>]+))""", re.IGNORECASE)

_DELIVERED = "delivered"
_UNAVAILABLE = "unavailable"
_UNUSABLE = "unusable"


@dataclass(frozen=True, slots=True)
class Measurement:
    """The source that delivered first; ``None`` when none did in time."""

    source: PackageSource | None
    reason: str
    seconds: float


class _Unusable(Exception):
    """The source answered, but not with what a package source must serve."""


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or {"https": 443, "http": 80}.get(parts.scheme)


def _links(page: str) -> list[str]:
    """The file links of an index page, in either form an index may answer with."""

    if page.lstrip().startswith("{"):
        try:
            return [str(item["url"]) for item in json.loads(page)["files"]]
        except (KeyError, TypeError, ValueError):
            return []
    return [unescape("".join(match)) for match in _LINK.findall(page)]


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to the same scheme, host and port."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        if _origin(req.full_url) != _origin(newurl):
            raise urllib.error.URLError("redirected to another host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _child_proxies(environ: Mapping[str, str]) -> dict[str, str]:
    """The proxies uv will use: its environment's, else the system's.

    The system's count only when this process has none in its environment
    either: an environment prepared without them asks for a direct route.  uv
    does not run a proxy script, so settings that need one mean a direct route.
    """

    def named(source: Mapping[str, str]) -> dict[str, str]:
        found = {}
        for scheme in ("http", "https", "all", "no"):
            value = source.get(f"{scheme}_proxy") or source.get(f"{scheme}_proxy".upper())
            if value:
                found[scheme] = value
        return found

    proxies = named(environ)
    if not proxies.keys() - {"no"} and not named(os.environ).keys() - {"no"}:
        try:
            proxies = {**system_proxy_settings(), **proxies}
        except ValueError as error:
            if "automatic proxy configuration" not in str(error):
                raise
    return proxies


class _ChildProxyHandler(urllib.request.BaseHandler):
    """Route a request through the proxies of the uv child."""

    handler_order = 100

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._proxies = _child_proxies(environ)

    def _route(self, request: Any) -> None:
        proxy = self._proxies.get(request.type) or self._proxies.get("all")
        if not proxy or urllib.request.proxy_bypass_environment(request.host, self._proxies):
            return
        parts = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        if parts.scheme != "http" or not parts.hostname:
            raise urllib.error.URLError("unsupported proxy")
        if parts.username is not None:
            pair = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
            token = base64.b64encode(pair.encode()).decode("ascii")
            request.add_unredirected_header("Proxy-authorization", f"Basic {token}")
        request.set_proxy(parts.netloc.rpartition("@")[2], "http")

    http_open = _route
    https_open = _route


class _Download:
    """The sample of one source, fetched on its own thread."""

    def __init__(
        self,
        source: PackageSource,
        sample: PackageSample,
        environ: Mapping[str, str],
        deadline: float,
        over: threading.Event,
        results: queue.SimpleQueue[tuple[PackageSource, str]],
    ) -> None:
        self._source = source
        self._sample = sample
        self._environ = environ
        self._deadline = deadline
        self._over = over
        self._results = results
        threading.Thread(target=self._run, name="mobe-package-source", daemon=True).start()

    def _run(self) -> None:
        outcome = _UNAVAILABLE
        try:
            self._opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                _ChildProxyHandler(self._environ),
                _SameOriginRedirects(),
            )
            self._check_index()
            self._check_file()
            outcome = _DELIVERED
        except _Unusable:
            outcome = _UNUSABLE
        except urllib.error.HTTPError as error:
            error.close()
            if error.code in (404, 410):
                outcome = _UNUSABLE
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            self._results.put((self._source, outcome))

    def _read(self, url: str, limit: int, headers: Mapping[str, str]) -> bytes:
        body = bytearray()
        request = urllib.request.Request(
            url, headers=with_user_agent(headers, user_agent("package-source"))
        )
        with self._opener.open(request, timeout=self._remaining()) as response:
            while len(body) < limit:
                self._remaining()
                chunk = response.read1(min(_CHUNK_BYTES, limit - len(body)))
                if not chunk:
                    if response.length:
                        raise OSError("the connection ended early")
                    break
                body += chunk
        return bytes(body)

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0 or self._over.is_set():
            raise TimeoutError("the measurement is over")
        return remaining

    def _check_index(self) -> None:
        url = f"{self._source.index_url}/{self._sample.project}/"
        page = self._read(url, _INDEX_BYTES, {"Accept": _ACCEPT}).decode("utf-8", "replace")
        links = [urljoin(url, link) for link in _links(page)]
        if not links:
            raise _Unusable("not an index page")
        if self._source.files_on_index_host and any(
            _origin(link) != _origin(url) for link in links
        ):
            raise _Unusable("files are on another host")

    def _check_file(self) -> None:
        size = self._sample.size
        body = self._read(
            f"{self._source.files_url}/{self._sample.path}",
            size,
            {"Range": f"bytes=0-{size - 1}"},
        )
        if hashlib.sha256(body).hexdigest() != self._sample.sha256:
            raise _Unusable("other bytes")


def measure(
    environ: Mapping[str, str],
    *,
    official: PackageSource | None,
    mirrors: Sequence[PackageSource],
    sample: PackageSample,
    head_start: float = OFFICIAL_ALONE_SECONDS,
    limit: float = LIMIT_SECONDS,
) -> Measurement:
    """Return the first source to deliver ``sample``, within ``limit`` seconds.

    ``official`` runs alone for ``head_start`` seconds or until it fails;
    ``None`` measures only the mirrors, after the official source failed uv.
    """

    started = time.monotonic()
    deadline = started + limit
    over = threading.Event()
    results: queue.SimpleQueue[tuple[PackageSource, str]] = queue.SimpleQueue()

    def begin(source: PackageSource) -> None:
        _Download(source, sample, environ, deadline, over, results)

    def finished(source: PackageSource | None, reason: str) -> Measurement:
        return Measurement(source, reason, time.monotonic() - started)

    waiting = list(mirrors)
    running = 0
    try:
        if official is not None:
            begin(official)
            running = 1
        while waiting or running:
            alone = official is not None and bool(waiting) and running == 1
            until = min(deadline, started + head_start) if alone else deadline
            outcome = None
            if running:
                try:
                    source, outcome = results.get(timeout=max(0.0, until - time.monotonic()))
                    running -= 1
                except queue.Empty:
                    if time.monotonic() >= deadline:
                        return finished(None, "no source was fast enough")
            if outcome == _DELIVERED:
                return finished(source, "fast enough" if alone else "finished first")
            if outcome == _UNUSABLE and source == official:
                return finished(None, "the sample has expired")
            if waiting:
                for mirror in waiting:
                    begin(mirror)
                running += len(waiting)
                waiting = []
        return finished(None, "no source is available")
    finally:
        over.set()
