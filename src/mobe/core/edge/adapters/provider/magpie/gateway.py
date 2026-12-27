"""Loopback-only discovery and bounded Magpie directory reads."""

import http.client
import ipaddress
import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import PrivateAccessUnsupported, read_private_file


PROBE_TIMEOUT = 2
ADMIN_READ_TIMEOUT = 6
WRITE_TIMEOUT = 15


def request_timeout(token: str | None, payload: dict | None) -> int:
    """Seconds one gateway exchange may take.

    Writes keep the long bound. Authenticated admin reads such as the provider
    directory may wait on upstream discovery, so they get their own bound; two of
    them plus the quick probes still fit the GUI host's 15 second request budget.
    Unauthenticated probes stay short.
    """
    if payload is not None:
        return WRITE_TIMEOUT
    return PROBE_TIMEOUT if token is None else ADMIN_READ_TIMEOUT


@dataclass(frozen=True, slots=True)
class Gateway:
    host: str
    port: int
    pid: int | None = None

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def get(self, path: str, *, token: str | None = None) -> dict:
        return self.request(path, token=token)

    def request(self, path: str, *, token: str | None, payload: dict | None = None) -> dict:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=request_timeout(token, payload))
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            if payload is None:
                connection.request("GET", path, headers=headers)
            else:
                headers['Content-Type'] = 'application/json'
                connection.request('POST', path, json.dumps(payload).encode(), headers)
            response = connection.getresponse()
            if path == '/v1/systemone' and response.status != 200:
                raise ModelProviderError('decision_refused', gateway_status=response.status)
            if response.status == 204 and path.endswith(('/cancel', '/callback')):
                return {}
            if response.status == 400 and token is not None:
                reason = 'request_refused'
                raw = response.read(8192)
                if b"that's the only key in use" in raw:
                    reason = 'last_key_in_use'
                elif b'subscription accounts are off' in raw:
                    reason = 'account_discovery_disabled'
                raise ModelProviderError(reason)
            if response.status != 200:
                reasons = {401: 'authorization_rejected', 403: 'authorization_rejected', 404: 'target_not_found'}
                raise ModelProviderError(reasons.get(response.status, 'gateway_response'))
            body = response.read(4 * 1024 * 1024 + 1)
            if len(body) > 4 * 1024 * 1024:
                raise ModelProviderError("gateway_response")
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ModelProviderError("gateway_response")
            return data
        except ConnectionRefusedError:
            raise ModelProviderError("gateway_offline") from None
        except TimeoutError:
            raise ModelProviderError("gateway_response", detail="timeout") from None
        except (http.client.HTTPException, OSError, ValueError, RecursionError):
            raise ModelProviderError("gateway_response") from None
        finally:
            connection.close()

    def verify(self) -> str | None:
        try:
            data = self.get("/")
        except ModelProviderError as error:
            if error.reason in ("gateway_offline", "gateway_response"):
                raise
            raise ModelProviderError("gateway_identity") from None
        pid = data.get("pid")
        if data.get("name") != "magpie" or type(pid) is not int or pid <= 0:
            raise ModelProviderError("gateway_identity")
        if self.pid is not None and pid != self.pid:
            raise ModelProviderError("gateway_identity")
        version = data.get("version")
        return version if isinstance(version, str) and version else None

    def catalog(self) -> tuple[str, ...]:
        self.verify()
        rows = self.get("/v1/models").get("data")
        if not isinstance(rows, list):
            raise ModelProviderError("gateway_response")
        ids = []
        for row in rows:
            model = row.get("id") if isinstance(row, dict) else None
            if not isinstance(model, str) or not model:
                raise ModelProviderError("gateway_response")
            ids.append(model)
        return tuple(dict.fromkeys(ids))


def receipt_path() -> Path:
    """Where a running Magpie writes its address."""
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path.home() / ".config"
    return config / "magpie" / "gateway.json"


def discover(*, require_receipt: bool = False) -> Gateway:
    addr = None if require_receipt else os.environ.get("MAGPIE_ADDR")
    pid = None
    if not addr:
        try:
            raw, _ = read_private_file(receipt_path(), max_bytes=8192)
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise ValueError
            addr, pid = record.get("addr"), record.get("pid")
            if not isinstance(addr, str) or type(pid) is not int or pid <= 0:
                raise ValueError
        except FileNotFoundError:
            if require_receipt:
                raise ModelProviderError("gateway_identity") from None
            addr = "127.0.0.1:3425"
        except (ValueError, RecursionError, OSError, PrivateAccessUnsupported):
            raise ModelProviderError("gateway_discovery") from None
    try:
        if any(c.isspace() or ord(c) < 32 or c in "@/#?%\\" for c in addr):
            raise ValueError
        parts = urlsplit("//" + addr)
        port = parts.port
        if not port:
            raise ValueError
        host = parts.hostname
        if host is None and pid is None:
            raise ValueError
        if host == "localhost" or host is None:
            host = "127.0.0.1"
        ip = ipaddress.ip_address(host)
        if ip.is_unspecified and pid is not None:
            ip = ipaddress.ip_address("::1" if ip.version == 6 else "127.0.0.1")
        if not ip.is_loopback:
            raise ValueError
        return Gateway(str(ip), port, pid)
    except ValueError:
        raise ModelProviderError("gateway_address") from None
