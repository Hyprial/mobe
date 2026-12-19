//! One live tunnel client per Tailcat identity, shared by every caller.
//!
//! Decisions (#1373 mobile realtime stream, 2026-12-20):
//! - A Tailcat server tells clients apart only by node key, and the disco key is
//!   derived from it. Two live clients opened with the same `OpenParams` identity
//!   (address, master key, pinned server key) therefore fight over one peer slot:
//!   whichever spoke last receives the replies and the other's streams time out.
//!   The RPC session and the `daemon.subscribe` event stream used to open one
//!   client each, so the stream starved the session or the session killed the
//!   stream, and the phone showed realtime updates as interrupted.
//! - `SharedTunnelTransport` keeps at most one live inner client per identity and
//!   hands out reference-counted `SharedTunnelClient` handles that dial over it.
//!   Closing a handle releases only that handle; the inner client closes when the
//!   last handle (and so the last caller that may still dial) is gone.
//! - Opens for the same identity are serialized under one lock so two concurrent
//!   callers never race into two live clients.
//! - A failed dial marks the shared client broken; the next open replaces it with
//!   a fresh client while older handles keep the old one until they release it.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, Weak};

use crate::transport::{OpenParams, TransportError, TunnelClient, TunnelTransport};

type Identity = (String, [u8; 32], String);

struct SharedEngine<C: TunnelClient> {
    client: C,
    broken: AtomicBool,
}

impl<C: TunnelClient> Drop for SharedEngine<C> {
    fn drop(&mut self) {
        let _ = self.client.close();
    }
}

struct Registry<C: TunnelClient> {
    engines: Vec<(Identity, Weak<SharedEngine<C>>)>,
}

/// Transport wrapper that shares one live inner client per Tailcat identity.
pub struct SharedTunnelTransport<T: TunnelTransport> {
    inner: T,
    registry: Arc<Mutex<Registry<T::Client>>>,
}

impl<T: TunnelTransport + Clone> Clone for SharedTunnelTransport<T> {
    fn clone(&self) -> Self {
        Self {
            inner: self.inner.clone(),
            registry: Arc::clone(&self.registry),
        }
    }
}

impl<T: TunnelTransport> SharedTunnelTransport<T> {
    pub fn new(inner: T) -> Self {
        Self {
            inner,
            registry: Arc::new(Mutex::new(Registry {
                engines: Vec::new(),
            })),
        }
    }

    pub fn inner(&self) -> &T {
        &self.inner
    }

    /// Number of inner clients that are currently alive across all identities.
    pub fn live_clients(&self) -> usize {
        self.registry
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .engines
            .iter()
            .filter(|(_, engine)| engine.strong_count() > 0)
            .count()
    }
}

/// Handle to a shared inner tunnel client; dials over it until closed.
pub struct SharedTunnelClient<C: TunnelClient> {
    engine: Option<Arc<SharedEngine<C>>>,
}

impl<T: TunnelTransport> TunnelTransport for SharedTunnelTransport<T> {
    type Client = SharedTunnelClient<T::Client>;

    fn open(&self, params: &OpenParams) -> Result<Self::Client, TransportError> {
        let identity: Identity = (
            params.address.clone(),
            params.master_private,
            params.expected_server_public.clone(),
        );
        let mut registry = self
            .registry
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        registry
            .engines
            .retain(|(_, engine)| engine.strong_count() > 0);
        let reusable = registry
            .engines
            .iter()
            .filter(|(key, _)| *key == identity)
            .filter_map(|(_, engine)| engine.upgrade())
            .find(|engine| !engine.broken.load(Ordering::Acquire));
        if let Some(engine) = reusable {
            return Ok(SharedTunnelClient {
                engine: Some(engine),
            });
        }
        let client = self.inner.open(params)?;
        let engine = Arc::new(SharedEngine {
            client,
            broken: AtomicBool::new(false),
        });
        registry.engines.retain(|(key, _)| *key != identity);
        registry.engines.push((identity, Arc::downgrade(&engine)));
        Ok(SharedTunnelClient {
            engine: Some(engine),
        })
    }
}

impl<C: TunnelClient> TunnelClient for SharedTunnelClient<C> {
    type Stream = C::Stream;

    fn dial(&self, port: u16, timeout_ms: u64) -> Result<Self::Stream, TransportError> {
        let Some(engine) = self.engine.as_ref() else {
            return Err(TransportError::Closed);
        };
        engine.client.dial(port, timeout_ms).inspect_err(|_| {
            engine.broken.store(true, Ordering::Release);
        })
    }

    fn close(&mut self) -> Result<(), TransportError> {
        self.engine = None;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::transport::TunnelStream;
    use std::sync::atomic::AtomicUsize;

    #[derive(Default)]
    struct Counters {
        opens: AtomicUsize,
        live: AtomicUsize,
        max_live: AtomicUsize,
        fail_dial: AtomicBool,
    }

    #[derive(Clone, Default)]
    struct FakeTransport(Arc<Counters>);

    struct FakeClient {
        counters: Arc<Counters>,
        closed: bool,
    }

    struct FakeStream;

    impl TunnelStream for FakeStream {
        fn read(&mut self, _buf: &mut [u8], _timeout_ms: u64) -> Result<usize, TransportError> {
            Ok(0)
        }
        fn write(&mut self, buf: &[u8], _timeout_ms: u64) -> Result<usize, TransportError> {
            Ok(buf.len())
        }
        fn close_write(&mut self) -> Result<(), TransportError> {
            Ok(())
        }
        fn close(&mut self) -> Result<(), TransportError> {
            Ok(())
        }
    }

    impl TunnelTransport for FakeTransport {
        type Client = FakeClient;
        fn open(&self, _params: &OpenParams) -> Result<FakeClient, TransportError> {
            self.0.opens.fetch_add(1, Ordering::SeqCst);
            let live = self.0.live.fetch_add(1, Ordering::SeqCst) + 1;
            self.0.max_live.fetch_max(live, Ordering::SeqCst);
            Ok(FakeClient {
                counters: Arc::clone(&self.0),
                closed: false,
            })
        }
    }

    impl TunnelClient for FakeClient {
        type Stream = FakeStream;
        fn dial(&self, _port: u16, _timeout_ms: u64) -> Result<FakeStream, TransportError> {
            if self.counters.fail_dial.load(Ordering::SeqCst) {
                return Err(TransportError::Timeout);
            }
            Ok(FakeStream)
        }
        fn close(&mut self) -> Result<(), TransportError> {
            if !self.closed {
                self.closed = true;
                self.counters.live.fetch_sub(1, Ordering::SeqCst);
            }
            Ok(())
        }
    }

    fn params(server: &str) -> OpenParams {
        OpenParams {
            address: format!("addr-{server}"),
            master_private: [7u8; 32],
            expected_server_public: server.to_string(),
            timeout_ms: 1000,
        }
    }

    #[test]
    fn concurrent_handles_share_one_live_client() {
        let fake = FakeTransport::default();
        let shared = SharedTunnelTransport::new(fake.clone());
        let mut session = shared.open(&params("s1")).unwrap();
        let mut stream = shared.open(&params("s1")).unwrap();
        session.dial(1, 10).unwrap();
        stream.dial(1, 10).unwrap();
        assert_eq!(fake.0.opens.load(Ordering::SeqCst), 1);
        assert_eq!(fake.0.max_live.load(Ordering::SeqCst), 1);
        session.close().unwrap();
        assert_eq!(fake.0.live.load(Ordering::SeqCst), 1);
        stream.dial(1, 10).unwrap();
        let mut reconnect = shared.open(&params("s1")).unwrap();
        assert_eq!(fake.0.opens.load(Ordering::SeqCst), 1);
        stream.close().unwrap();
        reconnect.close().unwrap();
        assert_eq!(fake.0.live.load(Ordering::SeqCst), 0);
        assert_eq!(shared.live_clients(), 0);
    }

    #[test]
    fn closed_handle_refuses_to_dial() {
        let shared = SharedTunnelTransport::new(FakeTransport::default());
        let mut handle = shared.open(&params("s1")).unwrap();
        handle.close().unwrap();
        assert_eq!(handle.dial(1, 10).err(), Some(TransportError::Closed));
    }

    #[test]
    fn distinct_targets_get_distinct_clients() {
        let fake = FakeTransport::default();
        let shared = SharedTunnelTransport::new(fake.clone());
        let _a = shared.open(&params("s1")).unwrap();
        let _b = shared.open(&params("s2")).unwrap();
        assert_eq!(fake.0.opens.load(Ordering::SeqCst), 2);
        assert_eq!(shared.live_clients(), 2);
    }

    #[test]
    fn failed_dial_replaces_the_shared_client_on_next_open() {
        let fake = FakeTransport::default();
        let shared = SharedTunnelTransport::new(fake.clone());
        let mut old = shared.open(&params("s1")).unwrap();
        fake.0.fail_dial.store(true, Ordering::SeqCst);
        assert!(old.dial(1, 10).is_err());
        fake.0.fail_dial.store(false, Ordering::SeqCst);
        let mut fresh = shared.open(&params("s1")).unwrap();
        assert_eq!(fake.0.opens.load(Ordering::SeqCst), 2);
        let mut again = shared.open(&params("s1")).unwrap();
        assert_eq!(fake.0.opens.load(Ordering::SeqCst), 2);
        old.close().unwrap();
        assert_eq!(fake.0.live.load(Ordering::SeqCst), 1);
        fresh.close().unwrap();
        again.close().unwrap();
        assert_eq!(fake.0.live.load(Ordering::SeqCst), 0);
    }
}
