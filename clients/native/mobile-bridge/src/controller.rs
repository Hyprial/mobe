//! Multi-host mobile bridge controller and narrow 8-command state machine.
//!
//! Decisions (W4b `feat/tauri-mobile-shell`, 2026-12-07):
//! - Maintains one active PC connection at a time; switching hosts closes the
//!   previous `MobileSession` and advances a monotonic bridge generation before
//!   dialing the new target so stale in-flight UI calls are rejected with
//!   `BACKEND_CONNECTION_RETIRED` and never cross-contaminate views.
//! - `known-hosts.json` stores only non-secret metadata (`targetHost`, `label`,
//!   `serverPublic`, `port`, `paired`, `lastConnectedMs`). Secret Tailcat
//!   `address` values (embedding PSK), `bearer` tokens, and the installation
//!   master key reside exclusively in `SecretVault`.
//! - Disconnecting or switching hosts never invokes `auth.logout` on any PC.
//! - Revocation (`CALLER_NOT_AUTHORIZED`) immediately tears down the active
//!   session, purges the revoked bearer from `SecretVault`, advances the bridge
//!   generation, and transitions back to `unpaired`.
//! - (#1373, 2026-12-20) The controller wraps its transport in
//!   `SharedTunnelTransport`, so pairing, the RPC session, its reconnects and the
//!   `daemon.subscribe` event stream all dial over one live Tailcat client per
//!   target. Two live clients with the same key displace each other at the server.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::{Arc, Mutex};

use mobe_client_core::{
    parse_intro_carrier, poll_pair_status, submit_pair_request, AtomicJsonStore, ClientError,
    CursorKey, CursorStore, DispatchState, MobileSession, PairStatusOutcome, PairingCarrier,
    PairingTimeouts, SessionTimeouts, SharedTunnelClient, SharedTunnelTransport, StoreBackend,
    TunnelClient, TunnelTransport, WriteLedger,
};
use serde_json::Value;

use crate::types::{
    build_public_descriptor, load_full_intro, load_known_hosts, map_client_error, non_empty_str,
    now_unix_ms, reconcile_summary, resolve_pairing_input, save_known_hosts, BridgeError,
    HostSummary, KnownHostRecord, PublicDescriptor, ReconcileSummary, ShellState, SkewNotice,
    VersionMismatchInfo,
};
use crate::vault::SecretVault;

const KNOWN_HOSTS_FILE: &str = "known-hosts.json";
const WRITE_LEDGER_FILE: &str = "write-ledger.json";
const HISTORY_CURSORS_FILE: &str = "history-cursors.json";

mod binding;
mod streams;
#[cfg(test)]
mod tests;
mod writes;

use self::streams::StreamRegistry;

/// Native shell policy and timeouts, never supplied by the page.
#[derive(Debug, Clone, Copy, Default)]
pub struct MobileControllerConfig {
    /// The Mac remote window has one host slot. Phones retain their host list.
    pub single_host: bool,
    pub pairing_timeouts: PairingTimeouts,
    pub session_timeouts: SessionTimeouts,
}

struct PendingPairingState {
    pairing: PairingCarrier,
    installation_name: String,
    expires_at_ms: i64,
    daemon_version: String,
}

enum RuntimePhase<T: TunnelTransport> {
    Unpaired {
        notice: Option<String>,
        last_error: Option<BridgeError>,
    },
    PairingPending(PendingPairingState),
    Connected {
        session: Box<MobileSession<T>>,
        generation: String,
        descriptor: PublicDescriptor,
        skew_notice: Option<SkewNotice>,
        last_reconcile: Option<ReconcileSummary>,
    },
    Disconnected {
        target_host: Option<String>,
        error: BridgeError,
        version_mismatch: Option<VersionMismatchInfo>,
    },
}

struct ControllerState<T: TunnelTransport, B: StoreBackend> {
    hosts_store: B,
    hosts: BTreeMap<String, KnownHostRecord>,
    ledger: WriteLedger<B>,
    cursors: CursorStore<B>,
    bridge_generation: u64,
    bindings: binding::BindingScopes,
    phase: RuntimePhase<T>,
    streams: Arc<Mutex<StreamRegistry<T::Client, <T::Client as TunnelClient>::Stream>>>,
}

/// Thread-safe mobile bridge controller exposing the 8 narrow shell commands.
pub struct MobileController<T: TunnelTransport + Clone, V: SecretVault, B: StoreBackend> {
    transport: SharedTunnelTransport<T>,
    vault: V,
    config: MobileControllerConfig,
    state: Mutex<ControllerState<SharedTunnelTransport<T>, B>>,
    streams: Arc<Mutex<SharedStreamRegistry<T>>>,
}

type SharedStreamRegistry<T> = StreamRegistry<
    SharedTunnelClient<<T as TunnelTransport>::Client>,
    <<T as TunnelTransport>::Client as TunnelClient>::Stream,
>;

impl<T: TunnelTransport + Clone, V: SecretVault> MobileController<T, V, AtomicJsonStore> {
    /// Open or initialize durable controller stores inside `app_data_dir`.
    pub fn open_in_dir(
        transport: T,
        vault: V,
        app_data_dir: &Path,
        config: MobileControllerConfig,
    ) -> Result<Self, BridgeError> {
        let hosts_store = AtomicJsonStore::new(app_data_dir.join(KNOWN_HOSTS_FILE));
        let ledger_store = AtomicJsonStore::new(app_data_dir.join(WRITE_LEDGER_FILE));
        let cursor_store = AtomicJsonStore::new(app_data_dir.join(HISTORY_CURSORS_FILE));
        Self::open_with_backends(
            transport,
            vault,
            hosts_store,
            ledger_store,
            cursor_store,
            config,
        )
    }
}

impl<T: TunnelTransport + Clone, V: SecretVault, B: StoreBackend> MobileController<T, V, B> {
    /// Construct a controller backed by explicit `StoreBackend` implementations.
    pub fn open_with_backends(
        transport: T,
        vault: V,
        hosts_store: B,
        ledger_store: B,
        cursor_store: B,
        config: MobileControllerConfig,
    ) -> Result<Self, BridgeError> {
        let hosts = load_known_hosts(&hosts_store)?;
        if config.single_host
            && (hosts.len() > 1 || hosts.iter().any(|(id, host)| id != &host.target_host))
        {
            return Err(BridgeError::not_dispatched(
                "STORE_CORRUPTED",
                "远程电脑记录不一致，无法确定连接目标。",
            ));
        }
        let ledger = WriteLedger::open(ledger_store).map_err(map_client_error)?;
        let cursors = CursorStore::open(cursor_store).map_err(map_client_error)?;
        let streams = Arc::new(Mutex::new(StreamRegistry::default()));
        Ok(Self {
            transport: SharedTunnelTransport::new(transport),
            vault,
            config,
            state: Mutex::new(ControllerState {
                hosts_store,
                hosts,
                ledger,
                cursors,
                bridge_generation: 0,
                bindings: binding::BindingScopes::default(),
                phase: RuntimePhase::Unpaired {
                    notice: None,
                    last_error: None,
                },
                streams: Arc::clone(&streams),
            }),
            streams,
        })
    }

    /// Return the current public non-secret shell state snapshot.
    pub fn shell_state(&self) -> ShellState {
        let guard = self.lock_state();
        snapshot_state(&guard)
    }

    /// Validate a `mobe-mobile-intro` JSON payload, store its secret Tailcat
    /// `address` in `SecretVault`, and persist non-secret host metadata.
    pub fn import_intro(
        &self,
        raw_intro_json: &str,
        label: Option<&str>,
    ) -> Result<ShellState, BridgeError> {
        let intro = parse_intro_carrier(raw_intro_json).map_err(map_client_error)?;
        // Reserve the single host slot before writing any secret, including on concurrent imports.
        let mut guard = self.lock_state();
        if self.config.single_host
            && guard.hosts.values().any(|host| {
                host.target_host != intro.target_host || host.server_public != intro.server_public
            })
        {
            return Err(BridgeError::not_dispatched(
                "REMOTE_HOST_CONFLICT",
                "这台 Mac 已记录另一台远程电脑，请核对配对链接。",
            ));
        }
        self.vault
            .store_intro_address(&intro.target_host, &intro.address)
            .map_err(|err| BridgeError::not_dispatched("VAULT_ERROR", err.to_string()))?;
        let existing_paired = guard
            .hosts
            .get(&intro.target_host)
            .is_some_and(|record| record.paired);
        let existing_last_ms = guard
            .hosts
            .get(&intro.target_host)
            .and_then(|record| record.last_connected_ms);
        let display_label = label
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .or_else(|| {
                guard
                    .hosts
                    .get(&intro.target_host)
                    .map(|record| record.label.clone())
            })
            .unwrap_or_else(|| intro.target_host.clone());
        guard.hosts.insert(
            intro.target_host.clone(),
            KnownHostRecord {
                target_host: intro.target_host,
                label: display_label,
                server_public: intro.server_public,
                port: intro.port,
                paired: existing_paired,
                last_connected_ms: existing_last_ms,
            },
        );
        save_known_hosts(&guard.hosts_store, &guard.hosts)?;
        Ok(snapshot_state(&guard))
    }

    /// Submit a pairing request using an 8-digit short code or full
    /// `mobe-mobile-pairing` JSON carrier. Missing local intro fails locally
    /// with `INTRO_REQUIRED` and zero network requests.
    pub fn start_pairing(
        &self,
        target_host_or_none: Option<&str>,
        secret_or_short_code: &str,
        installation_name: &str,
    ) -> Result<ShellState, BridgeError> {
        let mut guard = self.lock_state();
        let pairing = resolve_pairing_input(
            target_host_or_none,
            secret_or_short_code,
            &guard.hosts,
            now_unix_ms(),
        )?;
        let intro = load_full_intro(&guard.hosts, &self.vault, &pairing.target_host)?;
        let master = self
            .vault
            .get_or_create_master_key()
            .map_err(|err| BridgeError::not_dispatched("VAULT_ERROR", err.to_string()))?;

        let pending = submit_pair_request(
            &self.transport,
            &[intro],
            &master,
            &pairing,
            installation_name,
            self.config.pairing_timeouts,
        )
        .map_err(|err| {
            let mapped = map_client_error(err);
            if let Some(vm) = mapped.version_mismatch.as_deref().cloned() {
                guard.phase = RuntimePhase::Disconnected {
                    target_host: Some(pairing.target_host.clone()),
                    error: mapped.clone(),
                    version_mismatch: Some(vm),
                };
            }
            mapped
        })?;

        teardown_active_session(&mut guard);
        guard.phase = RuntimePhase::PairingPending(PendingPairingState {
            pairing,
            installation_name: installation_name.trim().to_string(),
            expires_at_ms: pending.expires_at_ms,
            daemon_version: pending.daemon_version,
        });
        Ok(snapshot_state(&guard))
    }

    /// Poll pairing confirmation; on confirmation persists the one-time bearer
    /// in `SecretVault`, executes `Hello` + write reconciliation, and connects.
    pub fn poll_pairing(&self) -> Result<ShellState, BridgeError> {
        let mut guard = self.lock_state();
        let (pairing, installation_name) = match &guard.phase {
            RuntimePhase::PairingPending(pending) => {
                (pending.pairing.clone(), pending.installation_name.clone())
            }
            _ => {
                return Err(BridgeError::not_dispatched(
                    "INVALID_ARGUMENT",
                    "no pending pairing request",
                ))
            }
        };
        let intro = load_full_intro(&guard.hosts, &self.vault, &pairing.target_host)?;
        let master = self
            .vault
            .get_or_create_master_key()
            .map_err(|err| BridgeError::not_dispatched("VAULT_ERROR", err.to_string()))?;

        let outcome = poll_pair_status(
            &self.transport,
            &[intro],
            &master,
            &pairing,
            self.config.pairing_timeouts,
        )
        .map_err(|err| {
            let mapped = map_client_error(err);
            if matches!(
                mapped.code.as_str(),
                "PREVIEW_EXPIRED" | "CALLER_NOT_AUTHORIZED"
            ) {
                guard.phase = RuntimePhase::Unpaired {
                    notice: Some(mapped.message.clone()),
                    last_error: Some(mapped.clone()),
                };
            }
            mapped
        })?;

        match outcome {
            PairStatusOutcome::Pending {
                expires_at_ms,
                daemon_version,
                ..
            } => {
                guard.phase = RuntimePhase::PairingPending(PendingPairingState {
                    pairing,
                    installation_name,
                    expires_at_ms,
                    daemon_version,
                });
                Ok(snapshot_state(&guard))
            }
            PairStatusOutcome::Confirmed { bearer, .. } => {
                guard.bindings.forget(&pairing.target_host);
                self.vault
                    .store_bearer(&pairing.target_host, &bearer)
                    .map_err(|err| BridgeError::not_dispatched("VAULT_ERROR", err.to_string()))?;
                if let Some(host) = guard.hosts.get_mut(&pairing.target_host) {
                    host.paired = true;
                }
                save_known_hosts(&guard.hosts_store, &guard.hosts)?;
                self.connect_host_locked(&mut guard, &pairing.target_host)
            }
        }
    }

    /// Connect to a paired target host, completing `Hello` handshake and
    /// host-scoped `message.send.key_lookup` reconciliation.
    pub fn connect_host(&self, target_host: &str) -> Result<ShellState, BridgeError> {
        let mut guard = self.lock_state();
        self.connect_host_locked(&mut guard, target_host)
    }

    /// Switch active PC to `target_host`, immediately retiring the previous
    /// session and generation without calling `auth.logout`.
    pub fn switch_host(&self, target_host: &str) -> Result<ShellState, BridgeError> {
        let mut guard = self.lock_state();
        self.connect_host_locked(&mut guard, target_host)
    }

    /// Disconnect the mobile tunnel without touching PC `auth.logout`.
    pub fn disconnect_host(&self) -> Result<ShellState, BridgeError> {
        let mut guard = self.lock_state();
        let previous_host = active_target_host(&guard.phase).map(str::to_string);
        teardown_active_session(&mut guard);
        guard.phase = RuntimePhase::Disconnected {
            target_host: previous_host,
            error: BridgeError::not_dispatched("DISCONNECTED", "已断开与目标电脑的连接。"),
            version_mismatch: None,
        };
        Ok(snapshot_state(&guard))
    }

    /// Invoke a single whitelisted daemon method pinned to `(target_host, generation)`.
    pub fn invoke(
        &self,
        target_host: &str,
        generation: &str,
        method: &str,
        params: Value,
    ) -> Result<Value, BridgeError> {
        let mut guard = self.lock_state();
        let is_current = match &guard.phase {
            RuntimePhase::Connected {
                session,
                generation: active_gen,
                ..
            } => session.target_host() == target_host && active_gen == generation,
            _ => false,
        };
        if !is_current {
            return Err(BridgeError::not_dispatched(
                "BACKEND_CONNECTION_RETIRED",
                "backend connection was retired; obtain the current connection",
            ));
        }

        let (mutates, owner_scope, daemon_generation) = {
            let missing_desc = matches!(
                &guard.phase,
                RuntimePhase::Connected { session, .. } if session.descriptor().is_none()
            );
            if missing_desc {
                let retired = BridgeError::not_dispatched(
                    "BACKEND_CONNECTION_RETIRED",
                    "active session descriptor missing",
                );
                transition_to_disconnected(&mut guard, target_host, retired.clone());
                return Err(retired);
            }
            match &guard.phase {
                RuntimePhase::Connected { session, .. } => {
                    let desc = session.descriptor().expect("checked descriptor present");
                    let meta = desc.method(method).ok_or_else(|| {
                        BridgeError::not_dispatched(
                            "METHOD_NOT_FOUND",
                            format!("method {method} is not in the mobile whitelist"),
                        )
                    })?;
                    if !meta.is_unary() {
                        return Err(BridgeError::not_dispatched(
                            "INVALID_ARGUMENT",
                            format!("method {method} requires dedicated stream command"),
                        ));
                    }
                    (
                        meta.mutates,
                        desc.owner_scope().to_string(),
                        desc.generation(),
                    )
                }
                _ => unreachable!(),
            }
        };

        let now_ms = now_unix_ms();
        let result = if mutates {
            writes::invoke_write_locked(&mut guard, method, params, now_ms)
        } else {
            invoke_read_locked(
                &mut guard,
                method,
                params,
                &owner_scope,
                target_host,
                daemon_generation,
                now_ms,
            )
        };

        match result {
            Ok(value) => {
                self.sync_after_success_locked(&mut guard, target_host, daemon_generation, now_ms)?;
                Ok(value)
            }
            Err(err) => {
                if err.revoked {
                    self.purge_revoked_host_locked(&mut guard, target_host, err.clone())?;
                } else if session_is_disconnected(&guard.phase) {
                    transition_to_disconnected(&mut guard, target_host, err.clone());
                } else {
                    self.sync_post_call_session_locked(
                        &mut guard,
                        target_host,
                        daemon_generation,
                        now_ms,
                        err.code == "VERSION_MISMATCH",
                    )?;
                }
                Err(err)
            }
        }
    }

    fn sync_after_success_locked(
        &self,
        guard: &mut ControllerState<SharedTunnelTransport<T>, B>,
        target_host: &str,
        daemon_generation: u64,
        now_ms: i64,
    ) -> Result<(), BridgeError> {
        if session_is_disconnected(&guard.phase) {
            transition_to_disconnected(
                guard,
                target_host,
                BridgeError::not_dispatched("HOST_BRIDGE_TRANSPORT_ERROR", "active session closed"),
            );
            return Ok(());
        }
        self.sync_post_call_session_locked(guard, target_host, daemon_generation, now_ms, false)
    }

    fn connect_host_locked(
        &self,
        guard: &mut ControllerState<SharedTunnelTransport<T>, B>,
        target_host: &str,
    ) -> Result<ShellState, BridgeError> {
        if self.config.single_host && !guard.hosts.contains_key(target_host) {
            return Err(BridgeError::not_dispatched(
                "INTRO_REQUIRED",
                "请先导入目标电脑的配对链接。",
            ));
        }
        teardown_active_session(guard);
        reset_phase_after_teardown(
            guard,
            Some(target_host.to_string()),
            BridgeError::not_dispatched("DISCONNECTED", "正在重新连接到目标电脑。"),
        );
        let intro = match load_full_intro(&guard.hosts, &self.vault, target_host) {
            Ok(intro) => intro,
            Err(err) => {
                reset_phase_after_teardown(guard, Some(target_host.to_string()), err.clone());
                return Err(err);
            }
        };
        let bearer = match self.vault.load_bearer(target_host) {
            Ok(Some(bearer)) => bearer,
            Ok(None) => {
                guard.bindings.forget(target_host);
                guard.phase = RuntimePhase::Unpaired {
                    notice: Some("该目标电脑尚未完成配对，请重新配对。".into()),
                    last_error: None,
                };
                return Err(BridgeError::not_dispatched(
                    "PAIRING_REQUIRED",
                    "target host is not paired",
                ));
            }
            Err(err) => {
                let mapped = BridgeError::not_dispatched("VAULT_ERROR", err.to_string());
                reset_phase_after_teardown(guard, Some(target_host.to_string()), mapped.clone());
                return Err(mapped);
            }
        };
        let master = match self.vault.get_or_create_master_key() {
            Ok(master) => master,
            Err(err) => {
                let mapped = BridgeError::not_dispatched("VAULT_ERROR", err.to_string());
                reset_phase_after_teardown(guard, Some(target_host.to_string()), mapped.clone());
                return Err(mapped);
            }
        };

        guard.bindings.prepare(target_host, &bearer);
        let mut session = MobileSession::new(
            self.transport.clone(),
            intro,
            master,
            bearer,
            self.config.session_timeouts,
        );
        let connect_result = session.connect().cloned();
        let validated = match connect_result {
            Ok(desc) => desc,
            Err(err) => {
                let mapped = map_client_error(err);
                if mapped.revoked {
                    self.purge_revoked_host_locked(guard, target_host, mapped.clone())?;
                } else {
                    guard.phase = RuntimePhase::Disconnected {
                        target_host: Some(target_host.to_string()),
                        error: mapped.clone(),
                        version_mismatch: mapped.version_mismatch.as_deref().cloned(),
                    };
                }
                return Err(mapped);
            }
        };

        let now_ms = now_unix_ms();
        let reconcile = match session.reconcile_unknown_writes(&mut guard.ledger, now_ms) {
            Ok(report) => Some(reconcile_summary(&report)),
            Err(err) => {
                let mapped = map_client_error(err);
                if mapped.revoked {
                    session.disconnect();
                    self.purge_revoked_host_locked(guard, target_host, mapped.clone())?;
                    return Err(mapped);
                }
                if session.descriptor().is_none() {
                    guard.phase = RuntimePhase::Disconnected {
                        target_host: Some(target_host.to_string()),
                        version_mismatch: mapped.version_mismatch.as_deref().cloned(),
                        error: mapped.clone(),
                    };
                    return Err(mapped);
                }
                None
            }
        };

        if self.config.single_host {
            self.session_bearer(guard, target_host)?;
        }
        guard.bridge_generation += 1;
        let active_descriptor = session.descriptor().unwrap_or(&validated);
        let generation = format!(
            "{}:{}",
            guard.bridge_generation,
            active_descriptor.generation()
        );
        let (public_desc, skew_notice) = build_public_descriptor(active_descriptor, &generation);
        guard
            .bindings
            .confirm(target_host, &public_desc.owner_scope)?;

        if let Some(host) = guard.hosts.get_mut(target_host) {
            host.paired = true;
            host.last_connected_ms = Some(now_ms);
        }
        save_known_hosts(&guard.hosts_store, &guard.hosts)?;

        guard.phase = RuntimePhase::Connected {
            session: Box::new(session),
            generation,
            descriptor: public_desc,
            skew_notice,
            last_reconcile: reconcile,
        };
        Ok(snapshot_state(guard))
    }

    fn purge_revoked_host_locked(
        &self,
        guard: &mut ControllerState<SharedTunnelTransport<T>, B>,
        target_host: &str,
        error: BridgeError,
    ) -> Result<(), BridgeError> {
        let delete_bearer = match self.session_bearer(guard, target_host) {
            Ok(_) => true,
            Err(err) if !self.config.single_host && err.code == "VAULT_ERROR" => false,
            Err(err) => return Err(err),
        };
        guard.bindings.forget(target_host);
        teardown_active_session(guard);
        if delete_bearer {
            let _ = self.vault.delete_bearer(target_host);
        }
        if let Some(host) = guard.hosts.get_mut(target_host) {
            host.paired = false;
        }
        guard.phase = RuntimePhase::Unpaired {
            notice: Some("目标电脑已撤销当前设备的访问授权，请重新配对。".into()),
            last_error: Some(error),
        };
        save_known_hosts(&guard.hosts_store, &guard.hosts)
    }

    fn sync_post_call_session_locked(
        &self,
        guard: &mut ControllerState<SharedTunnelTransport<T>, B>,
        target_host: &str,
        prev_daemon_generation: u64,
        now_ms: i64,
        force_refresh: bool,
    ) -> Result<(), BridgeError> {
        let gen_changed = match &guard.phase {
            RuntimePhase::Connected { session, .. } => session
                .descriptor()
                .is_some_and(|desc| desc.generation() != prev_daemon_generation),
            _ => false,
        };
        if gen_changed {
            let reconcile_res = match &mut guard.phase {
                RuntimePhase::Connected { session, .. } => {
                    Some(session.reconcile_unknown_writes(&mut guard.ledger, now_ms))
                }
                _ => None,
            };
            match reconcile_res {
                Some(Ok(report)) => {
                    if let RuntimePhase::Connected { last_reconcile, .. } = &mut guard.phase {
                        *last_reconcile = Some(reconcile_summary(&report));
                    }
                }
                Some(Err(err)) => {
                    let mapped = map_client_error(err);
                    if mapped.revoked {
                        self.purge_revoked_host_locked(guard, target_host, mapped)?;
                        return Ok(());
                    }
                    if session_is_disconnected(&guard.phase) {
                        transition_to_disconnected(guard, target_host, mapped);
                        return Ok(());
                    }
                }
                None => {}
            }
        }
        let next_bridge_gen = if gen_changed {
            guard.bridge_generation += 1;
            Some(guard.bridge_generation)
        } else {
            None
        };
        if let RuntimePhase::Connected {
            session,
            generation,
            descriptor,
            skew_notice,
            ..
        } = &mut guard.phase
        {
            if let Some(validated) = session.descriptor() {
                let changed = force_refresh
                    || gen_changed
                    || validated.catalog_digest() != descriptor.catalog_digest;
                if changed {
                    if let Some(bg) = next_bridge_gen {
                        *generation = format!("{bg}:{}", validated.generation());
                    }
                    let (next_desc, next_skew) = build_public_descriptor(validated, generation);
                    *descriptor = next_desc;
                    *skew_notice = next_skew;
                }
            }
        }
        Ok(())
    }

    fn lock_state(
        &self,
    ) -> std::sync::MutexGuard<'_, ControllerState<SharedTunnelTransport<T>, B>> {
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn lock_streams(&self) -> std::sync::MutexGuard<'_, SharedStreamRegistry<T>> {
        self.streams
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

fn teardown_active_session<T: TunnelTransport, B: StoreBackend>(guard: &mut ControllerState<T, B>) {
    if let RuntimePhase::Connected { session, .. } = &mut guard.phase {
        session.disconnect();
    }
    guard
        .streams
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
        .cancel_all();
    guard.bridge_generation += 1;
}

fn session_is_disconnected<T: TunnelTransport>(phase: &RuntimePhase<T>) -> bool {
    matches!(
        phase,
        RuntimePhase::Connected { session, .. } if session.descriptor().is_none()
    )
}

fn transition_to_disconnected<T: TunnelTransport, B: StoreBackend>(
    guard: &mut ControllerState<T, B>,
    target_host: &str,
    error: BridgeError,
) {
    teardown_active_session(guard);
    guard.phase = RuntimePhase::Disconnected {
        target_host: Some(target_host.to_string()),
        version_mismatch: error.version_mismatch.as_deref().cloned(),
        error,
    };
}

fn reset_phase_after_teardown<T: TunnelTransport, B: StoreBackend>(
    guard: &mut ControllerState<T, B>,
    target_host: Option<String>,
    error: BridgeError,
) {
    if guard.hosts.is_empty() {
        guard.phase = RuntimePhase::Unpaired {
            notice: None,
            last_error: Some(error),
        };
    } else {
        guard.phase = RuntimePhase::Disconnected {
            target_host,
            version_mismatch: error.version_mismatch.as_deref().cloned(),
            error,
        };
    }
}

fn active_target_host<T: TunnelTransport>(phase: &RuntimePhase<T>) -> Option<&str> {
    match phase {
        RuntimePhase::Connected { session, .. } => Some(session.target_host()),
        RuntimePhase::PairingPending(pending) => Some(pending.pairing.target_host.as_str()),
        RuntimePhase::Disconnected { target_host, .. } => target_host.as_deref(),
        RuntimePhase::Unpaired { .. } => None,
    }
}

fn snapshot_state<T: TunnelTransport, B: StoreBackend>(
    guard: &ControllerState<T, B>,
) -> ShellState {
    let active = match &guard.phase {
        RuntimePhase::Connected { session, .. } => Some(session.target_host()),
        _ => None,
    };
    let hosts: Vec<HostSummary> = guard
        .hosts
        .values()
        .map(|record| HostSummary {
            target_host: record.target_host.clone(),
            label: record.label.clone(),
            port: record.port,
            active: active == Some(record.target_host.as_str()),
            paired: record.paired,
            last_connected_ms: record.last_connected_ms,
        })
        .collect();

    match &guard.phase {
        RuntimePhase::Unpaired { notice, last_error } => ShellState::Unpaired {
            hosts,
            notice: notice.clone(),
            last_error: last_error.clone(),
        },
        RuntimePhase::PairingPending(pending) => ShellState::PairingPending {
            target_host: pending.pairing.target_host.clone(),
            installation_name: pending.installation_name.clone(),
            expires_at_ms: pending.expires_at_ms,
            daemon_version: pending.daemon_version.clone(),
            hosts,
        },
        RuntimePhase::Connected {
            session,
            descriptor,
            skew_notice,
            last_reconcile,
            ..
        } => ShellState::Connected {
            target_host: session.target_host().to_string(),
            binding_scope: guard
                .bindings
                .scope(session.target_host(), &descriptor.owner_scope),
            hosts,
            descriptor: descriptor.clone(),
            skew_notice: skew_notice.clone(),
            last_reconcile: last_reconcile.clone(),
        },
        RuntimePhase::Disconnected {
            target_host,
            error,
            version_mismatch,
        } => ShellState::Disconnected {
            target_host: target_host.clone(),
            hosts,
            error: error.clone(),
            version_mismatch: version_mismatch.clone(),
        },
    }
}

fn invoke_read_locked<T: TunnelTransport, B: StoreBackend>(
    guard: &mut ControllerState<T, B>,
    method: &str,
    mut params: Value,
    owner_scope: &str,
    target_host: &str,
    daemon_generation: u64,
    now_ms: i64,
) -> Result<Value, BridgeError> {
    let ControllerState { cursors, phase, .. } = guard;
    let RuntimePhase::Connected { session, .. } = phase else {
        return Err(BridgeError::not_dispatched(
            "BACKEND_CONNECTION_RETIRED",
            "session not connected",
        ));
    };

    if method == "conversations.history" {
        return invoke_history_with_cursor(
            session,
            cursors,
            &mut params,
            owner_scope,
            target_host,
            daemon_generation,
            now_ms,
        );
    }

    session.call_read(method, params).map_err(map_client_error)
}

fn invoke_history_with_cursor<T: TunnelTransport, B: StoreBackend>(
    session: &mut MobileSession<T>,
    cursors: &mut CursorStore<B>,
    params: &mut Value,
    owner_scope: &str,
    target_host: &str,
    daemon_generation: u64,
    now_ms: i64,
) -> Result<Value, BridgeError> {
    let conversation_id = params
        .get("conversationId")
        .and_then(Value::as_str)
        .map(str::to_string);
    let requested_mode = params
        .get("mode")
        .and_then(Value::as_str)
        .map(str::to_string);
    let has_explicit_cursor = params
        .get("cursor")
        .and_then(Value::as_str)
        .is_some_and(|c| !c.is_empty());

    let cursor_key = conversation_id
        .as_ref()
        .map(|conv| CursorKey::history(owner_scope.to_string(), target_host.to_string(), conv));

    let mut effective_mode = requested_mode.clone().unwrap_or_else(|| "tail".into());
    if effective_mode == "after" && !has_explicit_cursor {
        if let Some(saved) = cursor_key
            .as_ref()
            .and_then(|key| cursors.get(key))
            .map(|entry| entry.cursor.clone())
        {
            if let Some(obj) = params.as_object_mut() {
                obj.insert("cursor".into(), Value::String(saved));
            }
        } else {
            effective_mode = "tail".into();
            if let Some(obj) = params.as_object_mut() {
                obj.insert("mode".into(), Value::String("tail".into()));
                obj.remove("cursor");
            }
        }
    }

    let response = match session.call_read("conversations.history", params.clone()) {
        Ok(value) => value,
        Err(ClientError::Wire(ref wire))
            if effective_mode == "after"
                && wire.code == "INVALID_ARGUMENT"
                && wire.dispatch != DispatchState::Unknown =>
        {
            if let Some(key) = cursor_key.as_ref() {
                let _ = cursors.reset(key);
            }
            if let Some(obj) = params.as_object_mut() {
                obj.insert("mode".into(), Value::String("tail".into()));
                obj.remove("cursor");
            }
            effective_mode = "tail".into();
            session
                .call_read("conversations.history", params.clone())
                .map_err(map_client_error)?
        }
        Err(err) => return Err(map_client_error(err)),
    };

    if let Some(key) = cursor_key {
        let next_cursor = response.as_object().and_then(|obj| {
            if effective_mode == "after" {
                non_empty_str(obj, "nextCursor").or_else(|| non_empty_str(obj, "headCursor"))
            } else if effective_mode == "tail" {
                non_empty_str(obj, "headCursor")
            } else {
                None
            }
        });
        if let Some(cursor) = next_cursor {
            let mut empty = Vec::new();
            let _ = cursors.dedup_merge_and_advance(
                key,
                &mut empty,
                Vec::new(),
                Some(cursor),
                daemon_generation,
                now_ms,
            );
        }
    }

    Ok(response)
}
