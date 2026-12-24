"""daemon.catalog consumption, method filtering, routes and contract digests.

The daemon owns the runtime catalog.  This module never mutates it and never
infers an identity binding from a parameter name: only ``httpBinding`` from
the daemon response enters a route.  The packaged contract projection
(``daemon_request_declarations()``) is used for one declaration-digest
comparison, never to build routes.  A route
that is ``not-ready`` only because of the daemon's phase carries one of
``PHASE_REASONS``; the route set and both digests do not depend on the phase.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from mobe.kernel import PageAccessError, PageMethod, confirmation_fields

DECLARATION_FIELDS = (
    "name",
    "owner",
    "httpExposed",
    "httpBinding",
    "mode",
    "mutates",
    "retry",
    "confirmation",
    "audience",
    "paramsSchema",
    "resultSchema",
    "errors",
    "ipcParamValidation",
)
OPTIONAL_DECLARATION_FIELDS = ("preview", "previewOf", "timeoutSeconds")
CALL_TIMEOUT_RANGE = (1, 120)
PHASE_REASONS = frozenset({"ACCOUNT_REQUIRED", "BOOTSTRAP_ONLY"})
HTTP_CONTRACT_VERSION = 1


class CatalogProblem(Exception):
    """A daemon catalog cannot be used as the HTTP route authority."""

    def __init__(self, code: str, reason: str, message: str) -> None:
        self.code = code
        self.reason = reason
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Backend:
    kind: str
    socket: str
    version: str
    node_id: str
    owner: str | None
    epoch: str
    phase: str
    readiness: tuple[tuple[str, bool], ...] | None

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "socket": self.socket,
            "version": self.version,
            "nodeId": self.node_id,
            "owner": self.owner,
            "epoch": self.epoch,
        }


class Route(PageMethod):
    """One callable method as this HTTP entry publishes it."""

    __slots__ = ()

    @property
    def path(self) -> str:
        return f"/daemon/request/{self.name}"

    @property
    def http_binding(self) -> Mapping[str, Any]:
        return self.binding

    def public_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "state": self.state,
            "callable": self.callable,
            "reason": self.reason,
            "httpBinding": dict(self.http_binding),
            "mode": self.mode,
            "mutates": self.mutates,
            "retry": self.retry,
            "confirmation": self.confirmation,
            **confirmation_fields(
                self.confirmation, self.mutates, self.params_schema,
                self.result_schema, self.preview, self.preview_of,
            ),
            "audience": list(self.audience),
            "paramsSchema": dict(self.params_schema),
            "resultSchema": dict(self.result_schema),
            "errors": [dict(error) for error in self.errors],
            **_timeout_field(self.timeout_seconds),
        }


@dataclass(frozen=True, slots=True)
class CatalogView:
    backend: Backend
    catalog_version: str
    package_version: str
    declaration_digest: str
    http_contract_digest: str
    routes: Mapping[str, Route]
    skipped: Mapping[str, str]


def canonical_digest(document: Any) -> str:
    payload = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def declaration_document(entries: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    ordered = sorted(entries, key=lambda entry: str(entry["name"]))
    return {
        "schemaVersion": 1,
        "methods": [
            {
                **{field: entry.get(field) for field in DECLARATION_FIELDS},
                **{field: entry[field] for field in OPTIONAL_DECLARATION_FIELDS if field in entry},
            } for entry in ordered
        ],
    }


def declaration_digest(entries: Iterable[Mapping[str, Any]]) -> str:
    return canonical_digest(declaration_document(entries))


def http_contract_document(routes: Iterable[Route]) -> dict[str, Any]:
    ordered = sorted(routes, key=lambda route: route.name)
    return {
        "httpContractVersion": HTTP_CONTRACT_VERSION,
        "catalogVersion": "1",
        "methods": [
            {
                "name": route.name,
                "path": route.path,
                "httpBinding": {"identity": dict(route.http_binding["identity"])},
                "mode": route.mode,
                "mutates": route.mutates,
                "retry": route.retry,
                "confirmation": route.confirmation,
                **confirmation_fields(
                    route.confirmation, route.mutates, route.params_schema,
                    route.result_schema, route.preview, route.preview_of,
                ),
                "requiredAudience": ["local-operator"],
                "paramsSchema": dict(route.params_schema),
                "resultSchema": dict(route.result_schema),
                "errors": [dict(error) for error in route.errors],
                **_timeout_field(route.timeout_seconds),
            }
            for route in ordered
        ],
    }


def http_contract_digest(routes: Iterable[Route]) -> str:
    return canonical_digest(http_contract_document(routes))


def _require(condition: bool, reason: str, message: str) -> None:
    if not condition:
        raise CatalogProblem("CATALOG_MISMATCH", reason, message)


def ping_backend(ping: Mapping[str, Any], socket_path: str) -> Backend:
    _require(isinstance(ping, Mapping), "PING_SHAPE", "ping response is not an object")
    for field in ("version", "nodeId", "epoch", "phase"):
        _require(
            isinstance(ping.get(field), str) and bool(ping.get(field)),
            "PING_SHAPE",
            f"ping response has no {field}",
        )
    _require(
        "owner" in ping and (ping["owner"] is None if ping["phase"] == "bootstrap"
                             else isinstance(ping["owner"], str) and bool(ping["owner"])),
        "PING_SHAPE", "ping owner does not match the daemon phase",
    )
    _require(ping["phase"] in ("bootstrap", "restoring", "serving", "reconciled"), "PING_SHAPE", "unknown phase")
    epoch = ping["epoch"]
    _require(epoch.isascii() and epoch.isprintable() and "," not in epoch and epoch.strip() == epoch,
             "PING_SHAPE", "invalid backend epoch")
    readiness = ping.get("catalogReadiness")
    if readiness is not None:
        _require(isinstance(readiness, dict) and "onboarding" in readiness
                 and all(isinstance(k, str) and isinstance(v, bool) for k, v in readiness.items()),
                 "PING_SHAPE", "invalid catalog readiness")
    return Backend(
        kind="local-daemon",
        socket=socket_path,
        version=ping["version"],
        node_id=ping["nodeId"],
        owner=ping["owner"],
        epoch=epoch,
        phase=ping["phase"],
        readiness=tuple(sorted(readiness.items())) if readiness is not None else None,
    )


def _validate_entry(entry: Any) -> Mapping[str, Any]:
    _require(isinstance(entry, Mapping), "CATALOG_SHAPE", "catalog method is not an object")
    name = entry.get("name")
    _require(isinstance(name, str) and bool(name), "CATALOG_SHAPE", "catalog method has no name")
    _require(entry.get("declared") is True, "CATALOG_SHAPE", f"{name}: declared is not true")
    for field in ("httpExposed", "mutates"):
        _require(type(entry.get(field)) is bool, "CATALOG_SHAPE", f"{name}: {field} is not a bool")
    for field in ("mode", "retry", "confirmation", "state"):
        _require(isinstance(entry.get(field), str), "CATALOG_SHAPE", f"{name}: {field} is missing")
    _require(isinstance(entry.get("audience"), list), "CATALOG_SHAPE", f"{name}: audience is missing")
    _require(isinstance(entry.get("paramsSchema"), Mapping), "CATALOG_SHAPE", f"{name}: paramsSchema is missing")
    _require(isinstance(entry.get("resultSchema"), Mapping), "CATALOG_SHAPE", f"{name}: resultSchema is missing")
    _require(isinstance(entry.get("errors"), list), "CATALOG_SHAPE", f"{name}: errors is missing")
    if "timeoutSeconds" in entry:
        timeout, (low, high) = entry["timeoutSeconds"], CALL_TIMEOUT_RANGE
        _require(type(timeout) is int and low <= timeout <= high, "CATALOG_SHAPE", f"{name}: timeoutSeconds is out of range")
    return entry


def _timeout_field(timeout_seconds: int | None) -> dict[str, int]:
    return {} if timeout_seconds is None else {"timeoutSeconds": timeout_seconds}


def build_view(
    ping: Mapping[str, Any],
    catalog: Mapping[str, Any],
    *,
    socket_path: str,
    local_entries: Iterable[Mapping[str, Any]],
) -> CatalogView:
    """Validate one daemon snapshot and build the supported HTTP surface."""

    _require(isinstance(catalog, Mapping), "CATALOG_SHAPE", "catalog response is not an object")
    _require(catalog.get("schemaVersion") == 1, "CATALOG_SHAPE", "catalog schemaVersion is not 1")
    _require(catalog.get("catalogVersion") == "1", "CATALOG_SHAPE", "catalog version is not 1")
    _require(isinstance(catalog.get("epoch"), str) and bool(catalog.get("epoch")), "CATALOG_SHAPE", "catalog has no epoch")
    _require(isinstance(catalog.get("packageVersion"), str), "CATALOG_SHAPE", "catalog has no packageVersion")
    raw_methods = catalog.get("methods")
    _require(isinstance(raw_methods, list), "CATALOG_SHAPE", "catalog methods is not a list")

    entries = [_validate_entry(entry) for entry in raw_methods]
    names = [entry["name"] for entry in entries]
    _require(len(set(names)) == len(names), "CATALOG_SHAPE", "catalog has duplicate method names")

    daemon_digest = declaration_digest(entries)
    local_digest = declaration_digest(local_entries)
    _require(
        daemon_digest == local_digest,
        "DECLARATION_MISMATCH",
        "daemon declarations differ from this package's declaration projection",
    )

    backend = ping_backend(ping, socket_path)
    if backend.readiness is not None:
        spec = next((entry for entry in entries if entry["name"] == "ping"), None)
        properties = spec["resultSchema"].get("properties", {}) if spec else {}
        required = properties.get("catalogReadiness", {}).get("required", ())
        _require(dict(backend.readiness).keys() == set(required), "PING_SHAPE", "incomplete catalog readiness")

    try:
        routes, skipped = Route.from_catalog(entries)
    except PageAccessError as error:
        raise CatalogProblem("CATALOG_SHAPE", f"HTTP_{error.kind.upper()}_INVALID", str(error)) from error

    return CatalogView(
        backend=backend,
        catalog_version="1",
        package_version=catalog["packageVersion"],
        declaration_digest=daemon_digest,
        http_contract_digest=http_contract_digest(routes.values()),
        routes=routes,
        skipped=skipped,
    )


__all__ = [
    "Backend",
    "CatalogProblem",
    "CatalogView",
    "HTTP_CONTRACT_VERSION",
    "PHASE_REASONS",
    "Route",
    "build_view",
    "canonical_digest",
    "declaration_digest",
    "declaration_document",
    "http_contract_digest",
    "http_contract_document",
]
