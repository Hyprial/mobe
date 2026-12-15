"""Pure daemon proxy policy normalization, resolution, bypass matching, and child projection.

All decisions derive solely from explicit inputs without reading or mutating
process environment state, touching disk, logging inputs, or invoking OS APIs.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

__all__ = [
    "ProxySnapshot",
    "ProxyUnavailableError",
    "normalize",
    "resolve",
]

_VALID_MODES = frozenset({"auto", "off", "custom"})
_ACTIVE_SOURCES = frozenset({"environment", "system", "custom", "direct"})

_DIRECT_VALUE = "direct"
_MOBE_PROXY_ENV = "MOBE_PROXY"
_MAX_ENDPOINT_LENGTH = 512
_MAX_NO_PROXY_ENTRIES = 128
_MAX_NO_PROXY_ENTRY_LENGTH = 255
_MAX_HOSTNAME_LENGTH = 253
_MAX_LABEL_LENGTH = 63
_MAX_PORT = 65535
_DEFAULT_HTTP_PORT = 80

_ENV_PROXY_PRECEDENCE = (
    ("HTTPS_PROXY", "https_proxy"),
    ("ALL_PROXY", "all_proxy"),
    ("HTTP_PROXY", "http_proxy"),
)
_ENV_NO_PROXY_NAMES = ("NO_PROXY", "no_proxy")
_SYSTEM_NO_PROXY_NAMES = ("NO", "no", "NO_PROXY", "no_proxy")
_SYSTEM_NO_PROXY_LOWER = frozenset({"no", "no_proxy"})
_SYSTEM_DISCOVERY_KEYS = frozenset({"pac", "auto", "wpad"})
_SCHEME_PROXY_EXPORT_NAMES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy")
_OPT_IN_SCRUB_KEYS = frozenset(
    {
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "ftp_proxy",
        "socks_proxy",
        "socks4_proxy",
        "socks5_proxy",
        "ws_proxy",
        "wss_proxy",
        "grpc_proxy",
        "no_proxy",
        "mobe_proxy",
    }
)

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HEX_LITERAL_RE = re.compile(r"^0x[0-9a-f]+$")

_MANDATORY_NO_PROXY: tuple[str, ...] = (
    "localhost",
    ".localhost",
    str(ipaddress.IPv4Address((127 << 24) | 1)),
    str(ipaddress.IPv4Network((127 << 24, 8))),
    str(ipaddress.IPv6Address(1)),
    str(ipaddress.IPv6Network(((0xFFFF << 32) | (127 << 24), 104))),
)

_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class ProxyUnavailableError(RuntimeError):
    """Raised when an opted-in launch requires a resolved proxy policy that is unavailable."""


@dataclass(frozen=True, slots=True)
class ProxySnapshot:
    """Immutable effective proxy policy for one resolution."""

    source: str
    value: str | None = field(repr=False)
    no_proxy: tuple[str, ...] = field(repr=False)

    def bypasses(self, host: str) -> bool:
        """Return whether ``host`` must bypass the proxy under this snapshot."""

        parsed, _ = _parse_host_or_ip(
            host,
            allow_brackets=True,
            allow_unbracketed_ipv6=True,
            allow_port=True,
            message="invalid destination host",
        )
        if isinstance(parsed, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
            return _is_loopback(parsed) or _ip_matches_rules(parsed, self.no_proxy)
        if parsed == "localhost" or parsed.endswith(".localhost"):
            return True
        return _hostname_matches_rules(parsed, self.no_proxy)

    def child_environment(
        self, base: Mapping[str, str], *, opt_in: bool = False, export_schemes: bool = True
    ) -> dict[str, str]:
        """Project this snapshot into a detached child environment mapping."""

        no_proxy_csv = ",".join(self.no_proxy)
        unavailable = _snapshot_is_unavailable(self.source, self.value)
        if opt_in:
            if unavailable:
                raise ProxyUnavailableError("daemon proxy policy is unavailable")
            env = {
                key: value
                for key, value in base.items()
                if key.lower() not in _OPT_IN_SCRUB_KEYS
            }
            assert self.value is not None
            env[_MOBE_PROXY_ENV] = self.value
            env["NO_PROXY"] = no_proxy_csv
            env["no_proxy"] = no_proxy_csv
            if export_schemes and self.value != _DIRECT_VALUE:
                for name in _SCHEME_PROXY_EXPORT_NAMES:
                    env[name] = self.value
            return env
        env = dict(base)
        if unavailable:
            env.pop(_MOBE_PROXY_ENV, None)
        else:
            assert self.value is not None
            env[_MOBE_PROXY_ENV] = self.value
        env["NO_PROXY"] = no_proxy_csv
        env["no_proxy"] = no_proxy_csv
        return env


def normalize(
    mode: str,
    endpoint: str | None,
    no_proxy: Iterable[str],
) -> tuple[str, str | None, list[str]]:
    """Validate and normalize saved daemon proxy choices."""

    if not isinstance(mode, str) or mode not in _VALID_MODES:
        raise ValueError("invalid proxy mode")
    if mode == "custom":
        if endpoint is None:
            raise ValueError("custom proxy endpoint is required")
        normalized_endpoint: str | None = _normalize_proxy_url(endpoint, require_port=True)
    else:
        if endpoint is not None:
            raise ValueError("proxy endpoint is only allowed in custom mode")
        normalized_endpoint = None
    return mode, normalized_endpoint, _normalize_saved_no_proxy(no_proxy)


def resolve(
    mode: str,
    endpoint: str | None,
    no_proxy: Iterable[str],
    *,
    environ: Mapping[str, str],
    system: Callable[[], Mapping[str, str]] | None = None,
) -> ProxySnapshot:
    """Resolve one immutable effective proxy snapshot from explicit inputs."""

    clean_mode, clean_endpoint, saved_no_proxy = normalize(mode, endpoint, no_proxy)
    base_no_proxy = tuple(dict.fromkeys((*_MANDATORY_NO_PROXY, *saved_no_proxy)))

    if clean_mode == "off":
        return ProxySnapshot(source="direct", value=_DIRECT_VALUE, no_proxy=base_no_proxy)
    if clean_mode == "custom":
        assert clean_endpoint is not None
        return ProxySnapshot(source="custom", value=clean_endpoint, no_proxy=base_no_proxy)

    if not isinstance(environ, Mapping):
        return _unavailable(base_no_proxy)

    try:
        env_no_proxy = _parse_mapping_no_proxy(environ, _ENV_NO_PROXY_NAMES)
    except ValueError:
        return _unavailable(base_no_proxy)
    merged_env = tuple(dict.fromkeys((*base_no_proxy, *env_no_proxy)))

    env_candidate = _select_env_proxy(environ)
    if env_candidate is not None:
        return _resolved_proxy("environment", env_candidate, merged_env)

    if system is None or not callable(system):
        return _unavailable(merged_env)

    try:
        raw_system = system()
    except Exception:
        return _unavailable(merged_env)
    if not isinstance(raw_system, Mapping):
        return _unavailable(merged_env)

    try:
        sys_no_proxy = _parse_mapping_no_proxy(raw_system, _SYSTEM_NO_PROXY_NAMES)
    except ValueError:
        return _unavailable(merged_env)
    merged_all = tuple(dict.fromkeys((*merged_env, *sys_no_proxy)))

    system_candidate, unsupported = _select_system_proxy(raw_system)
    if unsupported:
        return _unavailable(merged_all)
    if system_candidate is None:
        return ProxySnapshot(source="direct", value=_DIRECT_VALUE, no_proxy=merged_all)
    return _resolved_proxy("system", system_candidate, merged_all)


def _unavailable(no_proxy: tuple[str, ...]) -> ProxySnapshot:
    return ProxySnapshot(source="unavailable", value=None, no_proxy=no_proxy)


def _resolved_proxy(
    source: str, candidate: object, no_proxy: tuple[str, ...]
) -> ProxySnapshot:
    try:
        url = _normalize_proxy_url(candidate, require_port=False)
    except ValueError:
        return _unavailable(no_proxy)
    return ProxySnapshot(source=source, value=url, no_proxy=no_proxy)


def _snapshot_is_unavailable(source: str, value: str | None) -> bool:
    if source not in _ACTIVE_SOURCES or not isinstance(value, str) or not value:
        return True
    if source == "direct":
        return value != _DIRECT_VALUE
    return value == _DIRECT_VALUE


def _is_clean_ascii(value: str) -> bool:
    return value.isascii() and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _parse_port(raw_port: str, message: str) -> int:
    if (
        not raw_port
        or not raw_port.isascii()
        or not raw_port.isdigit()
        or raw_port.startswith("0")
    ):
        raise ValueError(message)
    port = int(raw_port)
    if port < 1 or port > _MAX_PORT:
        raise ValueError(message)
    return port


def _parse_ip(raw: str) -> _IPAddress | None:
    if "%" in raw:
        return None
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv4Address) and str(addr) != raw:
        return None
    return addr


def _is_unspecified(addr: _IPAddress) -> bool:
    return addr.is_unspecified or (
        isinstance(addr, ipaddress.IPv6Address)
        and addr.ipv4_mapped is not None
        and addr.ipv4_mapped.is_unspecified
    )


def _is_loopback(addr: _IPAddress) -> bool:
    return addr.is_loopback or (
        isinstance(addr, ipaddress.IPv6Address)
        and addr.ipv4_mapped is not None
        and addr.ipv4_mapped.is_loopback
    )


def _normalize_hostname(raw: str, message: str) -> str:
    if not raw or raw.startswith(".") or raw.endswith(".."):
        raise ValueError(message)
    lowered = (raw[:-1] if raw.endswith(".") else raw).lower()
    if not lowered or len(lowered) > _MAX_HOSTNAME_LENGTH:
        raise ValueError(message)
    labels = lowered.split(".")
    for label in labels:
        if not label or len(label) > _MAX_LABEL_LENGTH or not _LABEL_RE.fullmatch(label):
            raise ValueError(message)
    last_label = labels[-1]
    if last_label.isdigit() or _HEX_LITERAL_RE.fullmatch(last_label):
        raise ValueError(message)
    return lowered


def _parse_host_or_ip(
    raw: object,
    *,
    allow_brackets: bool,
    allow_unbracketed_ipv6: bool,
    allow_port: bool,
    message: str,
) -> tuple[_IPAddress | str, int | None]:
    if not isinstance(raw, str) or not _is_clean_ascii(raw):
        raise ValueError(message)
    text = raw.strip(" ")
    if not text or any(ch.isspace() for ch in text):
        raise ValueError(message)
    if any(ch in text for ch in ("/", "?", "#", "@", "\\", "%", ",")):
        raise ValueError(message)
    if text.startswith("["):
        if not allow_brackets:
            raise ValueError(message)
        inner, sep, tail = text[1:].partition("]")
        if not sep or "[" in inner or "]" in tail:
            raise ValueError(message)
        addr = _parse_ip(inner)
        if not isinstance(addr, ipaddress.IPv6Address) or _is_unspecified(addr):
            raise ValueError(message)
        port: int | None = None
        if tail:
            if not allow_port or not tail.startswith(":"):
                raise ValueError(message)
            port = _parse_port(tail[1:], message)
        return addr, port
    if "[" in text or "]" in text:
        raise ValueError(message)
    colons = text.count(":")
    if colons > 1:
        if not allow_unbracketed_ipv6:
            raise ValueError(message)
        addr = _parse_ip(text)
        if not isinstance(addr, ipaddress.IPv6Address) or _is_unspecified(addr):
            raise ValueError(message)
        return addr, None
    port = None
    if colons == 1:
        if not allow_port:
            raise ValueError(message)
        host_part, port_part = text.split(":", 1)
        port = _parse_port(port_part, message)
    else:
        host_part = text
    addr = _parse_ip(host_part)
    if isinstance(addr, ipaddress.IPv4Address):
        if _is_unspecified(addr):
            raise ValueError(message)
        return addr, port
    return _normalize_hostname(host_part, message), port


def _normalize_proxy_url(raw: object, *, require_port: bool) -> str:
    message = "invalid proxy endpoint"
    if not isinstance(raw, str) or len(raw) > _MAX_ENDPOINT_LENGTH or not _is_clean_ascii(raw):
        raise ValueError(message)
    text = raw.strip(" ")
    if not text or any(ch.isspace() for ch in text):
        raise ValueError(message)
    if any(ch in text for ch in ("\\", "?", "#", "@")) or "://" not in text:
        raise ValueError(message)
    try:
        parts = urlsplit(text)
    except ValueError:
        raise ValueError(message) from None
    if (
        parts.scheme != "http"
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or not parts.netloc
    ):
        raise ValueError(message)
    host_or_ip, port = _parse_host_or_ip(
        parts.netloc,
        allow_brackets=True,
        allow_unbracketed_ipv6=False,
        allow_port=True,
        message=message,
    )
    if port is None:
        if require_port:
            raise ValueError(message)
        port = _DEFAULT_HTTP_PORT
    if isinstance(host_or_ip, ipaddress.IPv6Address):
        return f"http://[{host_or_ip}]:{port}"
    return f"http://{host_or_ip}:{port}"


def _normalize_saved_no_proxy(no_proxy: Iterable[str]) -> list[str]:
    if not isinstance(no_proxy, Iterable) or isinstance(
        no_proxy, (str, bytes, bytearray, Mapping)
    ):
        raise ValueError("invalid no_proxy list")
    items = list(no_proxy)
    if len(items) > _MAX_NO_PROXY_ENTRIES:
        raise ValueError("too many no_proxy entries")
    return list(
        dict.fromkeys(
            _normalize_no_proxy_entry(item, allow_inherited=False) for item in items
        )
    )


def _normalize_no_proxy_entry(raw: object, *, allow_inherited: bool) -> str:
    message = "invalid no_proxy entry"
    if not isinstance(raw, str) or not _is_clean_ascii(raw):
        raise ValueError(message)
    if not allow_inherited and len(raw) > _MAX_NO_PROXY_ENTRY_LENGTH:
        raise ValueError(message)
    text = raw.strip(" ")
    if not text or any(ch.isspace() for ch in text):
        raise ValueError(message)
    if any(ch in text for ch in ("?", "#", "@", "\\", "%", ",")):
        raise ValueError(message)
    if allow_inherited:
        if text.lower() == "<local>":
            return "<local>"
        if text == "*":
            return "*"
        if text.endswith(".*"):
            parts = text[:-2].split(".")
            if not 1 <= len(parts) <= 3:
                raise ValueError(message)
            try:
                network = ipaddress.IPv4Address(".".join(parts + ["0"] * (4 - len(parts))))
            except ValueError:
                raise ValueError(message) from None
            return str(ipaddress.IPv4Network((network, len(parts) * 8)))
        if text.startswith("*."):
            if any(ch in text[2:] for ch in ("*", "/", ":")):
                raise ValueError(message)
            return f".{_normalize_hostname(text[2:], message)}"
        if "*" in text:
            raise ValueError(message)
        if "/" in text:
            return _normalize_cidr(text, message)
    elif "*" in text or "/" in text:
        raise ValueError(message)
    if text.startswith("."):
        return f".{_normalize_hostname(text[1:], message)}"
    host_or_ip, _ = _parse_host_or_ip(
        text,
        allow_brackets=True,
        allow_unbracketed_ipv6=True,
        allow_port=False,
        message=message,
    )
    return str(host_or_ip)


def _normalize_cidr(text: str, message: str) -> str:
    if text.count("/") != 1 or "[" in text or "]" in text:
        raise ValueError(message)
    raw_ip, raw_prefix = text.split("/", 1)
    if (
        not raw_prefix
        or not raw_prefix.isascii()
        or not raw_prefix.isdigit()
        or (len(raw_prefix) > 1 and raw_prefix.startswith("0"))
    ):
        raise ValueError(message)
    addr = _parse_ip(raw_ip)
    if addr is None:
        raise ValueError(message)
    prefix = int(raw_prefix)
    max_prefix = 32 if isinstance(addr, ipaddress.IPv4Address) else 128
    if prefix > max_prefix:
        raise ValueError(message)
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


def _parse_mapping_no_proxy(
    mapping: Mapping[str, str], names: tuple[str, ...]
) -> list[str]:
    entries: list[str] = []
    for name in names:
        raw = mapping.get(name)
        if raw is None:
            continue
        if isinstance(raw, str):
            if not _is_clean_ascii(raw):
                raise ValueError("invalid no_proxy entry")
            tokens: Iterable[object] = raw.split(",")
        elif isinstance(raw, Iterable) and not isinstance(raw, (bytes, bytearray, Mapping)):
            tokens = raw
        else:
            raise ValueError("invalid no_proxy list")
        for token in tokens:
            if not isinstance(token, str) or not _is_clean_ascii(token):
                raise ValueError("invalid no_proxy entry")
            trimmed = token.strip(" ")
            if trimmed:
                entries.append(_normalize_no_proxy_entry(trimmed, allow_inherited=True))
    return entries


def _is_present(raw: object) -> bool:
    if raw is None:
        return False
    return raw.strip(" ") != "" if isinstance(raw, str) else True


def _select_env_proxy(environ: Mapping[str, str]) -> object | None:
    for upper, lower in _ENV_PROXY_PRECEDENCE:
        if _is_present(environ.get(upper)):
            return environ.get(upper)
        if _is_present(environ.get(lower)):
            return environ.get(lower)
    return None


def _select_system_proxy(system_map: Mapping[str, str]) -> tuple[object | None, bool]:
    for key, value in system_map.items():
        if not isinstance(key, str):
            return None, True
        if key.lower() in _SYSTEM_DISCOVERY_KEYS and _is_present(value):
            return None, True
    for upper, lower in (("HTTPS", "https"), ("HTTP", "http")):
        if upper in system_map and _is_present(system_map[upper]):
            return system_map[upper], False
        if lower in system_map and _is_present(system_map[lower]):
            return system_map[lower], False
    for key, value in system_map.items():
        if key.lower() not in _SYSTEM_NO_PROXY_LOWER and _is_present(value):
            return None, True
    return None, False


def _ip_matches_rules(addr: _IPAddress, rules: tuple[str, ...]) -> bool:
    mapped_v6 = (
        ipaddress.IPv6Address((0xFFFF << 32) | int(addr))
        if isinstance(addr, ipaddress.IPv4Address)
        else None
    )
    mapped_v4 = addr.ipv4_mapped if isinstance(addr, ipaddress.IPv6Address) else None
    for rule in rules:
        if rule == "*":
            return True
        if "/" in rule:
            try:
                net = ipaddress.ip_network(rule, strict=False)
            except ValueError:
                continue
            if addr.version == net.version and addr in net:
                return True
            if mapped_v6 is not None and isinstance(net, ipaddress.IPv6Network) and mapped_v6 in net:
                return True
            if mapped_v4 is not None and isinstance(net, ipaddress.IPv4Network) and mapped_v4 in net:
                return True
            continue
        rule_ip = _parse_ip(rule)
        if rule_ip is None:
            continue
        if rule_ip == addr:
            return True
        if mapped_v4 is not None and rule_ip == mapped_v4:
            return True
        if isinstance(rule_ip, ipaddress.IPv6Address) and rule_ip.ipv4_mapped == addr:
            return True
    return False


def _hostname_matches_rules(hostname: str, rules: tuple[str, ...]) -> bool:
    for rule in rules:
        if rule == "<local>" and "." not in hostname:
            return True
        if rule == "*" or rule == hostname:
            return True
        if rule.startswith("*.") and hostname.endswith(rule[1:]):
            return True
        if rule.startswith(".") and hostname.endswith(rule):
            return True
    return False
