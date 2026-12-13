//! Persistent state layer for the write recovery ledger and history cursors.
//!
//! Uses a schema-versioned, SHA-256-verified JSON file store with temp-file +
//! `fsync` + atomic `rename` + `.bak` mirror so confirmed records survive
//! crashes or primary corruption without SQLite C dependencies.

use std::collections::BTreeMap;

use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::Value;

use crate::ClientError;

pub mod cursor;
pub mod ledger;
pub mod persist;

pub use cursor::{CursorEntry, CursorKey, CursorStore, HistoryMessage};
pub use ledger::{LedgerEntry, LedgerKey, LedgerState, SettlementReceipt, WriteLedger};
pub use persist::{AtomicJsonStore, InMemoryStore};

/// Narrow persistence seam shared by [`WriteLedger`] and [`CursorStore`].
pub trait StoreBackend {
    fn load(&self) -> Result<Option<Value>, ClientError>;
    fn save(&self, value: &Value) -> Result<(), ClientError>;
}

#[derive(Debug, Serialize, Deserialize)]
struct EntriesDoc<V> {
    entries: Vec<V>,
}

pub(crate) fn load_map<K: Ord, V: DeserializeOwned, B: StoreBackend>(
    backend: &B,
    key_fn: impl Fn(&V) -> K,
) -> Result<BTreeMap<K, V>, ClientError> {
    let mut map = BTreeMap::new();
    if let Some(raw) = backend.load()? {
        let doc: EntriesDoc<V> =
            serde_json::from_value(raw).map_err(|e| ClientError::StoreCorrupted(e.to_string()))?;
        for item in doc.entries {
            map.insert(key_fn(&item), item);
        }
    }
    Ok(map)
}

pub(crate) fn save_map<K: Ord, V: Clone + Serialize, B: StoreBackend>(
    backend: &B,
    map: &BTreeMap<K, V>,
) -> Result<(), ClientError> {
    let doc = EntriesDoc {
        entries: map.values().cloned().collect(),
    };
    let val = serde_json::to_value(&doc).map_err(|e| ClientError::StoreIo(e.to_string()))?;
    backend.save(&val)
}

pub(crate) fn persist_change<K: Ord + Clone, V: Clone + Serialize, B: StoreBackend>(
    backend: &B,
    map: &mut BTreeMap<K, V>,
    key: K,
    next: Option<V>,
) -> Result<(), ClientError> {
    let prev = match next {
        Some(v) => map.insert(key.clone(), v),
        None => map.remove(&key),
    };
    let res = save_map(backend, map);
    if res.is_err() {
        match prev {
            Some(old) => {
                map.insert(key, old);
            }
            None => {
                map.remove(&key);
            }
        }
    }
    res
}
