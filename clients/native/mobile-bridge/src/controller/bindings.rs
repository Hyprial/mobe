use std::collections::BTreeMap;

use mobe_client_core::generate_request_id;

use crate::types::{map_client_error, BridgeError};

struct Binding {
    owner: String,
    bearer_hash: String,
    scope: String,
}

#[derive(Default)]
pub(super) struct BindingScopes(BTreeMap<String, Binding>);

impl BindingScopes {
    pub(super) fn scope(
        &mut self,
        host: &str,
        owner: &str,
        bearer_hash: String,
    ) -> Result<String, BridgeError> {
        if let Some(binding) = self.0.get(host) {
            if binding.owner == owner && binding.bearer_hash == bearer_hash {
                return Ok(binding.scope.clone());
            }
        }
        let scope = generate_request_id('b').map_err(map_client_error)?;
        self.0.insert(
            host.to_owned(),
            Binding {
                owner: owner.to_owned(),
                bearer_hash,
                scope: scope.clone(),
            },
        );
        Ok(scope)
    }

    pub(super) fn forget(&mut self, host: &str) {
        self.0.remove(host);
    }
}
