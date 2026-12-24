"""launchd/systemd unit rendering from the packaged templates.

Z-8b decisions (owner-confirmed OD-Z7 option a, 2026-11-15, PR #2830):
- Label/unit names and the MOBE_SERVICE_UNIT value follow the per-home
  identity (identity.py); the default home renders byte-identically to the
  pre-Z-8b templates.
- HTTP_PROXY/HTTPS_PROXY/NO_PROXY render at install time (PROXY_KEYS order):
  absent keys render nothing, a present-but-empty value renders as an empty
  value, and values render unfiltered (userinfo exposure in a local proxy URL
  is the owner-accepted known issue KP-081, registered by integration). The
  unit file stays 0644; no credential filtering and no 0600.
- Replacement values are pre-escaped here and ``_replace`` inserts them
  verbatim: launchd scalars via XML escaping, systemd scalars via
  ``_quote_systemd``. The EXECUTABLE_ARGS and PROXY_ENV fragments are
  pre-rendered (scalars inside them already escaped) and bypass the
  per-value escaper.

Z-8 launchd acceptance fix D1 (2026-11-16): the program renders through
``identity.program_path`` (abspath, symlinks kept), so a venv unit runs the
venv's own ``bin/python`` and sees its site-packages.

systemd log path fix (0.5.5.7 blocker, 2026-12-10): ``StandardOutput=`` and
``StandardError=`` rendered ``append:"<path>"``. systemd has no value
quoting for this setting: the quotes became part of the path, every load
logged ``StandardOutput= path is not absolute`` and dropped both settings,
and the daemon's stdout/stderr files were never written. Measured on a real
systemd --user 255 (isolated container), with the parser sources
(``config_parse_exec_output``, ``specifier_printf``, ``config_parse``):
- The text after ``append:`` is the path itself. Quotes, backslashes,
  inner spaces, tabs and UTF-8 are literal and round-trip unescaped.
- ``%`` starts a specifier. A known one expands to a different path
  (``n%ncg.log`` became ``nprobe-pct-n.servicecg.log``) and an unknown one
  makes systemd drop the whole setting; ``%%`` is the literal percent.
- A newline splits the directive (measured on 255 for ``\n``: ``Missing '=',
  ignoring line``; ``\r`` is the other terminator in systemd's ``read_line``,
  read from source) and a non-UTF-8 string drops the assignment (measured:
  ``String is not UTF-8 clean``). systemd trims whitespace at both ends of
  the value, and a leading space leaves the path not absolute and the
  setting dropped (measured).
Decision: ``_systemd_append_path`` renders the path bare, doubles ``%``, and
raises ``ServiceUnitPathError`` for a line break, non-UTF-8 text, or
whitespace at either end of the whole path, so no broken unit is ever
written. Only the line break is reachable today: the path is absolute and
ends in the fixed ``daemon-service.<stream>.log`` name, so end whitespace
cannot occur; that check guards the renderer if the name ever becomes data.
Whitespace inside a component is kept verbatim, where systemd wrote exactly
the named file. ``Environment=`` is unchanged: that setting does read quoted
words (``EXTRACT_UNQUOTE``) and all its values were measured to round-trip
exactly, so the shared ``_quote_systemd`` stays the renderer for environment
lines and ``ExecStart`` only.

Running unit kept by init (#2283, t1rd ruling, 2026-12-23):
``same_daemon_target`` says whether two unit texts start the same program for
the same home. The rendered text also carries the caller's proxy variables, so
a terminal and an app opened from Finder render different texts for one
healthy service; that difference alone is no reason to restart it.

Templates stay readable by older code (#2537, 2026-12-24): an updater up to
0.5.6.2 replaces the installation in place and then renders these files with the
code it still has in memory. A new placeholder makes it fail before the daemon
restarts. The templates therefore use only the placeholders of 0.5.6.2, and new
environment lines join the PROXY_ENV fragment, such as MOBE_SERVICE_UV_PATH.
"""

from __future__ import annotations

import os
import plistlib
import re
from importlib.resources import files
from pathlib import Path
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape as xml_escape

from mobe.core.app.updates import SERVICE_UV_PATH_ENV

from . import identity
from .types import PROXY_KEYS, ServiceConfig, ServicePlatform, ServiceUnitPathError

_TARGET_ENVIRONMENT = ("HOME", "MOBE_HOME", "HARNESS_STATE_DIR", "MOBE_SERVICE_UNIT")


def _launchd_target(text: str) -> tuple[object, ...] | None:
    try:
        plist = plistlib.loads(text.encode("utf-8"))
    except (plistlib.InvalidFileException, ExpatError, TypeError, ValueError):
        return None
    environment = plist.get("EnvironmentVariables") if isinstance(plist, dict) else None
    if not isinstance(environment, dict):
        return None
    return (
        plist.get("Label"),
        plist.get("Program"),
        plist.get("ProgramArguments"),
        *(environment.get(name) for name in _TARGET_ENVIRONMENT),
    )


def _systemd_target(text: str) -> tuple[object, ...]:
    prefixes = (
        "ExecStart=",
        *(f'Environment="{name}=' for name in _TARGET_ENVIRONMENT),
    )
    return tuple(sorted(line for line in text.splitlines() if line.startswith(prefixes)))


def same_daemon_target(platform: ServicePlatform, existing: str, rendered: str) -> bool:
    """Whether both unit texts run the same program for the same home."""

    read = _launchd_target if platform == "launchd" else _systemd_target
    target = read(existing)
    return target is not None and target == read(rendered)


def representable_uv_path(value: str | None) -> str | None:
    """Return ``value`` if a service unit can carry it verbatim, else None."""

    if not value or "\n" in value or "\r" in value or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def strip_service_uv_path(platform: ServicePlatform, text: str) -> str:
    """Remove the optional ``MOBE_SERVICE_UV_PATH`` entry for template comparison."""

    if platform == "systemd":
        prefix = f'Environment="{SERVICE_UV_PATH_ENV}='
        return "".join(
            line for line in text.splitlines(keepends=True) if not line.startswith(prefix)
        )
    return re.sub(
        rf"^[ \t]*<key>{re.escape(SERVICE_UV_PATH_ENV)}</key>\r?\n[ \t]*<string>[^<]*</string>\r?\n",
        "",
        text,
        flags=re.MULTILINE,
    )


def templates_match_ignoring_uv(
    platform: ServicePlatform, existing: str, expected: str
) -> bool:
    """Whether two units match aside from the optional recorded ``uv`` path."""

    return strip_service_uv_path(platform, existing) == strip_service_uv_path(
        platform, expected
    )


def _unescape_systemd_quoted(quoted: str) -> str | None:
    if len(quoted) < 2 or not quoted.startswith('"') or not quoted.endswith('"'):
        return None
    inner = quoted[1:-1]
    chars: list[str] = []
    index = 0
    while index < len(inner):
        ch = inner[index]
        if ch == "\\" and index + 1 < len(inner):
            chars.append(inner[index + 1])
            index += 2
            continue
        chars.append(ch)
        index += 1
    return "".join(chars).replace("%%", "%")


def extract_service_uv_path(platform: ServicePlatform, text: str) -> str | None:
    """Read the recorded ``MOBE_SERVICE_UV_PATH`` from an existing unit, or None."""

    if platform == "launchd":
        try:
            plist = plistlib.loads(text.encode("utf-8"))
        except (plistlib.InvalidFileException, ExpatError, TypeError, ValueError):
            return None
        environment = plist.get("EnvironmentVariables") if isinstance(plist, dict) else None
        if not isinstance(environment, dict):
            return None
        value = environment.get(SERVICE_UV_PATH_ENV)
        return value if isinstance(value, str) and value else None
    prefix = f'Environment="{SERVICE_UV_PATH_ENV}='
    key_prefix = f"{SERVICE_UV_PATH_ENV}="
    for line in text.splitlines():
        if not line.startswith(prefix):
            continue
        decoded = _unescape_systemd_quoted(line[len("Environment=") :])
        if decoded is not None and decoded.startswith(key_prefix):
            value = decoded[len(key_prefix) :]
            return value if value else None
    return None


def resolve_install_uv_path(
    platform: ServicePlatform, configured: str | None, existing: str | None
) -> str | None:
    """Pick the ``uv`` path to write on install, keeping a valid prior record when none is found."""

    usable = representable_uv_path(configured)
    if usable is not None:
        return usable
    if existing is None:
        return None
    previous = representable_uv_path(extract_service_uv_path(platform, existing))
    if previous is None:
        return None
    try:
        candidate = Path(previous)
        if candidate.is_absolute() and candidate.is_file() and os.access(candidate, os.X_OK):
            return previous
    except OSError:
        return None
    return None


class ServiceTemplates:
    def render_launchd(self, config: ServiceConfig) -> str:
        template = (
            files("mobe")
            .joinpath("core/edge/services/services/launchd.plist.template")
            .read_text(encoding="utf-8")
        )
        replacements = {
            "LABEL": self._escape_xml(identity.launchd_label(config)),
            "EXECUTABLE_ARGS": self._launchd_arguments(config),
            "HOME": self._escape_xml(str(config.home.resolve())),
            "PATH": self._escape_xml(config.path_env),
            "MOBE_HOME": self._escape_xml(str(config.mobe_home.resolve())),
            "STATE_DIR": self._escape_xml(str(config.state_dir.resolve())),
            "STDOUT_LOG": self._escape_xml(
                str((config.state_dir / "daemon-service.stdout.log").resolve())
            ),
            "STDERR_LOG": self._escape_xml(
                str((config.state_dir / "daemon-service.stderr.log").resolve())
            ),
            "PROXY_ENV": self._launchd_uv_line(config) + self._launchd_proxy_lines(config),
        }
        return self._replace(template, replacements)

    def render_systemd(self, config: ServiceConfig) -> str:
        template = (
            files("mobe")
            .joinpath("core/edge/services/services/systemd.service.template")
            .read_text(encoding="utf-8")
        )
        replacements = {
            "EXECUTABLE_ARGS": self._systemd_command_line(config),
            "HOME_ENV": self._quote_systemd(f"HOME={config.home.resolve()}"),
            "PATH_ENV": self._quote_systemd(f"PATH={config.path_env}"),
            "MOBE_HOME_ENV": self._quote_systemd(
                f"MOBE_HOME={config.mobe_home.resolve()}"
            ),
            "STATE_DIR_ENV": self._quote_systemd(
                f"HARNESS_STATE_DIR={config.state_dir.resolve()}"
            ),
            "SERVICE_UNIT": identity.systemd_unit(config),
            "STDOUT_ARG": self._systemd_append_path(
                "StandardOutput", config.state_dir / "daemon-service.stdout.log"
            ),
            "STDERR_ARG": self._systemd_append_path(
                "StandardError", config.state_dir / "daemon-service.stderr.log"
            ),
            "PROXY_ENV": self._systemd_uv_line(config) + self._systemd_proxy_lines(config),
        }
        return self._replace(template, replacements)

    @staticmethod
    def _launchd_arguments(config: ServiceConfig) -> str:
        values = [str(identity.program_path(config)), *config.daemon_args]
        return "\n".join(
            f"    <string>{ServiceTemplates._escape_xml(value)}</string>"
            for value in values
        )

    @staticmethod
    def _launchd_uv_line(config: ServiceConfig) -> str:
        value = representable_uv_path(config.uv_path)
        if value is None:
            return ""
        return (
            f"    <key>{SERVICE_UV_PATH_ENV}</key>\n"
            f"    <string>{ServiceTemplates._escape_xml(value)}</string>\n"
        )

    @staticmethod
    def _launchd_proxy_lines(config: ServiceConfig) -> str:
        return "".join(
            f"    <key>{key}</key>\n"
            f"    <string>{ServiceTemplates._escape_xml(config.proxy_env[key])}</string>\n"
            for key in PROXY_KEYS
            if key in config.proxy_env
        )

    @staticmethod
    def _systemd_command_line(config: ServiceConfig) -> str:
        quoted = ServiceTemplates._quote_systemd(str(identity.program_path(config)))
        return " ".join([quoted, *config.daemon_args])

    @staticmethod
    def _systemd_uv_line(config: ServiceConfig) -> str:
        value = representable_uv_path(config.uv_path)
        if value is None:
            return ""
        return (
            "Environment="
            + ServiceTemplates._quote_systemd(f"{SERVICE_UV_PATH_ENV}={value}")
            + "\n"
        )

    @staticmethod
    def _systemd_proxy_lines(config: ServiceConfig) -> str:
        return "".join(
            "Environment="
            + ServiceTemplates._quote_systemd(f"{key}={config.proxy_env[key]}")
            + "\n"
            for key in PROXY_KEYS
            if key in config.proxy_env
        )

    @staticmethod
    def _replace(template: str, replacements: dict[str, str]) -> str:
        def substitute(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in replacements:
                raise ValueError(f"unknown service template token {key}")
            return replacements[key]

        rendered = re.sub(r"\{\{([A-Z0-9_]+)\}\}", substitute, template)
        remaining = re.findall(r"\{\{[^}]+\}\}", rendered)
        if remaining:
            raise ValueError(f"unresolved service template tokens: {remaining}")
        return rendered

    @staticmethod
    def _escape_xml(value: str) -> str:
        return xml_escape(value, {'"': "&quot;", "'": "&apos;"})

    @staticmethod
    def _systemd_append_path(setting: str, path: Path) -> str:
        """The bare path for ``<setting>=append:``, or a refusal systemd would break."""

        rendered = str(path.resolve())
        unrepresentable = "\n" in rendered or "\r" in rendered
        try:
            rendered.encode("utf-8")
        except UnicodeEncodeError:
            unrepresentable = True
        if unrepresentable or rendered != rendered.strip(" \t"):
            raise ServiceUnitPathError(
                f"{setting}= cannot take this log path: systemd would not "
                f"write the file it names: {rendered!r}",
                reason="service-log-path-unrepresentable",
            )
        return rendered.replace("%", "%%")

    @staticmethod
    def _quote_systemd(value: str) -> str:
        return (
            '"'
            + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
            + '"'
        )
