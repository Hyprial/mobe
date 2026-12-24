"""One method the local user may call: what it takes, who it acts as, what it returns.

An identity binding is read only from the declaration, never inferred from a parameter
name.  The caller never names the user: a selector field is filled in here from the user
the entry verified, and a caller that sends one is refused, even with the right value.
Without a verified user only a stream without parameters may be opened; the rule is here,
so an entry cannot forget it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Self

from jsonschema import FormatChecker

from mobe.kernel.impl.contracts.json_schema import SchemaValidator
from mobe.kernel.impl.primitives.uri import canonical_user_uri, parse_user_uri

from ..http_params import CALL_TIMEOUT_RANGE, _plain, project_http_params_schema
from ..http_params.results import project_http_result
from .confirmation import confirmation_fields, missing_preview_pairs
from .phase import bootstrap_state, serving_state, with_state

OWNER_SELECTORS = frozenset({"local-owner-selector", "local-owner-user-selector"})
_IDENTITY_MODES = OWNER_SELECTORS | {"none"}
_UNSUPPORTED = "HTTP_CALL_PROFILE_UNSUPPORTED"


class PageAccessError(ValueError):
    """A declaration that cannot be served, or a call that must not go on.

    ``kind`` says which rule refused it.  ``params`` and ``result`` name the part of a
    declaration that cannot be projected.  ``host-only``, ``identity``, ``schema`` and
    ``selector`` refuse a call before the daemon sees it.  ``identity`` means that the call
    needs a verified user or acting agent and the entry has none.  ``fields`` names the
    parameters or the path of the first one that breaks the schema.  ``reply`` is a daemon result outside
    its declared schema.
    """

    def __init__(
        self,
        kind: Literal["params", "result", "host-only", "identity", "schema", "selector", "reply"],
        fields: tuple[str, ...] = (),
        message: str = "",
    ) -> None:
        self.kind = kind
        self.fields = fields
        super().__init__(message or f"{kind}: {', '.join(fields)}")


def first_schema_error(schema: Any, value: Any) -> Any | None:
    validator = SchemaValidator(_plain(schema), format_checker=FormatChecker())
    return next(
        iter(sorted(validator.iter_errors(value), key=lambda item: tuple(str(part) for part in item.absolute_path))),
        None,
    )


@dataclass(frozen=True, slots=True)
class PageMethod:
    """One method the local user may call.

    ``host_only`` names the fields only the entry itself may supply: a caller must not
    send them and ``params_schema`` omits them.
    """

    name: str
    state: str
    callable: bool
    reason: str | None
    binding: Mapping[str, Any]
    mode: str
    mutates: bool
    retry: str
    confirmation: str
    audience: tuple[str, ...]
    params_schema: Mapping[str, Any]
    result_schema: Mapping[str, Any]
    errors: tuple[Mapping[str, Any], ...]
    host_only: frozenset[str] = frozenset()
    preview: Mapping[str, Any] | None = None
    preview_of: str | None = None
    timeout_seconds: int | None = None
    ipc_result_schema: Mapping[str, Any] | None = None
    result_filter: Callable[[Any], Any] | None = None

    @property
    def ready(self) -> bool:
        return self.state == "available" and self.callable

    def deadline(self, default: float) -> float:
        """Seconds one call may take: the declared limit, or the entry's own default."""

        return default if self.timeout_seconds is None else min(self.timeout_seconds, CALL_TIMEOUT_RANGE[1])

    @staticmethod
    def in_phase(entries: Iterable[Mapping[str, Any]], *, serving: bool, has_owner: bool = False) -> list[dict[str, Any]]:
        """The entries with the state the account allows, for ``from_catalog``."""

        return [
            with_state(entry, serving_state(entry, has_owner=has_owner) if serving else bootstrap_state(entry))
            for entry in entries
        ]

    @classmethod
    def from_catalog(cls, entries: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Self], dict[str, str]]:
        """Project the exposed entries; return the methods and the reason for each one left out."""

        methods: dict[str, Self] = {}
        skipped: dict[str, str] = {}
        for entry in entries:
            if not entry["httpExposed"]:
                continue
            reason = unsupported_reason(entry)
            if reason is not None:
                skipped[entry["name"]] = reason
                continue
            methods[entry["name"]] = cls._project(entry)
        for name in missing_preview_pairs(methods):
            methods.pop(name)
            skipped[name] = _UNSUPPORTED
        return methods, skipped

    @classmethod
    def _project(cls, entry: Mapping[str, Any]) -> Self:
        binding = entry["httpBinding"]
        try:
            params_schema = project_http_params_schema(entry["paramsSchema"], binding.get("paramsConstraints"))
        except ValueError as error:
            raise PageAccessError("params", message=str(error)) from error
        try:
            projection = project_http_result(entry["resultSchema"])
        except ValueError as error:
            raise PageAccessError("result", message=str(error)) from error
        return cls(
            name=entry["name"],
            state=entry["state"],
            callable=entry["state"] == "available" and entry.get("callable") is True,
            reason=entry.get("reason"),
            binding=binding,
            mode=entry["mode"],
            mutates=entry["mutates"],
            retry=entry["retry"],
            confirmation=entry["confirmation"],
            audience=tuple(entry["audience"]),
            params_schema=params_schema,
            result_schema=projection.schema if projection else entry["resultSchema"],
            errors=tuple(entry["errors"]),
            host_only=_host_only_fields(entry["paramsSchema"]),
            preview=entry.get("preview"),
            preview_of=entry.get("previewOf"),
            timeout_seconds=entry.get("timeoutSeconds"),
            ipc_result_schema=entry["resultSchema"] if projection else None,
            result_filter=projection.filter if projection else None,
        )

    def bind_params(self, params: Mapping[str, Any], *, owner: str | None, actor: str | None) -> dict[str, Any]:
        """Check what the caller sent and add what only the entry knows.

        ``owner`` is the verified user.  A stream may be opened before an account exists;
        it then takes no parameter and is bound to nobody.  A host-only selector is added after the schema check,
        because the published schema omits it.
        """

        sent = dict(params)
        host_only = tuple(sorted(field for field in self.host_only if field in sent))
        if host_only:
            raise PageAccessError("host-only", host_only)
        identity = self.binding["identity"]
        on_behalf_of = self.binding.get("onBehalfOf")
        selector: str | None = None
        user: str | None = None
        if self.mode == "server-stream" and owner is None:
            if sent:
                raise PageAccessError("identity", tuple(sorted(sent)))
        elif identity["mode"] in OWNER_SELECTORS:
            selector = str(identity["param"])
            if not owner:
                raise PageAccessError("identity", (selector,))
            user = canonical_user_uri(owner)
        if on_behalf_of and not actor:
            raise PageAccessError("identity", (str(on_behalf_of),))
        named_by_caller = selector is not None and selector in sent
        if selector is not None and not named_by_caller and selector not in self.host_only:
            sent[selector] = user
        error = first_schema_error(self.params_schema, sent)
        if error is not None:
            raise PageAccessError("schema", tuple(str(part) for part in error.absolute_path))
        if selector is not None and selector in self.host_only:
            sent[selector] = user
        if isinstance(on_behalf_of, str) and on_behalf_of:
            sent[on_behalf_of] = actor
        if selector is not None and (named_by_caller or sent.get(selector) != user):
            raise PageAccessError("selector", (selector,))
        return sent

    def user_target(self, params: Mapping[str, Any]) -> str | None:
        """The person a message is addressed to; the entry must look them up before sending."""

        if self.name != "message.send":
            return None
        target = params["to"][0]
        return target if parse_user_uri(target) is not None else None

    def names_remote_user(self, result: Any, target: str) -> bool:
        """Whether a fresh answer of ``targets`` names exactly this deliverable remote user."""

        if first_schema_error(self.result_schema, result) is not None:
            return False
        matches = [row for row in result["targets"] if target in (row["targetUri"], row["actor"])]
        if len(matches) != 1:
            return False
        row = matches[0]
        orgs = row.get("orgs")
        return (
            row["targetKind"] == "user" and row["targetUri"] == row["actor"] == target
            and row["status"] == "unknown" and row["deliverable"] is True
            and bool(orgs) and all(org.strip() for org in orgs)
        )

    def publish(self, result: Any) -> Any:
        """The part of a daemon result this method publishes."""

        if self.result_filter is not None:
            if first_schema_error(self.ipc_result_schema, result) is not None:
                raise PageAccessError("reply")
            result = self.result_filter(result)
        if first_schema_error(self.result_schema, result) is not None:
            raise PageAccessError("reply")
        return result

    def error_data(self, code: str, data: Any) -> Any | None:
        """Error details only when the method declares their shape and they match it."""

        declared = next((item for item in self.errors if item.get("code") == code), None)
        if declared is None or not isinstance(data, dict):
            return None
        schema = declared.get("dataSchema")
        if not isinstance(schema, dict):
            return None
        return data if first_schema_error(schema, data) is None else None


def _host_only_fields(schema: Mapping[str, Any]) -> frozenset[str]:
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return frozenset()
    return frozenset(
        str(name)
        for name, declaration in properties.items()
        if isinstance(declaration, Mapping)
        and declaration.get("x-mobe-http-forbidden") is True
    )


def unsupported_reason(entry: Mapping[str, Any]) -> str | None:
    """Why this profile cannot serve one catalog entry, or None when it can.

    A write is served only when it declares that nobody retries it, a read only when it
    declares that a retry is safe.
    """

    binding = entry.get("httpBinding")
    if not isinstance(binding, Mapping):
        return "HTTP_BINDING_MISSING"
    identity = binding.get("identity")
    if not isinstance(identity, Mapping):
        return "HTTP_BINDING_MISSING"
    mode = identity.get("mode")
    if mode not in _IDENTITY_MODES:
        return _UNSUPPORTED
    if mode in OWNER_SELECTORS and not (
        isinstance(identity.get("param"), str) and identity.get("param")
    ):
        return "HTTP_BINDING_MISSING"
    if "local-operator" not in entry["audience"]:
        return _UNSUPPORTED
    try:
        confirmation_fields(
            entry["confirmation"], entry["mutates"], entry["paramsSchema"],
            entry["resultSchema"], entry.get("preview"), entry.get("previewOf"),
        )
    except ValueError:
        return _UNSUPPORTED
    if entry["confirmation"] == "execute" and (
        mode != "none" or binding.get("onBehalfOf") is not None
        or binding.get("paramsConstraints") is not None
    ):
        return _UNSUPPORTED
    if entry["mode"] == "server-stream":
        if entry["mutates"] is not False or entry["confirmation"] != "none":
            return _UNSUPPORTED
    elif entry["mode"] != "unary":
        return _UNSUPPORTED
    if type(entry["mutates"]) is not bool or entry["retry"] != ("never" if entry["mutates"] else "safe"):
        return _UNSUPPORTED
    if entry["state"] not in {"available", "not-ready"}:
        return str(entry.get("reason") or _UNSUPPORTED)
    return None


__all__ = ["OWNER_SELECTORS", "PageAccessError", "PageMethod", "first_schema_error", "unsupported_reason"]
