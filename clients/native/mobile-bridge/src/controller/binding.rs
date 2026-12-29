//! The single-host controller keeps one opaque draft scope across short reconnects.
//! Only the random scope reaches the page. The comparison digest stays in memory.

use super::{transition_to_disconnected, ControllerState, MobileController};
use crate::types::{map_client_error, BridgeError};
use crate::vault::SecretVault;
use mobe_client_core::{
    generate_request_id, secret_hash_hex, SharedTunnelTransport, StoreBackend, TunnelTransport,
};

pub(super) struct Binding {
    pub(super) scope: String,
    fingerprint: String,
}

impl Binding {
    fn matches(&self, bearer: &str) -> bool {
        self.fingerprint == secret_hash_hex(bearer)
    }

    pub(super) fn bind(slot: &mut Option<Self>, bearer: &str) -> Result<(), BridgeError> {
        if !slot.as_ref().is_some_and(|old| old.matches(bearer)) {
            *slot = Some(Self {
                scope: generate_request_id('b').map_err(map_client_error)?,
                fingerprint: secret_hash_hex(bearer),
            });
        }
        Ok(())
    }
}

impl<T: TunnelTransport + Clone, V: SecretVault, B: StoreBackend> MobileController<T, V, B> {
    pub(super) fn session_bearer(
        &self,
        guard: &mut ControllerState<SharedTunnelTransport<T>, B>,
        target_host: &str,
    ) -> Result<String, BridgeError> {
        let error = match self.vault.load_bearer(target_host) {
            Ok(Some(bearer))
                if !self.config.single_host
                    || guard.binding.as_ref().is_some_and(|b| b.matches(&bearer)) =>
            {
                return Ok(bearer);
            }
            Err(err) => BridgeError::not_dispatched("VAULT_ERROR", err.to_string()),
            _ => BridgeError::not_dispatched("PAIRING_REQUIRED", "target host is not paired"),
        };
        if self.config.single_host {
            guard.binding = None;
            transition_to_disconnected(guard, target_host, error.clone());
        }
        Err(error)
    }
}
