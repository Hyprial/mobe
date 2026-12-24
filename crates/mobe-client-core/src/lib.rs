//! Pure-Rust cross-platform mobile client core for Mobe wire protocol v1.
//!
//! Implements the frozen WP3 <-> WP4 mobile wire specification without Python,
//! PyO3, Ractor, or FFI transport dependencies. Tunnel I/O is abstracted behind
//! [`transport`], allowing WP5 (`mobe-tailcat-mobile`) to adapt directly while
//! tests drive the full protocol over an in-process scripted fake.

pub mod keys;
pub mod pairing;
pub mod shared_transport;
pub mod store;
pub mod transport;
pub mod wire;

use std::fmt;

pub use keys::{
    canonical_json, clamp_x25519, derive_client_keypair, derive_target_host,
    generate_master_private, generate_operation_key, generate_request_id, DerivedClientKey,
};
pub use pairing::{
    normalize_short_code, parse_intro_carrier, parse_pairing_carrier, poll_pair_status,
    resolve_intro, secret_hash_hex, submit_pair_request, IntroCarrier, PairPendingResponse,
    PairStatusOutcome, PairingCarrier, PairingTimeouts,
};
pub use shared_transport::{SharedTunnelClient, SharedTunnelTransport};
pub use store::{
    AtomicJsonStore, CursorEntry, CursorKey, CursorStore, HistoryMessage, InMemoryStore,
    LedgerEntry, LedgerKey, LedgerState, SettlementReceipt, StoreBackend, WriteLedger,
};
pub use transport::{
    OpenParams, TransportError, TunnelClient, TunnelStream, TunnelTransport, MAX_TRANSPORT_IO_BYTES,
};
pub use wire::{
    descriptor::{
        compute_catalog_digest, compute_method_revision, BackendConnectionProjection, HelloOk,
        MethodDescriptor, ProjectedMethod, RevisionDiagnostic, ValidatedDescriptor,
    },
    frame::{FramedStream, MAX_FRAME_BYTES, MAX_REQUEST_PARAMS_BYTES, MAX_RESPONSE_RESULT_BYTES},
    rpc::{build_read_request, build_write_request, parse_rpc_response, RpcRequest},
    session::{
        HistorySyncResult, MobileSession, ReconcileReport, SessionTimeouts, WriteOutcome,
        DEFAULT_IDLE_RECONNECT_MS,
    },
    stream::{
        build_stream_request, open_event_stream, parse_stream_open_response, MobileEventStream,
        StreamRequest,
    },
    DispatchState, WireError, CAPABILITY_METHOD_METADATA, CAPABILITY_OWNER_NAME,
    CAPABILITY_SERVER_STREAM,
    DEFAULT_HANDSHAKE_TIMEOUT_MS, DEFAULT_REQUEST_TIMEOUT_MS, DEFAULT_STREAM_READ_TIMEOUT_MS,
    INTERFACE_VERSION, WIRE_VERSION,
};

/// Unified error type returned across pairing, framing, descriptor, RPC, store, and session APIs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ClientError {
    InvalidKey(String),
    InvalidCarrier(String),
    InvalidShortCode,
    InvalidInstallationName,
    IntroRequired { target_host: String },
    FrameInvalidLength(usize),
    FrameTruncated,
    FrameClosed,
    FrameInvalidUtf8,
    VersionMismatch { client: u32, daemon: u32 },
    EmptyMethods,
    CatalogDigestMismatch { expected: String, actual: String },
    MethodNotFound(String),
    MethodDisabled(String),
    WriteMethodDisabled(String),
    ForbiddenIdentityField(String),
    ParamsTooLarge { actual: usize, limit: usize },
    ResponseTooLarge { actual: usize, limit: usize },
    CannotResendUnknown(String),
    AlreadySettled(String),
    StoreCorrupted(String),
    StoreIo(String),
    Transport(TransportError),
    Wire(WireError),
    InvalidRequest(String),
    InvalidResponse(String),
}

impl fmt::Display for ClientError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for ClientError {}

impl From<TransportError> for ClientError {
    fn from(err: TransportError) -> Self {
        Self::Transport(err)
    }
}

impl From<WireError> for ClientError {
    fn from(err: WireError) -> Self {
        Self::Wire(err)
    }
}
