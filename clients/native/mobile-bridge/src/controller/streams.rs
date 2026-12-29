//! Isolated authenticated SSE stream registry and non-blocking stream commands.
//!
//! Decisions (2026-12-18, #1286 mobile slice):
//! - Active `MobileEventStream` handles live outside `ControllerState` so live
//!   SSE reads and local cancellations never block serial write RPCs.
//! - `suspend_epoch` advances on every `suspend()` or session teardown so an
//!   in-flight `stream_open` completing after suspend closes its stream instead
//!   of inserting a stale handle (`STREAM_CANCELLED`).
//! - At most one active stream exists per generation (opening a replacement
//!   cancels any prior slot first), and concurrent in-flight opens are bounded
//!   by `MAX_IN_FLIGHT_STREAM_OPENS` (`DAEMON_UNAVAILABLE`) before dialing.
//! - Public commands: `stream_open`, `stream_read`, `stream_close`, `suspend`,
//!   and `active_stream_count`.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use mobe_client_core::{
    open_event_stream, ClientError, MobileEventStream, StoreBackend, TransportError, TunnelClient,
    TunnelStream, TunnelTransport, DEFAULT_STREAM_READ_TIMEOUT_MS,
};
use serde_json::Value;

use crate::types::{load_full_intro, map_client_error, BridgeError};
use crate::vault::SecretVault;

use super::{MobileController, RuntimePhase};

const STREAM_READ_SLICE_MS: u64 = 250;
const STREAM_CHUNK_BYTES: usize = 8192;
const MAX_IN_FLIGHT_STREAM_OPENS: usize = 2;

pub(crate) struct StreamSlot<C: TunnelClient, S: TunnelStream> {
    cancelled: Arc<AtomicBool>,
    stream: Mutex<Option<MobileEventStream<C, S>>>,
}

impl<C: TunnelClient, S: TunnelStream> StreamSlot<C, S> {
    fn cancel(&self) {
        self.cancelled.store(true, Ordering::Release);
        if let Ok(mut guard) = self.stream.try_lock() {
            if let Some(mut active) = guard.take() {
                active.close();
            }
        }
    }
}

pub(crate) struct StreamRegistry<C: TunnelClient, S: TunnelStream> {
    next_id: u64,
    suspend_epoch: u64,
    in_flight_opens: usize,
    slots: BTreeMap<String, Arc<StreamSlot<C, S>>>,
}

impl<C: TunnelClient, S: TunnelStream> Default for StreamRegistry<C, S> {
    fn default() -> Self {
        Self {
            next_id: 0,
            suspend_epoch: 0,
            in_flight_opens: 0,
            slots: BTreeMap::new(),
        }
    }
}

impl<C: TunnelClient, S: TunnelStream> StreamRegistry<C, S> {
    pub(crate) fn begin_open(&mut self) -> Result<u64, BridgeError> {
        if self.in_flight_opens >= MAX_IN_FLIGHT_STREAM_OPENS {
            return Err(BridgeError::not_dispatched(
                "DAEMON_UNAVAILABLE",
                "mobile stream open capacity reached",
            ));
        }
        self.in_flight_opens += 1;
        Ok(self.suspend_epoch)
    }

    pub(crate) fn finish_open(&mut self) {
        self.in_flight_opens = self.in_flight_opens.saturating_sub(1);
    }

    pub(crate) fn insert_single(
        &mut self,
        expected_epoch: u64,
        stream: MobileEventStream<C, S>,
    ) -> Result<String, MobileEventStream<C, S>> {
        if self.suspend_epoch != expected_epoch {
            return Err(stream);
        }
        let prior = std::mem::take(&mut self.slots);
        for (_id, slot) in prior {
            slot.cancel();
        }
        self.next_id += 1;
        let id = format!("ms_{}", self.next_id);
        let slot = Arc::new(StreamSlot {
            cancelled: Arc::new(AtomicBool::new(false)),
            stream: Mutex::new(Some(stream)),
        });
        self.slots.insert(id.clone(), slot);
        Ok(id)
    }

    pub(crate) fn get(&self, stream_id: &str) -> Option<Arc<StreamSlot<C, S>>> {
        self.slots.get(stream_id).cloned()
    }

    pub(crate) fn remove(&mut self, stream_id: &str) -> Option<Arc<StreamSlot<C, S>>> {
        self.slots.remove(stream_id)
    }

    pub(crate) fn cancel(&mut self, stream_id: &str) {
        if let Some(slot) = self.slots.remove(stream_id) {
            slot.cancel();
        }
    }

    pub(crate) fn cancel_all(&mut self) {
        self.suspend_epoch = self.suspend_epoch.wrapping_add(1);
        let drained = std::mem::take(&mut self.slots);
        for (_id, slot) in drained {
            slot.cancel();
        }
    }

    pub(crate) fn active_count(&self) -> usize {
        self.slots.len()
    }
}

struct InFlightOpenGuard<C: TunnelClient, S: TunnelStream> {
    registry: Arc<Mutex<StreamRegistry<C, S>>>,
}

impl<C: TunnelClient, S: TunnelStream> Drop for InFlightOpenGuard<C, S> {
    fn drop(&mut self) {
        self.registry
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .finish_open();
    }
}

impl<T: TunnelTransport + Clone, V: SecretVault, B: StoreBackend> MobileController<T, V, B> {
    pub fn stream_open(
        &self,
        target_host: &str,
        generation: &str,
        method: &str,
        params: Value,
    ) -> Result<String, BridgeError> {
        let (intro, bearer, master, owner_scope, catalog_digest, daemon_gen, bridge_gen) = {
            let mut guard = self.lock_state();
            let (session, bridge_gen) = match &guard.phase {
                RuntimePhase::Connected {
                    session,
                    generation: active_gen,
                    ..
                } if session.target_host() == target_host && active_gen == generation => {
                    (session, guard.bridge_generation)
                }
                _ => {
                    return Err(BridgeError::not_dispatched(
                        "BACKEND_CONNECTION_RETIRED",
                        "backend connection was retired; obtain the current connection",
                    ))
                }
            };
            let desc = session.descriptor().ok_or_else(|| {
                BridgeError::not_dispatched(
                    "BACKEND_CONNECTION_RETIRED",
                    "active session descriptor missing",
                )
            })?;
            if !desc.supports_server_stream() {
                return Err(BridgeError::not_dispatched(
                    "METHOD_NOT_FOUND",
                    "target daemon did not negotiate server-stream capability",
                ));
            }
            let Some(meta) = desc.method(method) else {
                return Err(BridgeError::not_dispatched(
                    "METHOD_NOT_FOUND",
                    format!("method {method} is not in the negotiated mobile catalog"),
                ));
            };
            if meta.mutates || !meta.is_server_stream() {
                return Err(BridgeError::not_dispatched(
                    "INVALID_ARGUMENT",
                    format!("method {method} does not support server-stream"),
                ));
            }
            if !desc.is_streamable(method) {
                return Err(BridgeError::not_dispatched(
                    "METHOD_NOT_CALLABLE",
                    format!("method {method} is currently not ready"),
                ));
            }
            let owner_scope = desc.owner_scope().to_string();
            let catalog_digest = desc.catalog_digest().to_string();
            let daemon_gen = desc.generation();
            let (intro, bearer) = if self.config.single_host {
                let bearer = self.session_bearer(&mut guard, target_host)?;
                let intro = load_full_intro(&guard.hosts, &self.vault, target_host)?;
                (intro, bearer)
            } else {
                let intro = load_full_intro(&guard.hosts, &self.vault, target_host)?;
                let bearer = self.session_bearer(&mut guard, target_host)?;
                (intro, bearer)
            };
            let master = self
                .vault
                .get_or_create_master_key()
                .map_err(|err| BridgeError::not_dispatched("VAULT_ERROR", err.to_string()))?;
            (
                intro,
                bearer,
                master,
                owner_scope,
                catalog_digest,
                daemon_gen,
                bridge_gen,
            )
        };

        let open_epoch = self.lock_streams().begin_open()?;
        let _in_flight = InFlightOpenGuard {
            registry: Arc::clone(&self.streams),
        };

        let mut event_stream = match open_event_stream(
            &self.transport,
            &intro,
            &master,
            &bearer,
            self.config.session_timeouts,
            method,
            params,
            Some(&owner_scope),
            Some(&catalog_digest),
            Some(daemon_gen),
        ) {
            Ok(stream) => stream,
            Err(err) => {
                let mapped = map_client_error(err);
                if mapped.revoked {
                    let mut guard = self.lock_state();
                    let still_same = matches!(
                        &guard.phase,
                        RuntimePhase::Connected { session, generation: active_gen, .. }
                            if session.target_host() == target_host && active_gen == generation
                    );
                    if still_same {
                        self.purge_revoked_host_locked(&mut guard, target_host, mapped.clone())?;
                    } else if self.config.single_host {
                        return Err(BridgeError::not_dispatched(
                            "BACKEND_CONNECTION_RETIRED",
                            "backend connection changed while opening stream",
                        ));
                    }
                }
                return Err(mapped);
            }
        };

        let mut guard = self.lock_state();
        let still_current = guard.bridge_generation == bridge_gen
            && matches!(
                &guard.phase,
                RuntimePhase::Connected { session, generation: active_gen, .. }
                    if session.target_host() == target_host && active_gen == generation
            );
        if !still_current {
            drop(guard);
            event_stream.close();
            return Err(BridgeError::not_dispatched(
                "BACKEND_CONNECTION_RETIRED",
                "backend connection changed while opening stream",
            ));
        }
        if self.config.single_host {
            if let Err(error) = self.session_bearer(&mut guard, target_host) {
                drop(guard);
                event_stream.close();
                return Err(error);
            }
        }
        let mut streams = self.lock_streams();
        match streams.insert_single(open_epoch, event_stream) {
            Ok(id) => Ok(id),
            Err(mut cancelled_stream) => {
                drop(streams);
                drop(guard);
                cancelled_stream.close();
                Err(BridgeError::not_dispatched(
                    "STREAM_CANCELLED",
                    "stream was cancelled before open completed",
                ))
            }
        }
    }

    pub fn stream_read(&self, stream_id: &str) -> Result<Option<Vec<u8>>, BridgeError> {
        let Some(slot) = self.lock_streams().get(stream_id) else {
            return Ok(None);
        };
        let mut stream_guard = slot
            .stream
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let Some(active) = stream_guard.as_mut() else {
            drop(stream_guard);
            self.lock_streams().remove(stream_id);
            return Ok(None);
        };
        let deadline = Instant::now() + Duration::from_millis(DEFAULT_STREAM_READ_TIMEOUT_MS);
        let mut buf = vec![0u8; STREAM_CHUNK_BYTES];
        loop {
            if slot.cancelled.load(Ordering::Acquire) {
                if let Some(mut closing) = stream_guard.take() {
                    closing.close();
                }
                drop(stream_guard);
                self.lock_streams().remove(stream_id);
                return Ok(None);
            }
            let now = Instant::now();
            if now >= deadline {
                if let Some(mut closing) = stream_guard.take() {
                    closing.close();
                }
                drop(stream_guard);
                self.lock_streams().remove(stream_id);
                return Ok(None);
            }
            let remaining = u64::try_from(deadline.saturating_duration_since(now).as_millis())
                .unwrap_or(u64::MAX)
                .max(1);
            let slice_ms = remaining.min(STREAM_READ_SLICE_MS);
            match active.read_chunk(&mut buf, slice_ms) {
                Ok(0) => {
                    if let Some(mut closing) = stream_guard.take() {
                        closing.close();
                    }
                    drop(stream_guard);
                    self.lock_streams().remove(stream_id);
                    return Ok(None);
                }
                Ok(n) => {
                    if slot.cancelled.load(Ordering::Acquire) {
                        if let Some(mut closing) = stream_guard.take() {
                            closing.close();
                        }
                        drop(stream_guard);
                        self.lock_streams().remove(stream_id);
                        return Ok(None);
                    }
                    buf.truncate(n);
                    return Ok(Some(buf));
                }
                Err(ClientError::Transport(TransportError::Timeout)) => continue,
                Err(_) => {
                    if let Some(mut closing) = stream_guard.take() {
                        closing.close();
                    }
                    drop(stream_guard);
                    self.lock_streams().remove(stream_id);
                    return Ok(None);
                }
            }
        }
    }

    pub fn stream_close(&self, stream_id: &str) {
        self.lock_streams().cancel(stream_id);
    }

    pub fn suspend(&self) {
        self.lock_streams().cancel_all();
    }

    pub fn active_stream_count(&self) -> usize {
        self.lock_streams().active_count()
    }
}
