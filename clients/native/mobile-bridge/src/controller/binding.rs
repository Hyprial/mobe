//! The single-host controller keeps one opaque draft scope across short reconnects.
//! Only the random scope reaches the page. The comparison digest stays in memory.

use super::{transition_to_disconnected, ControllerState, MobileController};
use crate::types::{map_client_error, BridgeError};
use crate::vault::SecretVault;
use mobe_client_core::{
    generate_request_id, secret_hash_hex, SharedTunnelTransport, StoreBackend, TunnelTransport,
};
use std::collections::BTreeMap;

struct VerifiedScope {
    owner: String,
    value: String,
}

struct Binding {
    fingerprint: String,
    verified: Option<VerifiedScope>,
}

#[derive(Default)]
pub(super) struct BindingScopes(BTreeMap<String, Binding>);

impl BindingScopes {
    pub(super) fn prepare(&mut self, host: &str, bearer: &str) {
        let fingerprint = secret_hash_hex(bearer);
        if self
            .0
            .get(host)
            .is_none_or(|old| old.fingerprint != fingerprint)
        {
            self.0.insert(
                host.to_owned(),
                Binding {
                    fingerprint,
                    verified: None,
                },
            );
        }
    }

    pub(super) fn confirm(&mut self, host: &str, owner: &str) -> Result<(), BridgeError> {
        let binding = self.0.get_mut(host).ok_or_else(|| {
            BridgeError::not_dispatched("PAIRING_REQUIRED", "target host is not paired")
        })?;
        if binding
            .verified
            .as_ref()
            .is_none_or(|scope| scope.owner != owner)
        {
            binding.verified = Some(VerifiedScope {
                owner: owner.to_owned(),
                value: generate_request_id('b').map_err(map_client_error)?,
            });
        }
        Ok(())
    }

    pub(super) fn scope(&self, host: &str, owner: &str) -> Option<String> {
        let scope = self.0.get(host)?.verified.as_ref()?;
        (scope.owner == owner).then(|| scope.value.clone())
    }

    fn matches(&self, host: &str, bearer: &str) -> bool {
        self.0
            .get(host)
            .is_some_and(|binding| binding.fingerprint == secret_hash_hex(bearer))
    }

    pub(super) fn forget(&mut self, host: &str) {
        self.0.remove(host);
    }
}

impl<T: TunnelTransport + Clone, V: SecretVault, B: StoreBackend> MobileController<T, V, B> {
    pub(super) fn session_bearer(
        &self,
        guard: &mut ControllerState<SharedTunnelTransport<T>, B>,
        target_host: &str,
    ) -> Result<String, BridgeError> {
        let error = match self.vault.load_bearer(target_host) {
            Ok(Some(bearer)) if guard.bindings.matches(target_host, &bearer) => {
                return Ok(bearer);
            }
            Err(err) => {
                let error = BridgeError::not_dispatched("VAULT_ERROR", err.to_string());
                if !self.config.single_host {
                    return Err(error);
                }
                error
            }
            _ => BridgeError::not_dispatched("PAIRING_REQUIRED", "target host is not paired"),
        };
        guard.bindings.forget(target_host);
        transition_to_disconnected(guard, target_host, error.clone());
        Err(error)
    }
}
