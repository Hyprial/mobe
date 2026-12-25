# Decision (KP-225, owner 2026-12-25):
# - A gateway that is already running is used on every platform, so the lookup
#   comes before the question whether this system has a user service manager.
# - Without one (Windows: `magpie daemon` answers "unsupported" there), mobe does
#   not start the gateway. The refusal tells the user how to open it.
# - Without one, a timeout is treated like a refused connection: Windows retries
#   a closed loopback port for about as long as the probe waits.
# Decision (#2994, 2026-12-25):
# - ``list_models`` is the one check behind the page, the CLI and doctor. It
#   runs no command, writes nothing and uses no management key; nothing is
#   remembered between calls. Only a launch starts the gateway.
# - When the gateway cannot be reached, the program on PATH or the address file
#   that a Magpie run left behind tells "not running" from "not installed".
#   Every other failure stays "unknown".
"""Local model execution through the user's independently managed gateway."""

import os
import re
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from mobe.core.runtime.ports import ChatCompletion, ChatTurn, DecisionModelExecution, ModelExecution, ModelProviderError
from mobe.kernel import (
    PrivateAccessUnsupported,
    ProcessFileLock,
    secure_private_directory,
    user_service_manager,
)

from .device_tools import resolve
from .gateway import Gateway, discover, receipt_path

_UNREACHED = ("service_missing", "service_unavailable", "service_manager_unavailable", "gateway_offline")

OPEN_GATEWAY = (
    "Magpie is not answering, and mobe cannot start it on this system. Open the Magpie app, "
    "or run `magpie serve` in a terminal and keep it open, then try again. "
    "To open the app at every sign-in, run `magpie autostart on`."
)


def command(*args: str, input_value: bytes = b"") -> bytes:
    try:
        result = subprocess.run(
            ["magpie", *args],
            input=input_value,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            env={**os.environ, "NO_COLOR": "1"},
        )
    except FileNotFoundError:
        raise ModelProviderError("service_missing") from None
    except (OSError, subprocess.TimeoutExpired):
        raise ModelProviderError("service_unavailable") from None
    if result.returncode != 0:
        raise ModelProviderError("service_unavailable")
    return result.stdout


@contextmanager
def locked(directory: Path, name: str) -> Iterator[None]:
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        secure_private_directory(directory)
        with ProcessFileLock(directory / name) as lock:
            lock.acquire(timeout=30)
            yield
    except (OSError, PrivateAccessUnsupported):
        raise ModelProviderError("private_state_unavailable") from None


def _catalog() -> tuple[Gateway, tuple[str, ...]]:
    gateway = discover()
    try:
        return gateway, gateway.catalog()
    except ModelProviderError as error:
        unanswered = error.reason == "gateway_offline" or error.detail == "timeout"
        if unanswered and user_service_manager() is None:
            raise ModelProviderError("service_manager_unavailable", guidance=OPEN_GATEWAY) from None
        raise


def _online() -> tuple[Gateway, tuple[str, ...]] | None:
    try:
        return _catalog()
    except ModelProviderError as error:
        if error.reason != "gateway_offline":
            raise
        return None


def _decision_gateway(model_id: str) -> Gateway:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", model_id) or model_id.startswith("group/"):
        raise ModelProviderError("invalid_decision_model")
    gateway = discover()
    gateway.verify()
    return gateway


@contextmanager
def _named_problem() -> Iterator[None]:
    try:
        yield
    except ModelProviderError as error:
        if error.reason in _UNREACHED:
            if resolve("magpie") or os.path.exists(receipt_path()):
                error.problem = "not-running"
            else:
                error.problem, error.guidance = "not-installed", None
        raise


class MagpieProvider:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def verified_gateway(self) -> tuple[str, int]:
        gateway = discover(require_receipt=True)
        gateway.verify()
        return gateway.host, gateway.port

    @_named_problem()
    def list_models(self) -> tuple[str, ...]:
        return _catalog()[1]

    def prepare_decision_model(self, model_id: str) -> DecisionModelExecution:
        gateway = _decision_gateway(model_id)
        return DecisionModelExecution(model_id, gateway.url, "magpie")

    def probe_decision_model(self, model_id: str) -> None:
        gateway = _decision_gateway(model_id)
        response = gateway.request("/v1/systemone", token="magpie", payload={
            "model": model_id, "state": "1", "questions": {"check": {"type": "noul", "instructions": "Is this 1?"}},
        })
        answers = response.get("answers")
        answer = answers.get("check") if isinstance(answers, dict) else None
        if not isinstance(answer, dict) or answer.get("type") != "noul":
            raise ModelProviderError("gateway_response")
        probability = answer.get("noul")
        if type(probability) not in (int, float) or not 0 <= probability <= 1:
            raise ModelProviderError("gateway_response")

    def ready(self, *, connect_only: bool = False) -> tuple[Gateway, tuple[str, ...]]:
        ready = _online()
        if ready is not None:
            return ready
        if connect_only:
            raise ModelProviderError("gateway_offline")
        with locked(self.directory, "service.lock"):
            ready = _online()
            if ready is not None:
                return ready
            status = command("daemon", "status").splitlines()
            first = status[0] if status else b""
            if b"the magpie service isn't installed" in first:
                command("daemon", "install", "--no-web")
            elif b"the magpie service is not running" in first:
                command("daemon", "start")
            elif b"the magpie service is running" not in first:
                raise ModelProviderError("service_unavailable")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                ready = _online()
                if ready is not None:
                    return ready
                time.sleep(0.1)
            raise ModelProviderError("gateway_offline")

    @_named_problem()
    def prepare_model(self, model_id: str) -> ModelExecution:
        gateway, models = self.ready()
        if model_id not in models:
            raise ModelProviderError("model_not_found" if models else "no_models")
        return ModelExecution(model_id=model_id, gateway_url=gateway.url)

    def complete_chat(
        self,
        model_id: str,
        messages: Sequence[ChatTurn],
        *,
        temperature: float = 0.2,
    ) -> ChatCompletion:
        gateway, models = self.ready()
        if model_id not in models:
            raise ModelProviderError("model_not_found")
        response = gateway.request(
            "/v1/chat/completions",
            token="magpie",
            payload={
                "model": model_id,
                "messages": [{"role": item.speaker.value, "content": item.text} for item in messages],
                "temperature": temperature,
            },
        )
        choices = response.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ModelProviderError("gateway_response")
        usage = response.get("usage")

        def count(key):
            value = usage.get(key) if isinstance(usage, dict) else None
            return value if type(value) is int and value >= 0 else None

        return ChatCompletion(text, count("prompt_tokens"), count("completion_tokens"), count("total_tokens"))
