//! Incremental history cursor persistence keyed by `(ownerScope, targetHost, resource, stream)`.
//!
//! Implements WP3 <-> WP4 spec section 6.3: persists `after` cursors, deduplicates
//! merged messages by `messageId`, and resets stale cursors on `bad-cursor`.

use std::collections::{BTreeMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::store::{load_map, persist_change, StoreBackend};
use crate::ClientError;

/// Stream name defined by wire specification v1.
pub const HISTORY_STREAM: &str = "history";

/// Composite cursor key partitioned by owner, PC host, resource, and stream.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CursorKey {
    pub owner_scope: String,
    pub target_host: String,
    pub resource: String,
    pub stream: String,
}

impl CursorKey {
    pub fn history(
        owner_scope: impl Into<String>,
        target_host: impl Into<String>,
        resource: impl Into<String>,
    ) -> Self {
        Self {
            owner_scope: owner_scope.into(),
            target_host: target_host.into(),
            resource: resource.into(),
            stream: HISTORY_STREAM.into(),
        }
    }
}

/// Persisted cursor position.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CursorEntry {
    pub key: CursorKey,
    pub cursor: String,
    pub updated_ms: i64,
    pub generation: u64,
}

/// Minimal history item carrying a stable `messageId` for deduplication.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HistoryMessage {
    pub message_id: String,
    pub payload: Value,
}

/// Persistent cursor store backed by [`StoreBackend`].
#[derive(Debug)]
pub struct CursorStore<B: StoreBackend> {
    backend: B,
    entries: BTreeMap<CursorKey, CursorEntry>,
}

impl<B: StoreBackend> CursorStore<B> {
    pub fn open(backend: B) -> Result<Self, ClientError> {
        let entries = load_map(&backend, |e: &CursorEntry| e.key.clone())?;
        Ok(Self { backend, entries })
    }

    pub fn get(&self, key: &CursorKey) -> Option<&CursorEntry> {
        self.entries.get(key)
    }

    pub fn advance(
        &mut self,
        key: CursorKey,
        cursor: String,
        generation: u64,
        now_ms: i64,
    ) -> Result<(), ClientError> {
        let entry = CursorEntry {
            key: key.clone(),
            cursor,
            updated_ms: now_ms,
            generation,
        };
        persist_change(&self.backend, &mut self.entries, key, Some(entry))
    }

    pub fn reset(&mut self, key: &CursorKey) -> Result<(), ClientError> {
        if !self.entries.contains_key(key) {
            return Ok(());
        }
        persist_change(&self.backend, &mut self.entries, key.clone(), None)
    }

    pub fn dedup_merge_and_advance(
        &mut self,
        key: CursorKey,
        existing: &mut Vec<HistoryMessage>,
        incoming: Vec<HistoryMessage>,
        next_cursor: Option<String>,
        generation: u64,
        now_ms: i64,
    ) -> Result<usize, ClientError> {
        let mut seen: HashSet<String> = existing.iter().map(|m| m.message_id.clone()).collect();
        let mut added = 0;
        for msg in incoming {
            if seen.insert(msg.message_id.clone()) {
                existing.push(msg);
                added += 1;
            }
        }
        if let Some(cursor) = next_cursor {
            self.advance(key, cursor, generation, now_ms)?;
        }
        Ok(added)
    }
}
