"""Verified, bounded acquisition of pinned hc archives."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import http.client
from pathlib import Path
import ssl
import time
import urllib.request
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request

from mobe.core.edge.adapters.transport.network.interface import url_opener
from mobe.kernel import secure_private_directory
from mobe.kernel import user_agent
from mobe.kernel import with_user_agent

from .lock import HcAcquisitionError
from .lock import HcTargetSpec


OpenUrl = Callable[..., object]
Sleep = Callable[[float], None]

_NON_RETRYABLE_PROXY_CATEGORIES = frozenset(
    {
        "proxy_unavailable",
        "proxy_invalid",
        "destination_invalid",
        "destination_ambiguous",
        "destination_unspecified",
        "destination_misdirected",
        "destination_mixed",
    }
)


def _resolve_opener(
    opener: OpenUrl | None,
    home: Path | None,
    environ: Mapping[str, str] | None,
) -> OpenUrl:
    if opener is not None:
        return opener
    if home is not None:
        from mobe.core.app.configuration.daemon_proxy import DaemonProxy, StoreUnavailable

        try:
            handler = DaemonProxy.for_home(home, environ=environ).handler()
        except StoreUnavailable:
            raise HcAcquisitionError(
                "unable to download pinned hc archive: proxy_unavailable",
                category="proxy_unavailable",
            ) from None
        return urllib.request.build_opener(handler).open
    return url_opener(environ)[0]


def _transport_category(error: Exception, *, managed: bool) -> str:
    if managed:
        from mobe.core.app.configuration.daemon_proxy import DaemonProxyTransportError

        if isinstance(error, DaemonProxyTransportError):
            return error.category
    if isinstance(error, ssl.SSLError) or (
        isinstance(error, URLError) and isinstance(error.reason, ssl.SSLError)
    ):
        return "tls_failed"
    if isinstance(error, TimeoutError) or (
        isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
    ):
        return "download_timeout"
    return "download_failed"


def download_hc_archive(
    target: HcTargetSpec,
    destination: Path,
    *,
    opener: OpenUrl | None = None,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    sleep: Sleep = time.sleep,
    attempts: int = 3,
    timeout: float = 30.0,
) -> Path:
    """Download one archive and verify its exact size before its digest."""
    if attempts < 1:
        raise ValueError("download attempts must be positive")
    destination = Path(destination)
    open_url = _resolve_opener(opener, home, environ)
    secure_private_directory(destination.parent, create=True)
    request = Request(target.url, headers=with_user_agent({}, user_agent("daemon")))
    last_message = "unable to download pinned hc archive: download_failed"
    last_category = "download_failed"
    for attempt in range(attempts):
        temporary = destination.parent / f".download-{uuid.uuid4().hex}"
        try:
            with open_url(request, timeout=timeout) as response:
                actual_size = 0
                digest = hashlib.sha256()
                with temporary.open("wb") as output:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        actual_size += len(chunk)
                        if actual_size > target.size:
                            raise HcAcquisitionError(
                                f"hc archive exceeds expected size {target.size}",
                                category="size_mismatch",
                            )
                        output.write(chunk)
                        digest.update(chunk)
            if actual_size != target.size:
                raise HcAcquisitionError(
                    f"hc archive size mismatch: expected {target.size}, got {actual_size}",
                    category="size_mismatch",
                )
            actual_digest = digest.hexdigest()
            if actual_digest != target.sha256:
                raise HcAcquisitionError(
                    "hc archive sha256 mismatch",
                    category="sha256_mismatch",
                )
            temporary.replace(destination)
            return destination
        except HcAcquisitionError as error:
            last_message = str(error)
            last_category = error.category or "verification_failed"
        except HTTPError as error:
            code = error.code
            error.close()
            if code < 500:
                last_message = f"hc archive request failed with HTTP {code}"
                last_category = "http_error"
                break
            last_category = "http_server_error"
            last_message = "unable to download pinned hc archive: http_server_error"
        except (OSError, http.client.HTTPException) as error:
            last_category = _transport_category(error, managed=home is not None and opener is None)
            last_message = f"unable to download pinned hc archive: {last_category}"
            if last_category in _NON_RETRYABLE_PROXY_CATEGORIES:
                break
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        if attempt + 1 < attempts:
            sleep(0.5 * (2**attempt))
    raise HcAcquisitionError(last_message, category=last_category) from None


__all__ = ["download_hc_archive"]
