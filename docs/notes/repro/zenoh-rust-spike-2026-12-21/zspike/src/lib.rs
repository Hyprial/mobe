//! Throwaway pyo3 0.30 (abi3-py312) cdylib wrapping zenoh 1.9.0.
//! Only exists to measure build time / size / interop / thread count.
//!
//! Model: one `Session` object = one zenoh session. Async zenoh calls are `block_on`-ed on a
//! lazily created tokio runtime, with the GIL released. Subscribers / queryables keep their
//! zenoh FIFO handler and expose a synchronous `recv(timeout_ms)`. Transport / link event
//! listeners use a callback that stringifies the event into a flume channel.
//!
//! Zenoh's own internal ZRuntime pool (app/acc/tx/rx/net) is created by zenoh itself and is
//! independent of the runtime below.

use std::sync::{Arc, OnceLock};
use std::time::Duration;

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use zenoh::config::Config;
use zenoh::handlers::FifoChannelHandler;
use zenoh::query::Query;
use zenoh::sample::SampleKind;
use zenoh::Session as ZSession;

/// Shared tokio runtime used to drive every async zenoh future of this module.
static RUNTIME: OnceLock<tokio::runtime::Runtime> = OnceLock::new();

fn runtime() -> &'static tokio::runtime::Runtime {
    RUNTIME.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(1)
            .thread_name("zspike-io")
            .enable_all()
            .build()
            .expect("failed to build tokio runtime")
    })
}

/// Run a future to completion on the shared runtime, with the GIL released.
///
/// The future and its output must be `Send`: `Python::detach` only lets `Ungil` (= `Send`)
/// values cross back into Python-holding code.
fn block_on<F>(py: Python<'_>, fut: F) -> F::Output
where
    F: std::future::Future + Send,
    F::Output: Send,
{
    py.detach(|| runtime().block_on(fut))
}

/// Await a zenoh builder (they implement `IntoFuture`, not `Future`) with the GIL released.
async fn resolve<B: std::future::IntoFuture>(b: B) -> B::Output {
    b.await
}

fn to_py_err(e: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(format!("{e:#}"))
}

fn kind_str(k: SampleKind) -> &'static str {
    match k {
        SampleKind::Put => "PUT",
        SampleKind::Delete => "DELETE",
    }
}

/// `(kind, key, payload, encoding)` for a data sample.
fn sample_to_tuple(py: Python<'_>, s: &zenoh::sample::Sample) -> Py<PyAny> {
    (
        kind_str(s.kind()),
        s.key_expr().as_str(),
        PyBytes::new(py, &s.payload().to_bytes()),
        s.encoding().to_string(),
    )
        .into_pyobject(py)
        .expect("tuple conversion cannot fail")
        .unbind()
        .into_any()
}

// ---------------------------------------------------------------- Session

#[pyclass(unsendable)]
struct Session {
    session: Arc<ZSession>,
}

#[pymethods]
impl Session {
    /// `Session(config_json5)`
    #[new]
    fn new(py: Python<'_>, config_json5: &str) -> PyResult<Self> {
        let cfg: Config = Config::from_json5(config_json5).map_err(to_py_err)?;
        let session = block_on(py, resolve(zenoh::open(cfg))).map_err(to_py_err)?;
        Ok(Session {
            session: Arc::new(session),
        })
    }

    /// `zid() -> str`
    fn zid(&self) -> String {
        self.session.zid().to_string()
    }

    /// `peers_zid() -> [zid, ...]` — zenoh ids of the peers this session is currently
    /// connected to (stable API: `session.info().peers_zid()`).
    fn peers_zid(&self) -> Vec<String> {
        use zenoh::Wait;
        self.session
            .info()
            .peers_zid()
            .wait()
            .map(|z| z.to_string())
            .collect()
    }

    /// `put(key, payload: bytes, encoding="application/octet-stream")`
    #[pyo3(signature = (key, payload, encoding="application/octet-stream"))]
    fn put(&self, py: Python<'_>, key: &str, payload: &[u8], encoding: &str) -> PyResult<()> {
        let enc: zenoh::bytes::Encoding = encoding.parse().map_err(to_py_err)?;
        let f = resolve(
            self.session
                .put(key, payload.to_vec())
                .encoding(enc),
        );
        block_on(py, f).map_err(to_py_err)
    }

    /// `get(selector, payload=None, timeout_ms=5000, consolidation="auto", target="all", encoding="")`
    /// -> `[(key, payload, encoding), ...]`
    ///
    /// `encoding` describes the query PAYLOAD (empty string = zenoh's default `zenoh/bytes`).
    /// MEASURED: a `payload()` without `encoding()` arrives on the peer as `zenoh/bytes`, not as
    /// `application/octet-stream` — the default of `put()` does NOT apply to `get()`.
    #[pyo3(signature = (selector, payload=None, timeout_ms=5000, consolidation="auto", target="all", encoding=""))]
    fn get(
        &self,
        py: Python<'_>,
        selector: &str,
        payload: Option<&[u8]>,
        timeout_ms: u64,
        consolidation: &str,
        target: &str,
        encoding: &str,
    ) -> PyResult<Vec<(String, Vec<u8>, String)>> {
        use zenoh::query::{ConsolidationMode, QueryTarget};
        let mut b = self
            .session
            .get(selector)
            .timeout(Duration::from_millis(timeout_ms));
        if let Some(p) = payload {
            b = b.payload(p.to_vec());
            if !encoding.is_empty() {
                let enc: zenoh::bytes::Encoding = encoding.parse().map_err(to_py_err)?;
                b = b.encoding(enc);
            }
        }
        b = match consolidation {
            "auto" => b.consolidation(ConsolidationMode::Auto),
            "none" => b.consolidation(ConsolidationMode::None),
            other => {
                return Err(PyValueError::new_err(format!(
                    "bad consolidation {other:?} (want auto|none)"
                )))
            }
        };
        b = match target {
            "all" => b.target(QueryTarget::All),
            "best_matching" => b.target(QueryTarget::BestMatching),
            other => {
                return Err(PyValueError::new_err(format!(
                    "bad target {other:?} (want all|best_matching)"
                )))
            }
        };
        let replies: FifoChannelHandler<zenoh::query::Reply> =
            block_on(py, resolve(b)).map_err(to_py_err)?;
        drain_replies(py, replies)
    }

    /// `declare_subscriber(key) -> Subscriber`
    fn declare_subscriber(&self, py: Python<'_>, key: &str) -> PyResult<Subscriber> {
        let sub = block_on(py, resolve(self.session.declare_subscriber(key)))
            .map_err(to_py_err)?;
        Ok(Subscriber { sub })
    }

    /// `declare_queryable(key, complete=True) -> Queryable`
    #[pyo3(signature = (key, complete=true))]
    fn declare_queryable(&self, py: Python<'_>, key: &str, complete: bool) -> PyResult<Queryable> {
        let q = block_on(
            py,
            resolve(self.session.declare_queryable(key).complete(complete)),
        )
        .map_err(to_py_err)?;
        Ok(Queryable { q })
    }

    // ----- liveliness

    /// `declare_liveliness(key) -> LivelinessToken`
    fn declare_liveliness(&self, py: Python<'_>, key: &str) -> PyResult<LivelinessToken> {
        let tok = block_on(py, resolve(self.session.liveliness().declare_token(key)))
            .map_err(to_py_err)?;
        Ok(LivelinessToken { tok })
    }

    /// `liveliness_get(key, timeout_ms=5000) -> [key, ...]`
    #[pyo3(signature = (key, timeout_ms=5000))]
    fn liveliness_get(&self, py: Python<'_>, key: &str, timeout_ms: u64) -> PyResult<Vec<String>> {
        let f = resolve(
            self.session
                .liveliness()
                .get(key)
                .timeout(Duration::from_millis(timeout_ms)),
        );
        let replies: FifoChannelHandler<zenoh::query::Reply> =
            block_on(py, f).map_err(to_py_err)?;
        let rows = drain_replies(py, replies)?;
        Ok(rows
            .into_iter()
            .filter(|(_, p, e)| p.is_empty() && !e.starts_with("<reply_err"))
            .map(|(k, _, _)| k)
            .collect())
    }

    /// `declare_liveliness_subscriber(key, history=False) -> Subscriber`
    #[pyo3(signature = (key, history=false))]
    fn declare_liveliness_subscriber(
        &self,
        py: Python<'_>,
        key: &str,
        history: bool,
    ) -> PyResult<Subscriber> {
        let f = resolve(
            self.session
                .liveliness()
                .declare_subscriber(key)
                .history(history),
        );
        let sub = block_on(py, f).map_err(to_py_err)?;
        Ok(Subscriber { sub })
    }

    // ----- transport / link events (unstable API)

    /// `transport_events_listener(history=False) -> EventReader`; events are strings
    /// `"PUT|DELETE <zid> <whatami>"`.
    #[pyo3(signature = (history=false))]
    fn transport_events_listener(&self, py: Python<'_>, history: bool) -> PyResult<EventReader> {
        let (tx, rx) = flume::bounded::<String>(256);
        let info = self.session.info();
        let f = resolve(
            info.transport_events_listener()
                .history(history)
                .callback(move |ev| {
                    let t = ev.transport();
                    let _ = tx.send(format!(
                        "{} {} {:?}",
                        kind_str(ev.kind()),
                        t.zid(),
                        t.whatami()
                    ));
                }),
        );
        let listener = block_on(py, f).map_err(to_py_err)?;
        Ok(EventReader {
            listener: Arc::new(listener),
            rx,
        })
    }

    /// `link_events_listener(history=False) -> EventReader`; events are strings
    /// `"PUT|DELETE <src> -> <dst> (zid <zid>)"`.
    #[pyo3(signature = (history=false))]
    fn link_events_listener(&self, py: Python<'_>, history: bool) -> PyResult<EventReader> {
        let (tx, rx) = flume::bounded::<String>(256);
        let info = self.session.info();
        let f = resolve(
            info.link_events_listener()
                .history(history)
                .callback(move |ev| {
                    let l = ev.link();
                    let _ = tx.send(format!(
                        "{} {} -> {} (zid {})",
                        kind_str(ev.kind()),
                        l.src(),
                        l.dst(),
                        l.zid()
                    ));
                }),
        );
        let listener = block_on(py, f).map_err(to_py_err)?;
        Ok(EventReader {
            listener: Arc::new(listener),
            rx,
        })
    }

    /// `close()`
    fn close(&self, py: Python<'_>) -> PyResult<()> {
        block_on(py, resolve(self.session.close())).map_err(to_py_err)
    }
}

/// Collect every reply of a `get` until the channel closes.
/// Rows are `(key, payload, encoding)`; a reply error becomes `("", payload, "<reply_err:ENC>")`.
fn drain_replies(
    py: Python<'_>,
    replies: FifoChannelHandler<zenoh::query::Reply>,
) -> PyResult<Vec<(String, Vec<u8>, String)>> {
    block_on(py, async move {
        let mut v = Vec::new();
        while let Ok(reply) = replies.recv_async().await {
            match reply.result() {
                Ok(sample) => v.push((
                    sample.key_expr().as_str().to_owned(),
                    sample.payload().to_bytes().to_vec(),
                    sample.encoding().to_string(),
                )),
                Err(err) => v.push((
                    String::new(),
                    err.payload().to_bytes().to_vec(),
                    format!("<reply_err:{}>", err.encoding()),
                )),
            }
        }
        Ok(v)
    })
}

// ---------------------------------------------------------------- Subscriber

/// FIFO handler over data samples (also used for liveliness subscribers).
type SampleHandler = FifoChannelHandler<zenoh::sample::Sample>;

#[pyclass(unsendable)]
struct Subscriber {
    sub: zenoh::pubsub::Subscriber<SampleHandler>,
}

#[pymethods]
impl Subscriber {
    /// `recv(timeout_ms=5000) -> (kind, key, payload, encoding)` or None on timeout.
    #[pyo3(signature = (timeout_ms=5000))]
    fn recv(&self, py: Python<'_>, timeout_ms: u64) -> PyResult<Option<Py<PyAny>>> {
        // FifoChannelHandler is Clone (a flume::Receiver inside): the clone is Send, so it can be
        // moved into the GIL-released closure without borrowing `self`.
        let handler = self.sub.handler().clone();
        let got = py.detach(|| handler.recv_timeout(Duration::from_millis(timeout_ms)));
        match got {
            Ok(Some(sample)) => Ok(Some(sample_to_tuple(py, &sample))),
            Ok(None) => Ok(None),
            Err(e) => Err(to_py_err(e)),
        }
    }
}

// ---------------------------------------------------------------- Queryable

#[pyclass(unsendable)]
struct Queryable {
    q: zenoh::query::Queryable<FifoChannelHandler<Query>>,
}

#[pymethods]
impl Queryable {
    /// `recv(timeout_ms=5000) -> QueryHandle` or None on timeout.
    #[pyo3(signature = (timeout_ms=5000))]
    fn recv(&self, py: Python<'_>, timeout_ms: u64) -> PyResult<Option<QueryHandle>> {
        let handler = self.q.handler().clone();
        let got = py.detach(|| handler.recv_timeout(Duration::from_millis(timeout_ms)));
        match got {
            Ok(Some(query)) => Ok(Some(QueryHandle { query: Some(query) })),
            Ok(None) => Ok(None),
            Err(e) => Err(to_py_err(e)),
        }
    }
}

/// A query received by a [`Queryable`]; `reply()` answers it, `close()` finishes it.
///
/// MEASURED (zenoh 1.9.0): the queryable sends the "final response" that lets the querier's
/// `get()` return early when the `Query` is DROPPED (`impl Drop for QueryInner`). A handle that
/// keeps the `Query` alive therefore holds every `get()` open until its timeout, and the querier
/// then also receives a `Timeout` error reply. Always call `close()` when done replying.
#[pyclass(unsendable)]
struct QueryHandle {
    query: Option<Query>,
}

#[pymethods]
impl QueryHandle {
    /// The key expression the query was sent with (may contain globs).
    #[getter]
    fn key_expr(&self) -> PyResult<String> {
        Ok(self.q()?.key_expr().as_str().to_owned())
    }

    /// The full selector (`key?params`) the query was sent with.
    #[getter]
    fn selector(&self) -> PyResult<String> {
        Ok(self.q()?.selector().to_string())
    }

    /// `payload() -> bytes` (empty when the query carried none).
    fn payload<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        match self.q()?.payload() {
            Some(b) => Ok(PyBytes::new(py, &b.to_bytes())),
            None => Ok(PyBytes::new(py, &[])),
        }
    }

    /// `encoding() -> str` (empty when the query carried no payload).
    fn encoding(&self) -> PyResult<String> {
        Ok(self.q()?.encoding().map(|e| e.to_string()).unwrap_or_default())
    }

    /// `reply(key, payload: bytes, encoding="application/octet-stream")` — replies under the
    /// *concrete* key given by the caller.
    fn reply(&self, py: Python<'_>, key: &str, payload: &[u8], encoding: &str) -> PyResult<()> {
        let enc: zenoh::bytes::Encoding = encoding.parse().map_err(to_py_err)?;
        let f = resolve(self.q()?.reply(key, payload.to_vec()).encoding(enc));
        block_on(py, f).map_err(to_py_err)
    }

    /// `close()` — drops the `Query`, which sends the final response: the querier's `get()`
    /// returns as soon as every queryable has closed. Idempotent; the handle is unusable after.
    fn close(&mut self) {
        self.query = None;
    }
}

impl QueryHandle {
    fn q(&self) -> PyResult<&Query> {
        self.query.as_ref().ok_or_else(|| {
            PyRuntimeError::new_err("QueryHandle is closed: it cannot be used after close()")
        })
    }
}

// ---------------------------------------------------------------- Liveliness

/// A declared liveliness token; dropping the Python object undeclares it.
#[pyclass(unsendable)]
struct LivelinessToken {
    /// Never read: only kept alive so that dropping it undeclares the token.
    #[allow(dead_code)]
    tok: zenoh::liveliness::LivelinessToken,
}

// ---------------------------------------------------------------- EventReader

/// Reader over the stringified transport / link events.
#[pyclass(unsendable)]
struct EventReader {
    /// Keeps the listener (and its callback registration) alive; never read.
    #[allow(dead_code)]
    listener: Arc<dyn Send + Sync>,
    rx: flume::Receiver<String>,
}

#[pymethods]
impl EventReader {
    /// `recv(timeout_ms=5000) -> str` or None on timeout.
    #[pyo3(signature = (timeout_ms=5000))]
    fn recv(&self, _py: Python<'_>, timeout_ms: u64) -> PyResult<Option<String>> {
        Ok(self
            .rx
            .recv_timeout(Duration::from_millis(timeout_ms))
            .ok())
    }
}

#[pymodule]
fn zspike(_py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Session>()?;
    m.add_class::<Subscriber>()?;
    m.add_class::<Queryable>()?;
    m.add_class::<QueryHandle>()?;
    m.add_class::<LivelinessToken>()?;
    m.add_class::<EventReader>()?;
    Ok(())
}
