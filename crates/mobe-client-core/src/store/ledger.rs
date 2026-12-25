//! Write recovery ledger keyed by `(ownerScope, targetHost, method, resource, operationKey)`.
//!
//! Enforces WP3 <-> WP4 spec sections 6.1 and 6.2: persist `pending` before
//! wire transmit, mark indeterminate outcomes `unknown`, never automatically
//! resend `unknown`, and scope reconciliation strictly to `(ownerScope, targetHost)`.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::store::{load_map, persist_change, save_map, StoreBackend};
use crate::ClientError;

/// Composite primary key partitioning write recovery by owner and PC host.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LedgerKey {
    pub owner_scope: String,
    pub target_host: String,
    pub method: String,
    pub resource: String,
    pub operation_key: String,
}

/// Lifecycle state of a tracked write operation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LedgerState {
    Pending,
    Unknown,
    Settled,
}

/// Optional settlement identifiers captured from `message.send.key_lookup`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SettlementReceipt {
    pub command_id: Option<String>,
    pub conversation_id: Option<String>,
    pub message_id: Option<String>,
}

/// Persisted ledger record for one write operation.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LedgerEntry {
    pub key: LedgerKey,
    pub state: LedgerState,
    pub created_ms: i64,
    pub last_attempt_ms: i64,
    pub generation: u64,
    pub params_digest: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub receipt: Option<SettlementReceipt>,
}

/// Persistent write recovery ledger backed by [`StoreBackend`].
#[derive(Debug)]
pub struct WriteLedger<B: StoreBackend> {
    backend: B,
    entries: BTreeMap<LedgerKey, LedgerEntry>,
}

impl<B: StoreBackend> WriteLedger<B> {
    pub fn open(backend: B) -> Result<Self, ClientError> {
        let mut entries = load_map(&backend, |e: &LedgerEntry| e.key.clone())?;
        let mut upgraded = false;
        for entry in entries.values_mut() {
            if entry.state == LedgerState::Pending {
                entry.state = LedgerState::Unknown;
                upgraded = true;
            }
        }
        if upgraded {
            save_map(&backend, &entries)?;
        }
        Ok(Self { backend, entries })
    }

    pub fn record_pending(
        &mut self,
        key: LedgerKey,
        generation: u64,
        params_digest: String,
        now_ms: i64,
    ) -> Result<(), ClientError> {
        if let Some(ex) = self.entries.get(&key) {
            let label = format!(
                "{}/{}/{}",
                key.owner_scope, key.target_host, key.operation_key
            );
            match ex.state {
                LedgerState::Unknown => return Err(ClientError::CannotResendUnknown(label)),
                LedgerState::Settled => return Err(ClientError::AlreadySettled(label)),
                LedgerState::Pending => {}
            }
        }
        let created_ms = self.entries.get(&key).map_or(now_ms, |e| e.created_ms);
        let entry = LedgerEntry {
            key: key.clone(),
            state: LedgerState::Pending,
            created_ms,
            last_attempt_ms: now_ms,
            generation,
            params_digest,
            receipt: None,
        };
        persist_change(&self.backend, &mut self.entries, key, Some(entry))
    }

    /// The entry stays `unknown` in memory even when saving fails, so the same key is never sent
    /// again; a `pending` entry left on disk is read back as `unknown` by [`Self::open`].
    pub fn mark_unknown(&mut self, key: &LedgerKey, now_ms: i64) -> Result<(), ClientError> {
        let mut e = self
            .entries
            .get(key)
            .cloned()
            .ok_or_else(|| ClientError::InvalidRequest("ledger key not found".into()))?;
        e.state = LedgerState::Unknown;
        e.last_attempt_ms = now_ms;
        self.entries.insert(key.clone(), e);
        save_map(&self.backend, &self.entries)
    }

    pub fn mark_settled(
        &mut self,
        key: &LedgerKey,
        receipt: Option<SettlementReceipt>,
        now_ms: i64,
    ) -> Result<(), ClientError> {
        let mut e = self
            .entries
            .get(key)
            .cloned()
            .ok_or_else(|| ClientError::InvalidRequest("ledger key not found".into()))?;
        e.state = LedgerState::Settled;
        e.last_attempt_ms = now_ms;
        if receipt.is_some() {
            e.receipt = receipt;
        }
        persist_change(&self.backend, &mut self.entries, key.clone(), Some(e))
    }

    pub fn remove_not_dispatched(&mut self, key: &LedgerKey) -> Result<(), ClientError> {
        if !self.entries.contains_key(key) {
            return Ok(());
        }
        persist_change(&self.backend, &mut self.entries, key.clone(), None)
    }

    pub fn unknown_for_host(&self, owner: &str, host: &str) -> Vec<LedgerEntry> {
        self.entries
            .values()
            .filter(|e| {
                e.state == LedgerState::Unknown
                    && e.key.owner_scope == owner
                    && e.key.target_host == host
            })
            .cloned()
            .collect()
    }

    pub fn get(&self, key: &LedgerKey) -> Option<&LedgerEntry> {
        self.entries.get(key)
    }

    pub fn backend(&self) -> &B {
        &self.backend
    }
}
