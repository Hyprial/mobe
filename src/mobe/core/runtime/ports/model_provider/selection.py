# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - Pure harness-local model-provider selection helpers moved whole from
#   core/runtime/harness/model_provider into core/runtime/ports/model_provider
#   so harness adapters consume them via the runtime.ports public face without
#   importing runtime.harness.impl.
# - Preserves all retired model refusals, DeepSeek context window defaults
#   (1,048,576 / 200,000), endpoint env overrides, and Codex/Claude/Pi/Agy
#   provider translations byte-for-byte.
# - DeepSeek without a key (2026-12-24): the refusals no longer ask for a key,
#   because a terminal start with a key is refused too.  They name a Magpie model
#   and say to drop --provider and --model, since a start with a Magpie model
#   refuses those.  Codex and Claude have no DeepSeek sign-in of their own; Pi
#   has one, so only its text names it.  "API key" stays in the text: the
#   end-to-end runners read it as a missing prerequisite, not as a failure.
# - Claude in a terminal (2026-12-24): mobe starts it with its own sign-in or a
#   Magpie model.  Any other provider was dropped without a word, and the start
#   used the user's own Claude quota.  ``require_usable_model_choice`` refuses it.
#   No provider, ``anthropic`` and ``claude`` mean Claude itself.  A model is
#   refused only when it is a DeepSeek one.  A launch with a Magpie model is
#   judged by its admission, so its model name says nothing here.  The error code
#   is named only in ``TerminalProviderUnsupported``.
# - These errors are ``DaemonRequestError`` themselves (2026-12-24).  A start
#   by a restore or a cell reaches the adapter without passing a request
#   handler, and only a ``DaemonRequestError`` keeps its text on every such
#   path.  They stay ``ValueError`` for the callers that catch that.
"""Harness-local model-provider selection without persisting credentials."""

from __future__ import annotations

import json
import shlex
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors, merge_harness_launch_args

__all__ = [
    "AGY_EFFORTS",
    "ANTHROPIC_BASE_URL_ENV",
    "CLAUDE_AUTO_COMPACT_WINDOW_ENV",
    "CLAUDE_CONTEXT_WINDOWS",
    "CLAUDE_CONTEXT_WINDOW_ENV",
    "CLAUDE_EFFORTS",
    "CODEX_EFFORTS",
    "DEEPSEEK_ANTHROPIC_BASE_URL",
    "DEEPSEEK_API_KEY_ENV",
    "DEEPSEEK_MODEL",
    "DEEPSEEK_OPENAI_BASE_URL",
    "DEEPSEEK_PROVIDER",
    "GEMINI_API_KEY_ENV",
    "GOOGLE_PROVIDER",
    "OPENAI_BASE_URL_ENV",
    "PI_PROJECT_SETTINGS_DIR",
    "PI_SETTINGS_NAME",
    "RETIRED_MODEL_NAMES",
    "AgentProviderCredentialMissing",
    "ModelProviderError",
    "TerminalProviderUnsupported",
    "agy_provider_environment",
    "anthropic_base_url",
    "claude_context_defaults",
    "claude_provider_environment",
    "codex_provider_configuration",
    "openai_base_url",
    "pi_effective_model_selection",
    "pi_model_args",
    "pi_model_definitions",
    "pi_provider_environment",
    "require_deepseek_key",
    "named_member_step",
    "own_sign_in_command",
    "require_usable_model_choice",
    "split_effort_args",
    "validate_model_selection",
    "same_model_choice",
    "with_saved_choice",
    "with_reasoning_effort",
]

DEEPSEEK_PROVIDER = "deepseek"
DEEPSEEK_MODEL = "deepseek-flash"

RETIRED_MODEL_NAMES: Mapping[str, str] = {
    "deepseek-v4-flash": DEEPSEEK_MODEL,
    "deepseek-v4-pro": DEEPSEEK_MODEL,
}
DEEPSEEK_API_KEY_ENV = "DEEPSEEK_API_KEY"
DEEPSEEK_OPENAI_BASE_URL = "https://api.deepseek.com/"
DEEPSEEK_ANTHROPIC_BASE_URL = "https://api.deepseek.com/anthropic"

OPENAI_BASE_URL_ENV = "MOBE_OPENAI_BASE_URL"
ANTHROPIC_BASE_URL_ENV = "MOBE_ANTHROPIC_BASE_URL"

GOOGLE_PROVIDER = "google"
GEMINI_API_KEY_ENV = "GEMINI_API_KEY"

CODEX_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
AGY_EFFORTS = ("low", "medium", "high")

PI_SETTINGS_NAME = "settings.json"
PI_PROJECT_SETTINGS_DIR = ".pi"

CLAUDE_CONTEXT_WINDOW_ENV = "CLAUDE_CODE_MAX_CONTEXT_TOKENS"
CLAUDE_AUTO_COMPACT_WINDOW_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
CLAUDE_CONTEXT_WINDOWS: Mapping[str, tuple[int, int]] = {
    DEEPSEEK_MODEL: (1_048_576, 200_000),
}


def openai_base_url(environment: Mapping[str, str]) -> str:
    return environment.get(OPENAI_BASE_URL_ENV, "").strip() or DEEPSEEK_OPENAI_BASE_URL


def anthropic_base_url(environment: Mapping[str, str]) -> str:
    return environment.get(ANTHROPIC_BASE_URL_ENV, "").strip() or DEEPSEEK_ANTHROPIC_BASE_URL


class ModelProviderError(ValueError, DaemonRequestError):
    """A harness/provider/model combination cannot be launched safely."""

    code = ipc_errors.INVALID_ARGUMENT

    def __init__(self, message: str) -> None:
        DaemonRequestError.__init__(self, type(self).code, message)


def _validate_effort(harness: str, effort: object) -> str:
    if harness == "codex":
        levels: tuple[str, ...] = CODEX_EFFORTS
    elif harness == "claude":
        levels = CLAUDE_EFFORTS
    elif harness == "agy":
        levels = AGY_EFFORTS
    else:
        raise ModelProviderError("--effort is supported only for codex, claude, and agy")
    if not isinstance(effort, str) or effort not in levels:
        raise ModelProviderError(f"{harness} effort must be one of: {', '.join(levels)}")
    return effort


def _extract_option_value(args: tuple[str, ...], option_name: str) -> str | None:
    index = 0
    found: str | None = None
    while index < len(args):
        token = args[index]
        if token == option_name and index + 1 < len(args):
            found = args[index + 1]
            index += 2
            continue
        if token.startswith(f"{option_name}="):
            found = token[len(option_name) + 1 :]
        index += 1
    return found


def split_effort_args(harness: str, args: tuple[str, ...]) -> tuple[tuple[str, ...], str | None]:
    """Extract only native effort options; leave other config overrides alone."""

    remaining: list[str] = []
    effort = None
    index = 0
    options = ("-c", "--config") if harness == "codex" else ("--effort",)
    while index < len(args):
        argument = args[index]
        width = 1
        value = None
        if argument in options and index + 1 < len(args):
            value = args[index + 1]
            width = 2
        else:
            for option in options:
                if argument.startswith(option + "="):
                    value = argument[len(option) + 1 :]
                    break
            if harness == "codex" and value is None and argument.startswith("-c") and not argument.startswith("--"):
                value = argument[2:]
        if value is not None and harness == "codex":
            key, separator, raw = value.partition("=")
            if separator and key.strip() == "model_reasoning_effort":
                try:
                    value = tomllib.loads("effort=" + raw)["effort"]
                except tomllib.TOMLDecodeError:
                    value = raw.strip()
            else:
                value = None
        if value is not None:
            effort = _validate_effort(harness, value)
        else:
            remaining.extend(args[index : index + width])
        index += width
    return tuple(remaining), effort


def with_reasoning_effort(harness: str, args: tuple[str, ...], effort: str | None) -> tuple[str, ...]:
    """Encode the official --effort flag in the existing durable native args."""

    if effort is None:
        return args
    _validate_effort(harness, effort)
    _, existing = split_effort_args(harness, args)
    if existing is not None:
        raise ModelProviderError("--effort was supplied both as a mobe option and after '--'")
    native = ("-c", f'model_reasoning_effort="{effort}"') if harness == "codex" else ("--effort", effort)
    return (*args, *native)


class AgentProviderCredentialMissing(ModelProviderError):
    """The resolved P2 launch has no required key; retry cannot change its grants."""

    code = ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    permanent_start_failure = True


def validate_model_selection(
    harness: str,
    provider: str | None,
    model: str | None,
    *,
    context: str | None = None,
    effort: str | None = None,
    args: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Validate the public provider/model vocabulary for one harness."""

    if provider is not None and not provider.strip():
        raise ModelProviderError("--provider must not be empty")
    if model is not None and not model.strip():
        raise ModelProviderError("--model must not be empty")
    replacement = RETIRED_MODEL_NAMES.get(model or "")
    if replacement is not None:
        raise ModelProviderError(
            f"model {model!r} is retired; use {replacement!r}. "
            "This is a deliberate refusal, not a transient failure: the old "
            "name is not aliased, so whatever still sends it has to be found "
            "and changed. "
            f"Asked by: {context or 'caller did not identify itself'}. "
            "Look for the old name in the launch command (after '--'), in "
            "the agent's stored harnessArgs, or in a saved script or recipe."
        )
    encoded_args = (
        with_reasoning_effort(harness, tuple(args), effort)
        if effort is not None
        else tuple(args)
    )
    try:
        encoded_args = merge_harness_launch_args((), encoded_args, harness=harness)
    except ValueError as error:
        raise ModelProviderError(str(error)) from error
    if harness == "agy":
        effective_model = (
            model
            if model is not None
            else _extract_option_value(encoded_args, "--model")
        )
        _, effective_effort = split_effort_args("agy", encoded_args)
        if (
            effective_model is not None
            and effective_model.startswith("gemini-pro-orchestrator")
            and effective_effort is not None
        ):
            raise ModelProviderError(
                f"agy model {effective_model!r} does not support --effort"
            )
    if provider is None:
        return encoded_args
    if harness == "agy" and provider != GOOGLE_PROVIDER:
        raise ModelProviderError(
            "agy supports model provider 'google' or native OAuth"
        )
    if harness == "claude" and provider not in {
        "anthropic",
        DEEPSEEK_PROVIDER,
    }:
        raise ModelProviderError(
            "claude supports model providers 'anthropic' and 'deepseek'"
        )
    if harness == "codex" and provider not in {
        "openai",
        DEEPSEEK_PROVIDER,
    }:
        raise ModelProviderError(
            "codex supports model providers 'openai' and 'deepseek'"
        )
    if (
        harness == "codex"
        and provider == DEEPSEEK_PROVIDER
        and model not in {None, DEEPSEEK_MODEL}
    ):
        raise ModelProviderError(
            "DeepSeek's Codex Responses endpoint currently supports only "
            f"{DEEPSEEK_MODEL!r}"
        )
    return encoded_args


_DEEPSEEK_WITHOUT_KEY = (
    "provider 'deepseek' needs an API key, and mobe does not pass keys to an "
    "Agent in a terminal. Choose a Magpie model for this Agent, then start it "
    "again without --provider and --model."
)


class TerminalProviderUnsupported(ModelProviderError):
    """A terminal program would ignore the chosen provider; a retry cannot change that."""

    code = ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
    permanent_start_failure = True


class _SavedChoice(Protocol):
    provider: str | None
    model: str | None
    preferred_harness: str | None


def own_sign_in_command(harness: str, actor: str) -> str:
    """The command that stores a sign-in of the program's own for this Agent."""

    return f"mobe agent provider login {harness} --actor {shlex.quote(actor)}"


def named_member_step(spec: HarnessLaunchSpec) -> str:
    """Without ``--member`` a command means the Agent's own member, not the entry or the refused one."""

    if spec.member in (None, spec.name):
        return ""
    return (
        f" This start was for the member {spec.member!r}: add --member {shlex.quote(spec.member)} "
        "when you choose its model and when you start it."
    )


def _clear_saved_args_step(spec: HarnessLaunchSpec, what: str) -> str:
    """Saved start arguments come back at every start, so leaving the option out does not help."""

    return (
        f" If the {what} is in the saved start arguments of this Agent, first run "
        f"'mobe agent args clear {shlex.quote(spec.name)} {spec.harness}', which removes all of them."
    )


def _claude_sign_in_step(spec: HarnessLaunchSpec, *, model_in_args: bool) -> str:
    """How to go back to Claude's own sign-in: only named values replace the saved ones."""

    name = shlex.quote(spec.name)
    member = f" --member {shlex.quote(spec.member)}" if spec.member not in (None, spec.name) else ""
    saved = _clear_saved_args_step(spec, "model") if model_in_args else ""
    return (
        " To use Claude's own sign-in instead, run "
        f"'mobe agent start claude --name {name}{member} --provider anthropic --model sonnet'; "
        f"this also replaces the provider and model saved on the Agent.{saved}{named_member_step(spec)}"
    )


def require_usable_model_choice(
    spec: HarnessLaunchSpec, *, saved: _SavedChoice | None = None
) -> None:
    """Refuse a provider the terminal program cannot use; what *spec* names wins over what *saved* holds.

    The choice saved with the Agent counts when it was saved for this program and *spec* names no
    provider: a launch never passes it on, so the start would quietly use Claude's own account.
    agy has no value that means its own sign-in, so only a named provider is refused there.
    """

    provider_in_args = _extract_option_value(spec.args, "--provider")
    if spec.harness == "agy" and (spec.model_provider or provider_in_args) is not None:
        clear = _clear_saved_args_step(spec, "provider") if provider_in_args is not None else ""
        raise TerminalProviderUnsupported(
            "agy in a terminal uses only its own sign-in, so it cannot use the provider chosen for this start. "
            "Start the Agent again without --provider and --model."
            f"{clear} If agy is not signed in, run '{own_sign_in_command('agy', spec.name)}' first."
            f"{named_member_step(spec)}"
        )
    if spec.harness != "claude" or spec.model_binding is not None:
        return
    if saved is None or spec.model_provider is not None or saved.preferred_harness not in (None, spec.harness):
        stored_provider = stored_model = None
    else:
        stored_provider, stored_model = saved.provider, saved.model
    provider = spec.model_provider or provider_in_args or stored_provider
    model_in_args = _extract_option_value(spec.args, "--model")
    model = spec.model or model_in_args or stored_model
    sign_in = _claude_sign_in_step(spec, model_in_args=(model_in_args or "").startswith("deepseek-"))
    if provider == DEEPSEEK_PROVIDER or (model or "").startswith("deepseek-"):
        raise TerminalProviderUnsupported(_DEEPSEEK_WITHOUT_KEY + sign_in)
    if provider not in {None, "anthropic", "claude"}:
        raise TerminalProviderUnsupported(
            "Claude in a terminal cannot use the provider given with --provider or saved for this Agent. "
            f"Choose a Magpie model for this Agent, then start it again without --provider and --model.{sign_in}"
        )


def with_saved_choice(spec: HarnessLaunchSpec, saved) -> HarnessLaunchSpec:
    """*spec* with the choice saved on the Agent, for the Agent's own member; another member keeps its own."""

    if spec.member not in (None, spec.name):
        return spec
    return replace(spec, model=saved.model, model_provider=saved.provider)


def same_model_choice(spec: HarnessLaunchSpec, saved, stored: HarnessLaunchSpec | None) -> bool:
    """Whether *spec* still names the model and vendor kept for its member: *stored*, else those on the Agent."""

    kept = (saved.model, saved.provider) if stored is None else (stored.model, stored.model_provider)
    return (spec.model, spec.model_provider) == kept


def _pi_auth_key(root: Path, provider: str = DEEPSEEK_PROVIDER) -> str | None:
    """The API key for ``provider`` in one Pi native root, or None."""

    try:
        value = json.loads((Path(root) / "auth.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    entry = value.get(provider) if isinstance(value, dict) else None
    stored = entry.get("key") if isinstance(entry, dict) else None
    return stored.strip() if isinstance(stored, str) and stored.strip() else None


def require_deepseek_key(
    environment: Mapping[str, str], *, allow_legacy_home_fallback: bool = True, member_step: str = ""
) -> str:
    """Return the DeepSeek key or fail without including it in the error, which *member_step* completes."""

    key = environment.get(DEEPSEEK_API_KEY_ENV, "").strip()
    if key:
        return key
    if not allow_legacy_home_fallback:
        raise AgentProviderCredentialMissing(_DEEPSEEK_WITHOUT_KEY + member_step)
    home = Path(environment.get("HOME") or Path.home())
    for root in (home / ".pi" / "agent", home / "my-pi-setup" / "agent"):
        stored = _pi_auth_key(root)
        if stored:
            return stored
    raise ModelProviderError(_DEEPSEEK_WITHOUT_KEY + member_step)


def _pi_settings_defaults(root: Path) -> dict[str, str]:
    """The ``defaultProvider``/``defaultModel`` in one pi settings file."""

    try:
        body = json.loads(
            (Path(root) / PI_SETTINGS_NAME).read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(body, dict):
        return {}
    defaults: dict[str, str] = {}
    for key in ("defaultProvider", "defaultModel"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            defaults[key] = value.strip()
    return defaults


def pi_effective_model_selection(
    spec: HarnessLaunchSpec, *, settings_root: Path | None = None
) -> tuple[str | None, str | None]:
    """The provider/model the controlled loader will actually use."""

    provider = spec.model_provider
    model = spec.model
    if provider is not None and model is not None:
        return provider, model
    defaults: dict[str, str] = {}
    if settings_root is not None:
        defaults.update(_pi_settings_defaults(Path(settings_root)))
    if spec.cwd:
        defaults.update(
            _pi_settings_defaults(Path(spec.cwd) / PI_PROJECT_SETTINGS_DIR)
        )
    if provider is None:
        provider = defaults.get("defaultProvider")
    if model is None:
        model = defaults.get("defaultModel")
    return provider, model


def pi_provider_environment(
    spec: HarnessLaunchSpec,
    environment: Mapping[str, str],
    *,
    native_root: Path | None = None,
    settings_root: Path | None = None,
    allow_legacy_home_fallback: bool = True,
    on_native_selected: Callable[[Path | None], None] | None = None,
) -> dict[str, str]:
    """The per-process credential delta for one Pi launch."""

    if on_native_selected is not None:
        on_native_selected(None)
    validate_model_selection(spec.harness, spec.model_provider, spec.model)
    effective_provider, _effective_model = pi_effective_model_selection(
        spec, settings_root=settings_root
    )
    if effective_provider in {None, "openai"}:
        return {}
    if effective_provider not in {DEEPSEEK_PROVIDER, None, "openai"}:
        return {}
    key = environment.get(DEEPSEEK_API_KEY_ENV, "").strip()
    if not key and native_root is not None and _pi_auth_key(Path(native_root)):
        if on_native_selected is not None:
            on_native_selected(Path(native_root))
        return {}
    if not key and allow_legacy_home_fallback:
        try:
            key = require_deepseek_key(
                environment, allow_legacy_home_fallback=True
            )
        except ModelProviderError:
            key = ""
    if not key:
        raise AgentProviderCredentialMissing(
            f"{_DEEPSEEK_WITHOUT_KEY} Or use Pi's own sign-in: sign in to "
            f"DeepSeek in Pi on this computer, run '{own_sign_in_command('pi', spec.name)}', "
            f"and start the Agent again.{named_member_step(spec)}"
        )
    result = {DEEPSEEK_API_KEY_ENV: key}
    base_url = environment.get(OPENAI_BASE_URL_ENV, "").strip()
    if base_url:
        result[OPENAI_BASE_URL_ENV] = base_url
    return result


def claude_context_defaults(
    provider: str | None,
    model: str | None,
    environment: Mapping[str, str],
) -> dict[str, str]:
    """Return the context sizing ``spec``'s model needs, or nothing."""

    if provider != DEEPSEEK_PROVIDER:
        return {}
    sizing = CLAUDE_CONTEXT_WINDOWS.get(model or DEEPSEEK_MODEL)
    if sizing is None:
        return {}
    window, compact = sizing
    defaults: dict[str, str] = {}
    if not environment.get(CLAUDE_CONTEXT_WINDOW_ENV, "").strip():
        defaults[CLAUDE_CONTEXT_WINDOW_ENV] = str(window)
    if not environment.get(CLAUDE_AUTO_COMPACT_WINDOW_ENV, "").strip():
        defaults[CLAUDE_AUTO_COMPACT_WINDOW_ENV] = str(compact)
    return defaults


def claude_provider_environment(
    spec: HarnessLaunchSpec,
    environment: Mapping[str, str],
    *,
    allow_legacy_home_fallback: bool = True,
) -> dict[str, str]:
    """Return the per-process Claude environment delta for ``spec``."""

    validate_model_selection(spec.harness, spec.model_provider, spec.model, args=spec.args)
    _, effort = split_effort_args("claude", spec.args)
    if spec.model_provider in {None, "anthropic"}:
        return {"CLAUDE_CODE_EFFORT_LEVEL": effort} if effort is not None else {}
    key = require_deepseek_key(
        environment,
        allow_legacy_home_fallback=allow_legacy_home_fallback,
    )
    model = spec.model or DEEPSEEK_MODEL
    return {
        "ANTHROPIC_BASE_URL": anthropic_base_url(environment),
        "ANTHROPIC_AUTH_TOKEN": key,
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "CLAUDE_CODE_SUBAGENT_MODEL": model,
        "CLAUDE_CODE_EFFORT_LEVEL": effort or "max",
        **claude_context_defaults(spec.model_provider, spec.model, environment),
    }


def codex_provider_configuration(
    spec: HarnessLaunchSpec,
    environment: Mapping[str, str],
    *,
    allow_legacy_home_fallback: bool = True,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Return Codex global config argv and environment delta for ``spec``."""

    validate_model_selection(spec.harness, spec.model_provider, spec.model)
    _, effort = split_effort_args("codex", spec.args)
    if spec.model_provider in {None, "openai"}:
        return (("-c", f'model_reasoning_effort="{effort}"') if effort is not None else ()), {}
    key = require_deepseek_key(
        environment,
        allow_legacy_home_fallback=allow_legacy_home_fallback,
        member_step=named_member_step(spec),
    )
    model = spec.model or DEEPSEEK_MODEL
    return (
        (
            "-c",
            'cli_auth_credentials_store="ephemeral"',
            "-c",
            'model_provider="deepseek"',
            "-c",
            f'model="{model}"',
            "-c",
            f'model_reasoning_effort="{effort or "high"}"',
            "-c",
            'model_providers.deepseek.name="deepseek"',
            "-c",
            f'model_providers.deepseek.base_url="{openai_base_url(environment)}"',
            "-c",
            'model_providers.deepseek.wire_api="responses"',
            "-c",
            f'model_providers.deepseek.env_key="{DEEPSEEK_API_KEY_ENV}"',
            "-c",
            "model_providers.deepseek.requires_openai_auth=false",
        ),
        {DEEPSEEK_API_KEY_ENV: key},
    )


def pi_model_definitions(environment: Mapping[str, str]) -> dict[str, dict[str, object]]:
    """The DeepSeek provider definition pi needs to run ``DEEPSEEK_MODEL``."""

    return {
        DEEPSEEK_PROVIDER: {
            "api": "openai-completions",
            "baseUrl": openai_base_url(environment).rstrip("/"),
            "models": [
                {
                    "id": DEEPSEEK_MODEL,
                    "name": "DeepSeek V4.1 Flash",
                    "reasoning": True,
                    "thinkingLevelMap": {
                        "minimal": None,
                        "low": "low",
                        "medium": None,
                        "high": "high",
                        "max": "max",
                    },
                    "input": ["text", "image"],
                    "cost": {
                        "input": 0.3,
                        "output": 1.2,
                        "cacheRead": 0.006,
                        "cacheWrite": 0,
                    },
                    "contextWindow": 1_000_000,
                    "maxTokens": 384_000,
                    "compat": {
                        "supportsStore": False,
                        "supportsDeveloperRole": False,
                        "maxTokensField": "max_tokens",
                        "requiresReasoningContentOnAssistantMessages": True,
                        "thinkingFormat": "deepseek",
                        "supportsStrictMode": True,
                    },
                }
            ],
        }
    }


def pi_model_args(spec: HarnessLaunchSpec) -> tuple[str, ...]:
    """Translate explicit selection to Pi's native arguments."""

    validate_model_selection(spec.harness, spec.model_provider, spec.model)

    def has_option(name: str) -> bool:
        return any(value == name or value.startswith(f"{name}=") for value in spec.args)

    if spec.model_provider is not None and has_option("--provider"):
        raise ModelProviderError(
            "--provider was supplied both as a mobe option and after '--'"
        )
    if spec.model is not None and has_option("--model"):
        raise ModelProviderError(
            "--model was supplied both as a mobe option and after '--'"
        )
    result: list[str] = []
    if spec.model_provider is not None:
        result.extend(("--provider", spec.model_provider))
    if spec.model is not None:
        result.extend(("--model", spec.model))
    return tuple(result)


def agy_provider_environment(
    spec: HarnessLaunchSpec,
    environment: Mapping[str, str],
    *,
    allow_legacy_home_fallback: bool = True,
) -> dict[str, str]:
    """Return the per-process agy environment delta for ``spec``."""

    del allow_legacy_home_fallback
    validate_model_selection(
        spec.harness,
        spec.model_provider,
        spec.model,
        effort=spec.effort,
        args=spec.args,
    )
    if spec.model_provider is None:
        return {}
    key = environment.get(GEMINI_API_KEY_ENV, "").strip()
    if not key:
        raise AgentProviderCredentialMissing(
            "provider 'google' requires an agent-owned GEMINI_API_KEY; "
            "grant one with 'mobe agent secret grant <agent> ... "
            "--environment-name GEMINI_API_KEY' before starting agy, then "
            "restart and unblock the agent"
        )
    return {GEMINI_API_KEY_ENV: key}
