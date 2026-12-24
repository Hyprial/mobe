"""The ``config.toml`` body mobe writes and the resume model it declares.

On macOS and Windows a source file ``Config.toml`` is ``config.toml``, so the body
rules apply to the name in any case.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from .errors import CodexAgentHomeError


_CODEX_AUTH_STORE_LINE = re.compile(
    rb"(?m)^[ \t]*cli_auth_credentials_store[ \t]*=[^\r\n]*(?:\r?\n|$)"
)


def codex_projection_body_for_model_vendor(
    native_path: str, projected: bytes, model_provider: str | None
) -> bytes:
    """Return the native bytes required by one model-vendor auth policy."""

    if native_path.casefold() != "config.toml" or model_provider in {None, "openai"}:
        return projected
    try:
        parsed = tomllib.loads(projected.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise CodexAgentHomeError(
            "Codex projected config.toml is invalid and cannot select an "
            "ephemeral non-OpenAI credential store"
        ) from error
    replacement = b'cli_auth_credentials_store = "ephemeral"\n'
    if "cli_auth_credentials_store" in parsed:
        matches = tuple(_CODEX_AUTH_STORE_LINE.finditer(projected))
        if len(matches) != 1:
            raise CodexAgentHomeError(
                "Codex projected cli_auth_credentials_store cannot be reconciled"
            )
        start, end = matches[0].span()
        body = projected[:start] + replacement + projected[end:]
    else:
        body = replacement + projected
    try:
        effective = tomllib.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise CodexAgentHomeError(
            "Codex projected config.toml cannot enable ephemeral credentials"
        ) from error
    if effective.get("cli_auth_credentials_store") != "ephemeral":
        raise CodexAgentHomeError(
            "Codex projected config.toml did not enable ephemeral credentials"
        )
    return body


def _codex_config_default_model(config_path: Path) -> str | None:
    """The target config's declared default model, or None when it declares none."""

    try:
        body = Path(config_path).read_bytes()
    except OSError:
        return None
    try:
        parsed = tomllib.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    model = parsed.get("model")
    return model if isinstance(model, str) and model.strip() else None


def _codex_argument_model(args: tuple[str, ...]) -> str | None:
    """The model an explicit ``--model``/``-m`` in runtime args names, if any."""

    for index, value in enumerate(args):
        if value in {"--model", "-m"}:
            return args[index + 1] if index + 1 < len(args) else None
        if value.startswith("--model="):
            return value.split("=", 1)[1] or None
    return None


def resolve_codex_p2_resume_model(
    native_root: Path,
    *,
    explicit_model: str | None,
    model_provider: str | None,
    runtime_args: tuple[str, ...] = (),
) -> str | None:
    """Resolve the model a P2 Codex resume must send to ``thread/resume``.

    On resume Codex inherits the migrated thread's persisted model from its own
    rollout when no ``model`` is supplied, and mobe has no target-side support
    signal it can trust for it: the 2026-10-16 T3 run showed the target's own
    ``models_cache.json`` advertising a model the account then rejected on the
    first turn.  The target's ``config.toml`` default is the one target-side
    declaration that means "this machine accepts it", so it is sent explicitly;
    when it is absent the launch is refused before the app-server spawns instead
    of letting an unverified source model reach the first turn.  Non-OpenAI
    providers keep their existing provider-owned model selection.
    """

    if explicit_model is None:
        explicit_model = _codex_argument_model(runtime_args)
    if model_provider not in {None, "openai"}:
        return explicit_model
    if explicit_model is not None:
        return explicit_model
    configured = _codex_config_default_model(Path(native_root) / "config.toml")
    if configured is not None:
        return configured
    raise CodexAgentHomeError(
        "Codex P2 resume has no explicit --model and the resolved CODEX_HOME "
        "config.toml declares none: the migrated thread's persisted model would "
        "be resumed without any target-side compatibility check and may be "
        "rejected only at the first turn. Pass --model <target-supported model> "
        "or declare 'model' in the agent's codex config.toml."
    )
