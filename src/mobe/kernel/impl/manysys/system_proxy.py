# Decision record (manysys/system_proxy, N1-OS 2026-12-12):
# - Isolates static OS proxy lookup behind mobe.kernel.manysys.system_proxy_settings
#   using standard-library platform mechanisms (CoreFoundation/SystemConfiguration
#   via ctypes + plistlib on darwin, winreg on win32, empty mapping on linux/other)
#   without inspecting process proxy environment variables or running external tools.
# - Raises fixed, platform-neutral ValueError messages on unreadable, unsupported,
#   credential-bearing, or PAC/WPAD-only configurations so callers never silently
#   fall back to direct transport and never leak raw proxy settings in errors.
"""Static OS proxy lookup without process environment inspection."""

from __future__ import annotations

from collections.abc import Mapping
import ctypes
import plistlib
import sys
from typing import Any
from urllib.parse import urlsplit


_CF_PLIST_BINARY_FORMAT = 200
_DARWIN_SC_FRAMEWORK = (
    "/System/Library/Frameworks/SystemConfiguration.framework/SystemConfiguration"
)
_DARWIN_CF_FRAMEWORK = (
    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
)
_WINDOWS_INTERNET_SETTINGS = (
    r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
)
_DARWIN_UNSUPPORTED_FLAGS = (
    "SOCKSEnable",
    "FTPEnable",
    "GopherEnable",
    "RTSPEnable",
)

_UNREADABLE_ERROR = "system proxy settings are unreadable"
_UNSUPPORTED_ERROR = "system proxy settings use an unsupported configuration"
_PAC_UNSUPPORTED_ERROR = (
    "system proxy settings use unsupported automatic proxy configuration"
)


def _has_control_or_space(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in text)


def _is_enabled(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    raise ValueError(_UNREADABLE_ERROR)


def _validate_port(port: object) -> int | None:
    if port is None:
        return None
    if isinstance(port, bool) or not isinstance(port, int) or port <= 0 or port > 65535:
        raise ValueError(_UNREADABLE_ERROR)
    return port


def _validate_scheme_url(cleaned: str, *, port: int | None = None) -> str:
    try:
        parsed = urlsplit(cleaned)
        parsed_port = parsed.port
    except ValueError:
        raise ValueError(_UNREADABLE_ERROR) from None
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(_UNSUPPORTED_ERROR)
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        raise ValueError(_UNSUPPORTED_ERROR)
    if not parsed.hostname:
        raise ValueError(_UNREADABLE_ERROR)
    if port is not None and parsed_port is None:
        host_part = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        return f"{parsed.scheme.lower()}://{host_part}:{port}"
    return cleaned


def _format_darwin_proxy(host: object, port: object, user: object) -> str:
    if user is not None and user != "":
        raise ValueError(_UNSUPPORTED_ERROR)
    if not isinstance(host, str):
        raise ValueError(_UNREADABLE_ERROR)
    cleaned = host.strip()
    if not cleaned or _has_control_or_space(cleaned):
        raise ValueError(_UNREADABLE_ERROR)
    validated_port = _validate_port(port)
    if "://" in cleaned:
        return _validate_scheme_url(cleaned, port=validated_port)
    if "@" in cleaned:
        raise ValueError(_UNSUPPORTED_ERROR)
    if ":" in cleaned and not (cleaned.startswith("[") and cleaned.endswith("]")):
        host_part = f"[{cleaned}]"
    else:
        host_part = cleaned
    if validated_port is not None:
        return f"http://{host_part}:{validated_port}"
    return f"http://{host_part}"


def _read_darwin_system_store() -> dict[str, object]:
    try:
        sc = ctypes.CDLL(_DARWIN_SC_FRAMEWORK)
        cf = ctypes.CDLL(_DARWIN_CF_FRAMEWORK)

        copy_proxies = sc.SCDynamicStoreCopyProxies
        copy_proxies.argtypes = [ctypes.c_void_p]
        copy_proxies.restype = ctypes.c_void_p

        create_data = cf.CFPropertyListCreateData
        create_data.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_long,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        create_data.restype = ctypes.c_void_p

        get_length = cf.CFDataGetLength
        get_length.argtypes = [ctypes.c_void_p]
        get_length.restype = ctypes.c_ssize_t

        get_bytes = cf.CFDataGetBytePtr
        get_bytes.argtypes = [ctypes.c_void_p]
        get_bytes.restype = ctypes.c_void_p

        release = cf.CFRelease
        release.argtypes = [ctypes.c_void_p]
        release.restype = None

        proxies_ref = copy_proxies(None)
        if not proxies_ref:
            raise ValueError(_UNREADABLE_ERROR)
        data_ref = None
        try:
            data_ref = create_data(
                None, proxies_ref, _CF_PLIST_BINARY_FORMAT, 0, None
            )
            if not data_ref:
                raise ValueError(_UNREADABLE_ERROR)
            length = int(get_length(data_ref))
            byte_ptr = get_bytes(data_ref)
            if length <= 0 or not byte_ptr:
                raise ValueError(_UNREADABLE_ERROR)
            raw = ctypes.string_at(byte_ptr, length)
        finally:
            if data_ref:
                release(data_ref)
            release(proxies_ref)
        parsed = plistlib.loads(raw)
    except ValueError:
        raise
    except (OSError, AttributeError, plistlib.InvalidFileException, TypeError):
        raise ValueError(_UNREADABLE_ERROR) from None
    if not isinstance(parsed, dict):
        raise ValueError(_UNREADABLE_ERROR)
    return parsed


def _parse_darwin_settings(settings: Mapping[str, object]) -> dict[str, str]:
    proxies: dict[str, str] = {}
    if _is_enabled(settings.get("HTTPEnable")):
        proxies["http"] = _format_darwin_proxy(
            settings.get("HTTPProxy"),
            settings.get("HTTPPort"),
            settings.get("HTTPUser"),
        )
    if _is_enabled(settings.get("HTTPSEnable")):
        proxies["https"] = _format_darwin_proxy(
            settings.get("HTTPSProxy"),
            settings.get("HTTPSPort"),
            settings.get("HTTPSUser"),
        )
    if not proxies:
        if _is_enabled(settings.get("ProxyAutoConfigEnable")) or _is_enabled(
            settings.get("ProxyAutoDiscoveryEnable")
        ):
            raise ValueError(_PAC_UNSUPPORTED_ERROR)
        if any(_is_enabled(settings.get(flag)) for flag in _DARWIN_UNSUPPORTED_FLAGS):
            raise ValueError(_UNSUPPORTED_ERROR)
        return {}
    cleaned: list[str] = []
    exceptions = settings.get("ExceptionsList")
    if exceptions is not None:
        if not isinstance(exceptions, (list, tuple)):
            raise ValueError(_UNREADABLE_ERROR)
        for item in exceptions:
            if not isinstance(item, str):
                raise ValueError(_UNREADABLE_ERROR)
            stripped = item.strip()
            if stripped:
                cleaned.append(stripped)
    if _is_enabled(settings.get("ExcludeSimpleHostnames")) and "<local>" not in cleaned:
        cleaned.append("<local>")
    if cleaned:
        proxies["no"] = ",".join(cleaned)
    return proxies


def _normalize_windows_address(address: str) -> str:
    cleaned = address.strip()
    if not cleaned or _has_control_or_space(cleaned):
        raise ValueError(_UNREADABLE_ERROR)
    if "://" in cleaned:
        return _validate_scheme_url(cleaned)
    if "@" in cleaned:
        raise ValueError(_UNSUPPORTED_ERROR)
    if cleaned.count(":") > 1 and not cleaned.startswith("["):
        cleaned = f"[{cleaned}]"
    return f"http://{cleaned}"


def _query_windows_value(winreg_mod: Any, key: Any, name: str) -> object:
    try:
        return winreg_mod.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError(_UNREADABLE_ERROR) from None


def _parse_windows_settings(
    proxy_enable: object,
    proxy_server: object,
    proxy_override: object,
    auto_config_url: object,
    auto_detect: object,
) -> dict[str, str]:
    enabled = _is_enabled(proxy_enable)
    wpad_enabled = _is_enabled(auto_detect)
    if auto_config_url is None:
        pac_enabled = False
    elif isinstance(auto_config_url, str):
        pac_enabled = bool(auto_config_url.strip())
    else:
        raise ValueError(_UNREADABLE_ERROR)

    if not enabled:
        if pac_enabled or wpad_enabled:
            raise ValueError(_PAC_UNSUPPORTED_ERROR)
        return {}

    if not isinstance(proxy_server, str) or not proxy_server.strip():
        raise ValueError(_UNREADABLE_ERROR)

    raw_server = proxy_server.strip()
    proxies: dict[str, str] = {}
    if "=" not in raw_server and ";" not in raw_server:
        url = _normalize_windows_address(raw_server)
        proxies["http"] = url
        proxies["https"] = url
    else:
        has_unsupported = False
        for segment in raw_server.split(";"):
            entry = segment.strip()
            if not entry:
                continue
            if "=" not in entry:
                raise ValueError(_UNREADABLE_ERROR)
            scheme, address = entry.split("=", 1)
            scheme = scheme.strip().lower()
            address = address.strip()
            if not scheme or not address:
                raise ValueError(_UNREADABLE_ERROR)
            if scheme in {"http", "https"}:
                proxies[scheme] = _normalize_windows_address(address)
            else:
                has_unsupported = True
        if not proxies:
            if has_unsupported:
                raise ValueError(_UNSUPPORTED_ERROR)
            raise ValueError(_UNREADABLE_ERROR)

    if proxy_override is not None:
        if not isinstance(proxy_override, str):
            raise ValueError(_UNREADABLE_ERROR)
        parts = [
            part.strip()
            for part in proxy_override.replace(";", ",").split(",")
            if part.strip()
        ]
        if parts:
            proxies["no"] = ",".join(parts)
    return proxies


def _read_windows_settings() -> dict[str, str]:
    try:
        import winreg
    except ImportError:
        raise ValueError(_UNREADABLE_ERROR) from None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WINDOWS_INTERNET_SETTINGS)
    except FileNotFoundError:
        return {}
    except OSError:
        raise ValueError(_UNREADABLE_ERROR) from None
    try:
        proxy_enable = _query_windows_value(winreg, key, "ProxyEnable")
        proxy_server = _query_windows_value(winreg, key, "ProxyServer")
        proxy_override = _query_windows_value(winreg, key, "ProxyOverride")
        auto_config_url = _query_windows_value(winreg, key, "AutoConfigURL")
        auto_detect = _query_windows_value(winreg, key, "AutoDetect")
    finally:
        key.Close()
    return _parse_windows_settings(
        proxy_enable,
        proxy_server,
        proxy_override,
        auto_config_url,
        auto_detect,
    )


def system_proxy_settings() -> dict[str, str]:
    """Return static OS proxy settings as raw ``http``/``https``/``no`` keys.

    Never inspects process proxy environment variables, never executes PAC or
    WPAD scripts, and never logs raw values. Returns an empty dict when no
    static proxy is configured; raises a fixed ``ValueError`` when static
    settings are unreadable, credential-bearing, unsupported, or PAC/WPAD-only.
    """
    if sys.platform == "darwin":
        return _parse_darwin_settings(_read_darwin_system_store())
    if sys.platform == "win32":
        return _read_windows_settings()
    return {}
