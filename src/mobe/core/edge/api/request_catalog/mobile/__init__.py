'''Public exports for the daemon mobile pairing and authorization subpackage.'''

from __future__ import annotations

from .admission import (
    CAPABILITY_SERVER_STREAM,
    FORBIDDEN_IDENTITY_FIELDS,
    LEGACY_MOBILE_STREAM_WHITELIST,
    LEGACY_MOBILE_WHITELIST,
    LEGACY_VERIFIED_WRITES,
    HelloSession,
    build_mobile_catalog,
    handle_hello,
    handle_pair_frame,
    handle_pair_status_frame,
    handle_rpc_request,
    project_mobile_params_schema,
    serve_stream_request,
)
from .codec import (
    DEFAULT_MOBILE_PORT, INTRO_KIND, MAX_PAIR_ATTEMPTS, MAX_PAIR_STATUS_POLLS,
    PAIRING_KIND, PAIRING_TTL_MS, WIRE_VERSION, IntroPayload, PairingPayload,
    canonical_json_bytes, canonical_json_text, derive_target_host, encode_intro_code,
    encode_pairing_code, encode_pairing_link, pairing_request_id, generate_bearer, generate_pairing_secret, generate_short_code,
    normalize_short_code, parse_intro_code, parse_pairing_code, parse_pairing_link, sha256_hex, short_code_to_secret,
)
from .listener import (
    HANDSHAKE_TIMEOUT_SECONDS,
    IDLE_TIMEOUT_SECONDS,
    MAX_CONCURRENT_STREAMS,
    MAX_STREAMS_PER_BINDING,
    MOBILE_INGRESS_RELPATH,
    MobileAdmissionServer,
    mobile_ingress_socket_path,
)
from .methods import (
    FORWARDING_UNAVAILABLE, MOBILE_BINDINGS, MOBILE_PAIR_CONFIRM_SPEC, MOBILE_PAIR_CREATE_SPEC,
    MOBILE_PAIR_REJECT_SPEC, MOBILE_PAIR_REVOKE_SPEC, MOBILE_PAIR_STATUS_SPEC, SIDECAR_EXPOSE_UNSUPPORTED,
    desired_mobile_exposure_for_app, require_serving_owner_uid,
)
from .paired import CAPABILITY_METHOD_METADATA
from .state import (
    STATE_SCHEMA_VERSION, BindingSummary, ConfirmedPairing, CreatedPairing, MobileAccessError,
    MobileAccessStore, MobileBinding, MobileStatusSnapshot, PairingTombstone, PairRequestResult,
    PairStatusResult, PendingPairing, PendingSummary, RevokedBinding, mobile_access_store_path,
)

from .wire import (
    INTERFACE_VERSION,
    MAX_FRAME_BYTES,
    MAX_REQUEST_PARAMS_BYTES,
    MAX_RESPONSE_RESULT_BYTES,
    WIRE_PROTOCOL,
    FrameProtocolError,
    check_protocol_version,
    compute_catalog_digest,
    compute_method_revision,
    encode_frame,
    error_frame,
    read_frame,
    write_frame,
)

__all__ = [
    'BindingSummary', 'CAPABILITY_METHOD_METADATA', 'CAPABILITY_SERVER_STREAM', 'ConfirmedPairing', 'CreatedPairing', 'DEFAULT_MOBILE_PORT',
    'FORBIDDEN_IDENTITY_FIELDS', 'FORWARDING_UNAVAILABLE', 'FrameProtocolError',
    'HANDSHAKE_TIMEOUT_SECONDS', 'HelloSession', 'IDLE_TIMEOUT_SECONDS', 'INTERFACE_VERSION',
    'INTRO_KIND', 'IntroPayload', 'MAX_CONCURRENT_STREAMS', 'MAX_FRAME_BYTES',
    'MAX_PAIR_ATTEMPTS', 'MAX_PAIR_STATUS_POLLS', 'MAX_REQUEST_PARAMS_BYTES',
    'MAX_RESPONSE_RESULT_BYTES', 'MAX_STREAMS_PER_BINDING', 'MOBILE_BINDINGS',
    'MOBILE_INGRESS_RELPATH', 'MOBILE_PAIR_CONFIRM_SPEC', 'MOBILE_PAIR_CREATE_SPEC',
    'MOBILE_PAIR_REJECT_SPEC', 'MOBILE_PAIR_REVOKE_SPEC', 'MOBILE_PAIR_STATUS_SPEC', 'LEGACY_MOBILE_STREAM_WHITELIST', 'LEGACY_MOBILE_WHITELIST',
    'MobileAccessError', 'MobileAccessStore', 'MobileAdmissionServer', 'MobileBinding',
    'MobileStatusSnapshot', 'PAIRING_KIND', 'PAIRING_TTL_MS', 'PairRequestResult',
    'PairStatusResult', 'PairingPayload', 'PairingTombstone', 'PendingPairing',
    'PendingSummary', 'RevokedBinding', 'SIDECAR_EXPOSE_UNSUPPORTED', 'STATE_SCHEMA_VERSION',
    'LEGACY_VERIFIED_WRITES', 'WIRE_PROTOCOL', 'WIRE_VERSION', 'build_mobile_catalog',
    'canonical_json_bytes', 'canonical_json_text', 'check_protocol_version',
    'compute_catalog_digest', 'compute_method_revision', 'derive_target_host',
    'desired_mobile_exposure_for_app', 'encode_frame', 'encode_intro_code',
    'encode_pairing_code', 'encode_pairing_link', 'pairing_request_id', 'error_frame', 'generate_bearer', 'generate_pairing_secret',
    'generate_short_code', 'handle_hello', 'handle_pair_frame', 'handle_pair_status_frame',
    'handle_rpc_request', 'mobile_access_store_path', 'mobile_ingress_socket_path',
    'normalize_short_code', 'parse_intro_code', 'parse_pairing_code', 'parse_pairing_link',
    'project_mobile_params_schema', 'read_frame', 'require_serving_owner_uid',
    'serve_stream_request', 'sha256_hex', 'short_code_to_secret', 'write_frame',
]
