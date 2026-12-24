"""Packaged TypeSafe worker for the ``python_worker`` harness mechanism.

The parent process owns admission and inbox custody.  This module owns only
the v1 JSONL wire and a bounded executor; it never acknowledges, retries, or
discards an inbox row.

Frames are written to stdout as bytes: the parent accepts only a bare ``\\n``
ending, and text mode on Windows would write ``\\r\\n``.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
import hashlib
import importlib.metadata
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from mobe.kernel import ipc_errors
from .binding import LAUNCH_ENV, WorkerBinding

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 8 * 1024 * 1024
MAX_ID_LEN = 256
MAX_SEEN_IDS = 10_000
MAX_LABEL_LEN = 128
MAX_OUTPUT_BYTES = 262_144
CONCURRENCY = 10
_CALL_LINE = re.compile(
    rb'\{"id":("(?:[^"\\]|\\.)*"),"op":"call","payload":(.*),"v":%d\}\n' % PROTOCOL_VERSION,
    re.DOTALL,
)


def canonical_startup_json(value: object) -> bytes:
    """Canonical UTF-8 JSON used for the startup hash golden."""

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def startup_hash(value: object) -> str:
    return hashlib.sha256(canonical_startup_json(value)).hexdigest()


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_non_finite(value: str) -> object:
    raise ValueError(f"non-finite JSON number: {value}")


def _read_frame(line: bytes) -> object:
    """Read one line. The payload of a call that is not parsed is returned as text.

    The parent writes a call with sorted keys and no spaces, so its id is known
    without the payload, and the call is answered like any other. A line that
    names no call has no id to answer and stays a protocol failure.
    """

    try:
        return json.loads(
            line.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite,
        )
    except RecursionError:
        call = _CALL_LINE.fullmatch(line)
        if call is None:
            raise ValueError("protocol frame is not parsed") from None
    return {
        "v": PROTOCOL_VERSION,
        "op": "call",
        "id": json.loads(call[1]),
        "payload": call[2].decode("utf-8"),
    }


class WorkerError(ValueError):
    """A sanitized, terminal worker error."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(message[:500].encode("utf-8", "backslashreplace").decode("utf-8"))


def _json_content(value: object, *, allow_null: bool = True) -> bool:
    if value is None:
        return allow_null
    if isinstance(value, str):
        return True
    if isinstance(value, list):
        return all(_json_content(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _json_content(item) for key, item in value.items())
    return False


def _require_object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise WorkerError("PROVIDER_INVALID_REQUEST", f"{label} must be an object")
    return value


def _only_keys(value: dict[str, object], allowed: set[str], label: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise WorkerError(
            "PROVIDER_INVALID_REQUEST",
            f"{label} has unknown fields: {', '.join(sorted(unknown))}",
        )


def _parse_questions(raw: object) -> tuple[dict[str, object], dict[str, object]]:
    questions = _require_object(raw, "questions")
    if not questions:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "questions must not be empty")
    parsed: dict[str, object] = {}
    for name, raw_question in questions.items():
        if not isinstance(name, str) or not name:
            raise WorkerError("PROVIDER_INVALID_REQUEST", "question names must be non-empty strings")
        question = _require_object(raw_question, f"questions.{name}")
        _only_keys(question, {"type", "instructions", "criteria"}, f"questions.{name}")
        kind = question.get("type")
        if kind not in {"noul", "choice", "score"}:
            raise WorkerError("PROVIDER_INVALID_REQUEST", f"questions.{name}.type is invalid")
        if "instructions" in question and not _json_content(question["instructions"]):
            raise WorkerError("PROVIDER_INVALID_REQUEST", f"questions.{name}.instructions is invalid")
        criteria = question.get("criteria")
        if kind == "noul":
            if criteria is not None:
                criteria_obj = _require_object(criteria, f"questions.{name}.criteria")
                _only_keys(criteria_obj, {"true", "false"}, f"questions.{name}.criteria")
                if any(not _json_content(item) for item in criteria_obj.values()):
                    raise WorkerError("PROVIDER_INVALID_REQUEST", f"questions.{name}.criteria is invalid")
        elif kind == "choice":
            criteria_obj = _require_object(criteria, f"questions.{name}.criteria")
            if not criteria_obj or any(not isinstance(key, str) or not key for key in criteria_obj):
                raise WorkerError("PROVIDER_INVALID_REQUEST", f"questions.{name}.criteria must be non-empty")
            if any(not _json_content(item) for item in criteria_obj.values()):
                raise WorkerError("PROVIDER_INVALID_REQUEST", f"questions.{name}.criteria is invalid")
        else:
            if not isinstance(criteria, list) or not criteria or any(not _json_content(item, allow_null=False) for item in criteria):
                raise WorkerError("PROVIDER_INVALID_REQUEST", f"questions.{name}.criteria must be a non-empty array")
        parsed[name] = question
    return parsed, questions


def parse_payload(value: object, binding: WorkerBinding) -> tuple[object, dict[str, object], str]:
    try:
        return _parse_payload(value, binding)
    except RecursionError:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "payload is not validated") from None


def _parse_payload(value: object, binding: WorkerBinding) -> tuple[object, dict[str, object], str]:
    payload = _require_object(value, "payload")
    _only_keys(payload, {"state", "questions", "model"}, "payload")
    state = payload.get("state")
    if not _json_content(state, allow_null=False) or not isinstance(state, (str, dict, list)):
        raise WorkerError("PROVIDER_INVALID_REQUEST", "state must be a string, object, or array")
    questions, original = _parse_questions(payload.get("questions"))
    try:
        if "model" in payload and not isinstance(payload["model"], str):
            raise ValueError
        model = binding.select(payload.get("model"))
    except ValueError:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "model is outside the bound decision model set") from None
    return state, questions, model


def _sdk_questions(raw: dict[str, object]) -> dict[str, object]:
    from typesafe_sdk import Choice, Noul, Score

    result: dict[str, object] = {}
    for name, question in raw.items():
        assert isinstance(question, dict)
        kwargs: dict[str, object] = {}
        if "instructions" in question:
            kwargs["instructions"] = question["instructions"]
        kind = question["type"]
        if "criteria" in question:
            kwargs["criteria"] = question["criteria"]
        if kind == "noul":
            result[name] = Noul(**kwargs)
        elif kind == "choice":
            result[name] = Choice(**kwargs)
        else:
            result[name] = Score(**kwargs)
    return result


def _response_output(
    response: object, model: str, question_names: set[str]
) -> dict[str, object]:
    dump = getattr(response, "model_dump", None)
    value = dump(mode="json") if callable(dump) else None
    if not isinstance(value, dict):
        raise WorkerError("PROVIDER_TRANSIENT_FAILURE", "TypeSafe response was not an object", retryable=True)
    usage = value.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    answers = value.get("answers")
    if not isinstance(answers, dict) or set(answers) != question_names:
        raise WorkerError("PROVIDER_TRANSIENT_FAILURE", "TypeSafe response had no answers", retryable=True)
    return {
        "model": value.get("model") if isinstance(value.get("model"), str) else model,
        "answers": answers,
        "usage": {
            "inputTokens": usage.get("input_tokens"),
            "outputTokens": usage.get("output_tokens"),
        },
    }


def _vendor_error(error: BaseException) -> WorkerError:
    try:
        import typesafe_sdk as sdk

        if isinstance(error, (sdk.TypeSafeAuthenticationError, sdk.TypeSafePermissionDeniedError)):
            return WorkerError("PROVIDER_AUTHENTICATION_FAILED", "TypeSafe credential is unavailable")
        if isinstance(error, (sdk.TypeSafeBadRequestError, sdk.TypeSafeUnprocessableEntityError)):
            return WorkerError("PROVIDER_INVALID_REQUEST", "TypeSafe rejected the request")
        if isinstance(error, sdk.TypeSafeRateLimitError):
            return WorkerError("PROVIDER_TRANSIENT_FAILURE", "TypeSafe rate limit", retryable=True)
        if isinstance(error, (sdk.TypeSafeAPITimeoutError, sdk.TypeSafeAPIConnectionError, sdk.TypeSafeInternalServerError)):
            return WorkerError("PROVIDER_TRANSIENT_FAILURE", "TypeSafe service is temporarily unavailable", retryable=True)
    except (AttributeError, ImportError):
        pass
    return WorkerError("PROVIDER_TRANSIENT_FAILURE", "TypeSafe call failed", retryable=True)


def _startup_metadata(kind: str, binding: WorkerBinding) -> dict[str, object]:
    try:
        sdk_version = importlib.metadata.version("typesafe-sdk")
    except importlib.metadata.PackageNotFoundError as error:
        raise WorkerError(ipc_errors.HARNESS_START_FAILED, "typesafe-sdk is unavailable") from error
    if sdk_version != "0.7.0":
        raise WorkerError(ipc_errors.HARNESS_START_FAILED, "typesafe-sdk version mismatch")
    script_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    values = {
        "kind": kind,
        "effectiveConfig": binding.effective_config(CONCURRENCY, PROTOCOL_VERSION),
        "typesafeSdkVersion": sdk_version,
        "scriptSha256": script_hash,
    }
    startup_hash = startup_hash_for_values(values)
    return {
        **values,
        "startupHash": startup_hash,
        "credentialSource": "gateway",
    }


def startup_hash_for_values(values: dict[str, object]) -> str:
    return startup_hash(values)


def _serialize_bounded_output(output: object) -> dict[str, object]:
    if not isinstance(output, dict):
        raise WorkerError("PROVIDER_INVALID_REQUEST", "worker output must be an object")
    encoded = json.dumps(output, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "worker output exceeds size bound")
    return output


def build_result_frame(
    request_id: str,
    output: dict[str, object],
    *,
    label: str | None = None,
) -> dict[str, object]:
    """Construct a closed result frame with bounded label and output."""

    if not isinstance(request_id, str) or not request_id or len(request_id) > MAX_ID_LEN:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "worker request id is invalid")
    bounded_output = _serialize_bounded_output(output)
    frame: dict[str, object] = {
        "v": PROTOCOL_VERSION,
        "type": "result",
        "id": request_id,
        "ok": True,
        "output": bounded_output,
    }
    if label is not None:
        if (
            not isinstance(label, str)
            or not label
            or not label.strip()
            or len(label) > MAX_LABEL_LEN
        ):
            raise WorkerError("PROVIDER_INVALID_REQUEST", "worker route label is invalid")
        frame["label"] = label
    return frame


def build_route_frame(
    request_id: str,
    *,
    outcome: str,
    label: str | None = None,
    output: dict[str, object] | None = None,
) -> dict[str, object]:
    """Construct a closed terminal route frame with bounded label and output."""

    if not isinstance(request_id, str) or not request_id or len(request_id) > MAX_ID_LEN:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "worker request id is invalid")
    if outcome not in {"done", "next", "refused"}:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "worker route outcome is invalid")
    frame: dict[str, object] = {
        "v": PROTOCOL_VERSION,
        "type": "route",
        "id": request_id,
        "ok": outcome != "refused",
        "outcome": outcome,
    }
    if outcome == "next":
        if (
            not isinstance(label, str)
            or not label
            or not label.strip()
            or len(label) > MAX_LABEL_LEN
        ):
            raise WorkerError("PROVIDER_INVALID_REQUEST", "worker route label is invalid")
        frame["label"] = label
    elif label is not None:
        raise WorkerError("PROVIDER_INVALID_REQUEST", "route label is only valid for next")
    if output is not None:
        frame["output"] = _serialize_bounded_output(output)
    return frame


def _emit(lock: threading.Lock, value: dict[str, object]) -> None:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    with lock:
        sys.stdout.buffer.write(encoded.encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()


def _error_frame(
    lock: threading.Lock,
    request_id: str,
    *,
    stage: str,
    code: str,
    message: str,
    retryable: bool,
) -> None:
    _emit(
        lock,
        {
            "v": PROTOCOL_VERSION,
            "type": "error",
            "id": request_id,
            "ok": False,
            "stage": stage,
            "code": code,
            "message": message[:500],
            "retryable": retryable,
        },
    )


def _run_call(
    lock: threading.Lock,
    active: list[int],
    active_lock: threading.Lock,
    request_id: str,
    state: object,
    questions: dict[str, object],
    model: str,
    binding: WorkerBinding,
) -> None:
    with active_lock:
        active[0] += 1
        current = active[0]
    started = time.monotonic()
    try:
        from typesafe_sdk import RetryPolicy, TypeSafeClient

        client = TypeSafeClient(api_key=binding.key, base_url=binding.url, model=model,
                                retry=RetryPolicy(max_retries=0))
        try:
            response = client.system_one(state, _sdk_questions(questions), model=model)
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        output = _response_output(response, model, set(questions))
        result_frame = build_result_frame(request_id, output)
        _emit(
            lock,
            {
                "v": PROTOCOL_VERSION,
                "type": "metric",
                "id": request_id,
                "segment": "call",
                "durationMs": max(0, int((time.monotonic() - started) * 1000)),
                "ok": True,
                "inFlight": current,
                "queueDepth": 0,
            },
        )
        _emit(lock, result_frame)
    except WorkerError as error:
        _emit(
            lock,
            {
                "v": PROTOCOL_VERSION,
                "type": "metric",
                "id": request_id,
                "segment": "call",
                "durationMs": max(0, int((time.monotonic() - started) * 1000)),
                "ok": False,
                "inFlight": current,
                "queueDepth": 0,
            },
        )
        _error_frame(lock, request_id, stage="call", code=error.code, message=str(error), retryable=error.retryable)
    except Exception as error:  # noqa: BLE001 - vendor boundary is sanitized
        mapped = _vendor_error(error)
        _emit(
            lock,
            {
                "v": PROTOCOL_VERSION,
                "type": "metric",
                "id": request_id,
                "segment": "call",
                "durationMs": max(0, int((time.monotonic() - started) * 1000)),
                "ok": False,
                "inFlight": current,
                "queueDepth": 0,
            },
        )
        _error_frame(lock, request_id, stage="call", code=mapped.code, message=str(mapped), retryable=mapped.retryable)
    finally:
        with active_lock:
            active[0] -= 1


def run(kind: str) -> int:
    if kind != "jev":
        print("python worker accepts only --kind jev", file=sys.stderr)
        return 2
    # Import/config validation happens before ready.  Importing here also keeps
    # the parent process free of the SDK dependency's network/client state.
    try:
        from typesafe_sdk import Choice, Noul, Score, TypeSafeClient  # noqa: F401

        binding = WorkerBinding.decode(os.environ.pop(LAUNCH_ENV, None))
        metadata = _startup_metadata(kind, binding)
    except WorkerError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - startup is fail-closed
        print(f"worker startup failed: {type(error).__name__}", file=sys.stderr)
        return 1

    lock = threading.Lock()
    print(f"mobe-worker-ready-emitted-at-ms {int(time.time() * 1000)}", file=sys.stderr, flush=True)
    _emit(lock, {"v": PROTOCOL_VERSION, "type": "ready", "kind": kind, "pid": os.getpid(), **metadata})
    executor = ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix="mobe-jev")
    active = [0]
    active_lock = threading.Lock()
    futures: set[Future[object]] = set()
    seen_ids: OrderedDict[str, None] = OrderedDict()
    accepting = True
    try:
        while True:
            line = sys.stdin.buffer.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n") or line.endswith(b"\r\n"):
                print("protocol frame is too large or not LF-delimited", file=sys.stderr)
                return 1
            decode_started = time.monotonic()
            try:
                frame = _read_frame(line)
                if not isinstance(frame, dict):
                    raise ValueError("frame must be an object")
                if frame.get("v") != PROTOCOL_VERSION or frame.get("op") not in {"call", "stop"}:
                    raise ValueError("unsupported protocol frame")
                if frame["op"] == "stop":
                    if set(frame) != {"v", "op"}:
                        raise ValueError("stop has unknown fields")
                    accepting = False
                    break
                if set(frame) != {"v", "op", "id", "payload"}:
                    raise ValueError("call has unknown fields")
                request_id = frame["id"]
                if not isinstance(request_id, str) or not request_id or len(request_id) > MAX_ID_LEN:
                    raise ValueError("call id must be bounded and non-empty")
                if request_id in seen_ids:
                    raise ValueError("call id is already live")
                seen_ids[request_id] = None
                while len(seen_ids) > MAX_SEEN_IDS:
                    seen_ids.popitem(last=False)
                state, questions, model = parse_payload(frame["payload"], binding)
                _emit(
                    lock,
                    {
                        "v": PROTOCOL_VERSION,
                        "type": "metric",
                        "id": request_id,
                        "segment": "decode",
                        "durationMs": max(0, int((time.monotonic() - decode_started) * 1000)),
                        "ok": True,
                        "inFlight": active[0],
                        "queueDepth": 0,
                    },
                )
            except WorkerError as error:
                request_id = frame.get("id", "") if isinstance(locals().get("frame"), dict) else ""
                if isinstance(request_id, str) and request_id:
                    _emit(lock, {"v": PROTOCOL_VERSION, "type": "metric", "id": request_id, "segment": "decode", "durationMs": max(0, int((time.monotonic() - decode_started) * 1000)), "ok": False, "inFlight": active[0], "queueDepth": 0})
                    _error_frame(lock, request_id, stage="decode", code=error.code, message=str(error), retryable=error.retryable)
                else:
                    print(str(error), file=sys.stderr)
                    return 1
                continue
            except (TypeError, ValueError, RecursionError) as error:
                print(f"protocol frame rejected: {type(error).__name__}", file=sys.stderr)
                return 1
            if len(futures) >= CONCURRENCY:
                _error_frame(
                    lock,
                    request_id,
                    stage="protocol",
                    code="HARNESS_TRANSIENT_FAILURE",
                    message="worker concurrency bound exceeded",
                    retryable=True,
                )
                return 1
            future = executor.submit(_run_call, lock, active, active_lock, request_id, state, questions, model, binding)
            futures.add(future)
            futures = {item for item in futures if not item.done()}
    finally:
        if accepting:
            # EOF is equivalent to stop for a child that has no more parent.
            accepting = False
        for future in tuple(futures):
            future.result()
        executor.shutdown(wait=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--kind")
    args, unknown = parser.parse_known_args(argv)
    if unknown or args.kind is None:
        print("usage: python -m mobe.core.edge.adapters.harness.python_worker._python_worker --kind jev", file=sys.stderr)
        return 2
    return run(args.kind)


if __name__ == "__main__":
    raise SystemExit(main())
