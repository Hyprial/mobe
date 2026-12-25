use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use mobe_transport::{
    EventSink, LinkCounters, QueryReply, Sink, Transport as RustTransport, TransportConfig,
    TransportError, TransportEvent, TransportSample,
};
use pyo3::create_exception;
use pyo3::exceptions::{
    PyAttributeError, PyRuntimeError, PyTimeoutError, PyTypeError, PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString, PyTuple};

create_exception!(transport, TransportClosed, PyRuntimeError);
create_exception!(transport, TransportTimeout, PyTimeoutError);
create_exception!(transport, TransportOverloaded, PyRuntimeError);
create_exception!(transport, TransportKeyRejected, PyValueError);
create_exception!(transport, TransportConfigInvalid, PyValueError);
create_exception!(transport, TransportNativeError, PyRuntimeError);

const LONGEST_WAIT: Duration = Duration::from_secs(365 * 24 * 60 * 60);

thread_local! {
    static LABELLED: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// Label the calling Python thread for ``lock_holder`` reports, once per thread.
///
/// Python threads have no Rust name; the Python name and identifier let the
/// report show the holder's live Python stack.
fn label_thread(py: Python<'_>) {
    if LABELLED.with(|labelled| labelled.replace(true)) {
        return;
    }
    let labelled = py
        .import("threading")
        .and_then(|threading| {
            let name = threading
                .getattr("current_thread")?
                .call0()?
                .getattr("name")?
                .extract::<String>()?;
            let ident = threading.getattr("get_ident")?.call0()?.extract::<u64>()?;
            Ok((name, ident))
        })
        .unwrap_or_else(|_| ("<python thread>".to_owned(), 0));
    mobe_transport::name_current_thread(&labelled.0, labelled.1);
}

/// Callbacks run on threads of the transport, which nothing joins before the
/// interpreter ends, so they enter Python only through the exit gate. Only a
/// rebuild hook can also run on a Python thread, the one that called
/// ``reconfigure_connect`` and was labelled there.
fn gate_transport_thread() {
    if !LABELLED.with(std::cell::Cell::get) {
        crate::gate::mark_engine_thread();
    }
}

fn rebuild_hook(hook: Py<PyAny>) -> Arc<dyn Fn() + Send + Sync> {
    Arc::new(move || {
        gate_transport_thread();
        crate::gate::try_attach(|py| {
            let _ = hook.bind(py).call0();
        });
    })
}

/// The live Python stack of a thread, or the marker the Python transport uses.
fn python_stack(py: Python<'_>, ident: Option<u64>) -> PyResult<String> {
    let Some(ident) = ident.filter(|ident| *ident != 0) else {
        return Ok("<no Python frame>".to_owned());
    };
    let frames = py
        .import("sys")?
        .getattr("_current_frames")?
        .call0()?
        .cast_into::<PyDict>()?;
    let Some(frame) = frames.get_item(ident)? else {
        return Ok("<no Python frame>".to_owned());
    };
    let lines = py
        .import("traceback")?
        .getattr("format_stack")?
        .call1((frame,))?
        .extract::<Vec<String>>()?;
    Ok(lines.concat())
}

/// Seconds from Python as a wait that can neither panic nor overflow a deadline.
fn bounded_wait(seconds: f64) -> Duration {
    Duration::try_from_secs_f64(seconds.max(0.0))
        .map_or(LONGEST_WAIT, |wait| wait.min(LONGEST_WAIT))
}

/// A `time.monotonic()` reading as an `Instant`. The Rust clock is read first,
/// so a pause between the two readings can only bring the end time forward.
fn monotonic_end(py: Python<'_>, deadline: f64) -> PyResult<Instant> {
    let now = Instant::now();
    let clock: f64 = py.import("time")?.call_method0("monotonic")?.extract()?;
    Ok(now + bounded_wait(deadline - clock))
}

pub(crate) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("TRANSPORT_ABI_VERSION", 1u32)?;
    module.add("ZENOH_VERSION", mobe_transport::zenoh_version())?;
    module.add("TransportClosed", module.py().get_type::<TransportClosed>())?;
    module.add(
        "TransportTimeout",
        module.py().get_type::<TransportTimeout>(),
    )?;
    module.add(
        "TransportOverloaded",
        module.py().get_type::<TransportOverloaded>(),
    )?;
    module.add(
        "TransportKeyRejected",
        module.py().get_type::<TransportKeyRejected>(),
    )?;
    module.add(
        "TransportConfigInvalid",
        module.py().get_type::<TransportConfigInvalid>(),
    )?;
    module.add(
        "TransportNativeError",
        module.py().get_type::<TransportNativeError>(),
    )?;
    module.add_class::<Transport>()?;
    module.add_class::<Registration>()?;
    Ok(())
}

#[pyclass(frozen, module = "mobe._core.actors.transport")]
pub(crate) struct Registration {
    inner: Mutex<Option<mobe_transport::Registration>>,
}

#[pymethods]
impl Registration {
    fn close(&self, py: Python<'_>) {
        label_thread(py);
        let _ = py.detach(|| {
            if let Ok(mut registration) = self.inner.lock() {
                if let Some(registration) = registration.as_mut() {
                    registration.close();
                }
                registration.take();
            }
        });
    }
}

struct PySink {
    callback: Py<PyAny>,
    failed: AtomicBool,
}

impl Sink for PySink {
    /// A sample that arrives after the exit gate has closed is dropped. That is
    /// no callback failure and no overflow.
    fn send(&self, sample: TransportSample) {
        let kind = sample_kind(&sample);
        gate_transport_thread();
        let result: Option<PyResult<()>> = crate::gate::try_attach(|py| {
            let payload = PyBytes::new(py, &sample.payload);
            self.callback
                .bind(py)
                .call1((sample.key, payload, kind, sample.generation))
                .map(|_| ())
        });
        if matches!(result, Some(Err(_))) {
            self.failed.store(true, Ordering::Release);
        }
    }

    fn callback_failed(&self) -> bool {
        self.failed.swap(false, Ordering::AcqRel)
    }
}

fn sample_kind(sample: &TransportSample) -> &'static str {
    match sample.kind {
        mobe_transport::SampleKind::Put => "put",
        mobe_transport::SampleKind::Delete => "delete",
    }
}

#[pyclass(name = "Transport", module = "mobe._core.actors.transport")]
pub(crate) struct Transport {
    inner: Arc<RustTransport>,
    sink_phase: Arc<std::sync::atomic::AtomicU8>,
}

#[pymethods]
impl Transport {
    #[new]
    #[pyo3(signature = (
        *, listen, connect, mode, lease_ms, keep_alive, connect_retry_initial_ms,
        connect_retry_max_ms, connect_retry_multiplier, multicast_enabled, gossip_enabled,
        shared_memory, lock_wait_seconds=TransportConfig::DEFAULT_LOCK_WAIT_SECONDS,
        put_slow_seconds=TransportConfig::DEFAULT_PUT_SLOW_SECONDS,
        callback_queue_capacity=TransportConfig::DEFAULT_CALLBACK_QUEUE_CAPACITY,
        query_queue_capacity=TransportConfig::DEFAULT_QUERY_QUEUE_CAPACITY,
        event_sink=None
    ))]
    fn new(
        py: Python<'_>,
        listen: Vec<String>,
        connect: Vec<String>,
        mode: String,
        lease_ms: u64,
        keep_alive: u32,
        connect_retry_initial_ms: u64,
        connect_retry_max_ms: u64,
        connect_retry_multiplier: f64,
        multicast_enabled: bool,
        gossip_enabled: bool,
        shared_memory: bool,
        lock_wait_seconds: f64,
        put_slow_seconds: f64,
        callback_queue_capacity: usize,
        query_queue_capacity: usize,
        event_sink: Option<Py<PyAny>>,
    ) -> PyResult<Self> {
        let config = TransportConfig {
            listen,
            connect,
            mode,
            lease_ms,
            keep_alive,
            connect_retry_initial_ms,
            connect_retry_max_ms,
            connect_retry_multiplier,
            multicast_enabled,
            gossip_enabled,
            shared_memory,
            lock_wait_seconds,
            put_slow_seconds,
            callback_queue_capacity,
            query_queue_capacity,
        };
        if let Some(sink) = event_sink.as_ref() {
            validate_callable(py, sink)?;
        }
        let sink_phase = Arc::new(std::sync::atomic::AtomicU8::new(SINK_IDLE));
        let inner = RustTransport::with_factory_and_sink(
            config,
            Arc::new(mobe_transport::session::ZenohSessionFactory::default()),
            Some(binding_event_sink(event_sink, Arc::clone(&sink_phase))),
        )
        .map_err(|error| to_py_err(py, error))?;
        Ok(Self {
            inner: Arc::new(inner),
            sink_phase,
        })
    }

    #[getter]
    fn listen(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        label_thread(py);
        let config = py.detach(|| self.inner.config());
        Ok(PyTuple::new(py, config.listen)?.unbind().into_any())
    }

    #[getter]
    fn connect(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        label_thread(py);
        let config = py.detach(|| self.inner.config());
        Ok(PyTuple::new(py, config.connect)?.unbind().into_any())
    }

    #[pyo3(signature = (key, payload, *, deadline = None))]
    fn put(
        &self,
        py: Python<'_>,
        key: &str,
        payload: &[u8],
        deadline: Option<f64>,
    ) -> PyResult<()> {
        label_thread(py);
        let end = deadline.map(|at| monotonic_end(py, at)).transpose()?;
        let transport = Arc::clone(&self.inner);
        let key = key.to_owned();
        let payload = payload.to_vec();
        py.detach(move || match end {
            Some(end) => transport.put_before(&key, &payload, end),
            None => transport.put(&key, &payload),
        })
        .map_err(|error| to_py_err(py, error))
    }

    #[pyo3(signature = (key_expr, payload, timeout, all_replies))]
    fn get(
        &self,
        py: Python<'_>,
        key_expr: &str,
        payload: Option<&[u8]>,
        timeout: f64,
        all_replies: bool,
    ) -> PyResult<(Vec<(String, Py<PyBytes>, String, u64)>, Vec<String>)> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        let key_expr = key_expr.to_owned();
        let payload = payload.map(ToOwned::to_owned);
        let (samples, errors) = py
            .detach(move || {
                let mut errors = Vec::new();
                let timeout = bounded_wait(timeout);
                let samples = match payload {
                    Some(payload) => transport.query(
                        &key_expr,
                        &payload,
                        timeout,
                        Some(&mut errors),
                        all_replies,
                    )?,
                    None => transport.get(&key_expr, timeout, Some(&mut errors), all_replies)?,
                };
                Ok::<_, TransportError>((samples, errors))
            })
            .map_err(|error| to_py_err(py, error))?;
        let values = samples
            .into_iter()
            .map(|sample| {
                let kind = sample_kind(&sample).to_owned();
                let payload = PyBytes::new(py, &sample.payload).unbind();
                (sample.key, payload, kind, sample.generation)
            })
            .collect();
        Ok((values, errors))
    }

    fn get_liveliness(
        &self,
        py: Python<'_>,
        key_expr: &str,
        timeout: f64,
    ) -> PyResult<Vec<(String, Py<PyBytes>, String, u64)>> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        let key_expr = key_expr.to_owned();
        let samples = py
            .detach(move || transport.get_liveliness(&key_expr, bounded_wait(timeout)))
            .map_err(|error| to_py_err(py, error))?;
        Ok(samples
            .into_iter()
            .map(|sample| {
                let kind = sample_kind(&sample).to_owned();
                let payload = PyBytes::new(py, &sample.payload).unbind();
                (sample.key, payload, kind, sample.generation)
            })
            .collect())
    }

    fn subscribe(
        &self,
        py: Python<'_>,
        key_expr: &str,
        callback: Py<PyAny>,
        generation: u64,
    ) -> PyResult<Registration> {
        label_thread(py);
        validate_callable(py, &callback)?;
        let sink = Arc::new(PySink {
            callback,
            failed: AtomicBool::new(false),
        });
        let transport = Arc::clone(&self.inner);
        let key_expr = key_expr.to_owned();
        let registration = py
            .detach(move || transport.subscribe(&key_expr, sink, generation))
            .map_err(|error| to_py_err(py, error))?;
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    fn observe_liveliness(
        &self,
        py: Python<'_>,
        key_expr: &str,
        callback: Py<PyAny>,
        history: bool,
        generation: u64,
    ) -> PyResult<Registration> {
        label_thread(py);
        validate_callable(py, &callback)?;
        let sink = Arc::new(PySink {
            callback,
            failed: AtomicBool::new(false),
        });
        let transport = Arc::clone(&self.inner);
        let key_expr = key_expr.to_owned();
        let registration = py
            .detach(move || transport.observe_liveliness(&key_expr, sink, history, generation))
            .map_err(|error| to_py_err(py, error))?;
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    fn declare_queryable(
        &self,
        py: Python<'_>,
        key_expr: &str,
        handler: Py<PyAny>,
        generation: u64,
    ) -> PyResult<Registration> {
        label_thread(py);
        validate_callable(py, &handler)?;
        let log_key = key_expr.to_owned();
        let native_handler = Box::new(move |key: &str| {
            gate_transport_thread();
            crate::gate::try_attach(|py| {
                let invoke = || -> PyResult<Option<Vec<u8>>> {
                    let result = handler.bind(py).call1((key,))?;
                    if result.is_none() {
                        return Ok(None);
                    }
                    reply_payload(&result).map(Some)
                };
                invoke().map_err(|error| query_callback_error(py, &log_key, error))
            })
            .unwrap_or(Ok(None))
        });
        let transport = Arc::clone(&self.inner);
        let key_expr = key_expr.to_owned();
        let registration = py
            .detach(move || transport.declare_queryable(&key_expr, native_handler, generation))
            .map_err(|error| to_py_err(py, error))?;
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    fn declare_query_handler(
        &self,
        py: Python<'_>,
        key_expr: &str,
        handler: Py<PyAny>,
        generation: u64,
    ) -> PyResult<Registration> {
        label_thread(py);
        validate_callable(py, &handler)?;
        let log_key = key_expr.to_owned();
        let native_handler = Box::new(
            move |key: &str, payload: Option<&[u8]>, reply: &mut QueryReply<'_>| {
                gate_transport_thread();
                crate::gate::try_attach(|py| {
                    let mut invoke = || -> PyResult<()> {
                        let request = payload.map(|value| PyBytes::new(py, value));
                        let result = handler.bind(py).call1((key, request))?;
                        for item in result.try_iter()? {
                            let (key, payload) = reply_parts(&item?)?;
                            py.detach(|| reply(key, payload))
                                .map_err(|error| to_py_err(py, error))?;
                        }
                        Ok(())
                    };
                    invoke().map_err(|error| query_callback_error(py, &log_key, error))
                })
                .unwrap_or(Ok(()))
            },
        );
        let transport = Arc::clone(&self.inner);
        let key_expr = key_expr.to_owned();
        let registration = py
            .detach(move || {
                transport.declare_streaming_query_handler(&key_expr, native_handler, generation)
            })
            .map_err(|error| to_py_err(py, error))?;
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    fn declare_liveliness(
        &self,
        py: Python<'_>,
        key: &str,
        generation: u64,
    ) -> PyResult<Registration> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        let key = key.to_owned();
        let registration = py
            .detach(move || transport.declare_liveliness(&key, generation))
            .map_err(|error| to_py_err(py, error))?;
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    #[pyo3(signature = (deadline = None))]
    fn close(&self, py: Python<'_>, deadline: Option<f64>) -> PyResult<()> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        py.detach(move || transport.close(deadline.map(bounded_wait)))
            .map_err(|error| to_py_err(py, error))?;
        for name in self.inner.take_callback_workers_still_running() {
            let _ = transport_logger(py).and_then(|logger| {
                logger.call_method1("warning", ("zenoh.thread.still_running name=%s", name))
            });
        }
        if self.inner.take_diagnostics_still_running()
            && self.sink_phase.load(Ordering::Acquire) != SINK_LOGGER
        {
            let _ = transport_logger(py).and_then(|logger| {
                logger.call_method1(
                    "warning",
                    ("zenoh.thread.still_running name=%s", "mobe-zenoh-events"),
                )
            });
        }
        Ok(())
    }

    fn validate_endpoints(&self, py: Python<'_>, endpoints: Vec<String>) -> PyResult<()> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        py.detach(move || transport.validate_endpoints(endpoints))
            .map_err(|error| to_py_err(py, error))
    }

    fn drain_queries(&self, py: Python<'_>) -> PyResult<()> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        py.detach(move || transport.drain_queries())
            .map_err(|error| to_py_err(py, error))
    }

    fn resume_queries(&self, py: Python<'_>) {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        py.detach(move || transport.resume_queries());
    }

    fn reconfigure_connect(&self, py: Python<'_>, endpoints: Vec<String>) -> PyResult<()> {
        label_thread(py);
        let transport = Arc::clone(&self.inner);
        py.detach(move || transport.reconfigure_connect(endpoints))
            .map_err(|error| to_py_err(py, error))
    }

    fn on_rebuild(&self, py: Python<'_>, hook: Py<PyAny>) -> PyResult<Registration> {
        label_thread(py);
        validate_callable(py, &hook)?;
        let hook = rebuild_hook(hook);
        let registration = py.detach(|| self.inner.on_rebuild(hook));
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    fn on_rebuild_complete(&self, py: Python<'_>, hook: Py<PyAny>) -> PyResult<Registration> {
        label_thread(py);
        validate_callable(py, &hook)?;
        let hook = rebuild_hook(hook);
        let registration = py.detach(|| self.inner.on_rebuild_complete(hook));
        Ok(Registration {
            inner: Mutex::new(Some(registration)),
        })
    }

    fn session_health(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        label_thread(py);
        let health = py.detach(|| self.inner.session_health());
        Python::attach(|py| {
            let dict = PyDict::new(py);
            dict.set_item("state", format!("{:?}", health.state).to_lowercase())?;
            dict.set_item(
                "closed",
                matches!(health.state, mobe_transport::SessionState::Closed),
            )?;
            dict.set_item(
                "rebuilding",
                matches!(health.state, mobe_transport::SessionState::Rebuilding),
            )?;
            dict.set_item("rebuildingSinceMs", health.rebuilding_since_ms)?;
            dict.set_item(
                "degraded",
                matches!(health.state, mobe_transport::SessionState::Degraded),
            )?;
            dict.set_item("recoveryAttempts", health.recovery_attempts)?;
            dict.set_item("recoveryLastError", health.recovery_last_error)?;
            dict.set_item("generation", health.generation)?;
            let counters = PyDict::new(py);
            counters.set_item("zenoh_link_delete", health.counters.zenoh_link_delete)?;
            dict.set_item("counters", counters)?;
            Ok(dict.into_any().unbind())
        })
    }

    fn set_endpoint_peers(&self, py: Python<'_>, peers: std::collections::HashMap<String, String>) {
        label_thread(py);
        py.detach(|| self.inner.set_endpoint_peers(peers.into_iter().collect()));
    }

    fn link_diagnostic_counters<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        label_thread(py);
        link_counters_dict(py, py.detach(|| self.inner.link_diagnostic_counters()))
    }

    fn callback_overflow_count(&self, py: Python<'_>) -> u64 {
        py.detach(|| self.inner.callback_overflow_count())
    }

    fn query_overflow_count(&self, py: Python<'_>) -> u64 {
        py.detach(|| self.inner.query_overflow_count())
    }

    fn lock_holder(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        label_thread(py);
        let Some(holder) = py.detach(|| self.inner.lock_holder()) else {
            return Ok(None);
        };
        let dict = PyDict::new(py);
        dict.set_item("thread", current_python_name(py, &holder))?;
        dict.set_item(
            "role",
            match holder.role {
                mobe_transport::LockRole::Lock => "lock",
                mobe_transport::LockRole::Rebuild => "rebuild",
            },
        )?;
        let held = (holder.since.elapsed().as_secs_f64() * 1000.0).round() / 1000.0;
        dict.set_item("heldSeconds", held)?;
        dict.set_item("stack", python_stack(py, holder.python_thread)?)?;
        dict.set_item(
            "acquiredAt",
            holder.acquired_at.map(|site| site.to_string()),
        )?;
        Ok(Some(dict.into_any().unbind()))
    }

    fn query_status(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        label_thread(py);
        let values = py.detach(|| self.inner.query_status());
        let rows = values
            .into_iter()
            .map(|(active, capacity)| PyTuple::new(py, [active, capacity]))
            .collect::<PyResult<Vec<_>>>()?;
        Ok(PyTuple::new(py, rows)?.unbind().into_any())
    }

    fn set_event_sink(&self, py: Python<'_>, sink: Py<PyAny>) -> PyResult<()> {
        label_thread(py);
        validate_callable(py, &sink)?;
        let transport = Arc::clone(&self.inner);
        let sink = binding_event_sink(Some(sink), Arc::clone(&self.sink_phase));
        py.detach(move || transport.set_event_sink(sink));
        Ok(())
    }
}

fn transport_logger(py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
    PyModule::import(py, "logging")?.call_method1(
        "getLogger",
        ("mobe.core.edge.adapters.transport.transport.zenoh.transport",),
    )
}

fn query_callback_error(py: Python<'_>, key: &str, error: PyErr) -> TransportError {
    let log = || -> PyResult<()> {
        let code = error.get_type(py).name()?;
        transport_logger(py)?.call_method1(
            "error",
            ("orgfs query handler failed for %s (%s)", key, code),
        )?;
        Ok(())
    };
    let _ = log();
    TransportError::Native(error.to_string())
}

/// Resolve the Python thread's current name at read time: a label recorded
/// when the holder first called in would go stale if the thread was renamed.
/// One ``threading._active`` lookup, with the recorded name as the fallback.
fn current_python_name(py: Python<'_>, holder: &mobe_transport::LockHolder) -> String {
    let Some(ident) = holder.python_thread else {
        return holder.thread.clone();
    };
    let current = py
        .import("threading")
        .and_then(|threading| threading.getattr("_active"))
        .and_then(|active| active.get_item(ident))
        .and_then(|thread| thread.getattr("name"))
        .and_then(|name| name.extract::<String>());
    current.unwrap_or_else(|_| holder.thread.clone())
}

const SINK_IDLE: u8 = 0;
const SINK_LOGGER: u8 = 1;
const SINK_CALLABLE: u8 = 2;

fn binding_event_sink(
    sink: Option<Py<PyAny>>,
    phase: Arc<std::sync::atomic::AtomicU8>,
) -> EventSink {
    Arc::new(move |event| {
        gate_transport_thread();
        phase.store(SINK_IDLE, Ordering::Release);
        let _ = crate::gate::attach(|py| -> PyResult<()> {
            let name = event_name(&event);
            let fields = PyDict::new(py);
            if let TransportEvent::Diagnostic {
                fields: diagnostic_fields,
                ..
            } = &event
            {
                for (key, value) in diagnostic_fields {
                    match value {
                        mobe_transport::DiagnosticValue::Text(text) => {
                            fields.set_item(*key, text)?
                        }
                        mobe_transport::DiagnosticValue::Strings(items) => {
                            fields.set_item(*key, items)?
                        }
                        mobe_transport::DiagnosticValue::Integer(number) => {
                            fields.set_item(*key, number)?
                        }
                        mobe_transport::DiagnosticValue::Missing => {
                            fields.set_item(*key, py.None())?
                        }
                    }
                }
                phase.store(SINK_LOGGER, Ordering::Release);
                log_diagnostic(py, name, &fields);
                phase.store(SINK_IDLE, Ordering::Release);
            }
            if let TransportEvent::PutSlow {
                key,
                elapsed_seconds,
                threshold_seconds,
            } = event
            {
                fields.set_item("key", &key)?;
                fields.set_item("elapsedSeconds", elapsed_seconds)?;
                fields.set_item("thresholdSeconds", threshold_seconds)?;
                let extra = fields.copy()?;
                extra.set_item("event", name)?;
                let kwargs = PyDict::new(py);
                kwargs.set_item("extra", extra)?;
                phase.store(SINK_LOGGER, Ordering::Release);
                let _ = transport_logger(py).and_then(|logger| {
                    logger.call_method(
                        "warning",
                        (
                            "zenoh.put.slow %s took %.1fs (threshold %.1fs)",
                            key,
                            elapsed_seconds,
                            threshold_seconds,
                        ),
                        Some(&kwargs),
                    )
                });
                phase.store(SINK_IDLE, Ordering::Release);
            }
            if let Some(sink) = &sink {
                phase.store(SINK_CALLABLE, Ordering::Release);
                let result = sink.bind(py).call1((name, fields));
                phase.store(SINK_IDLE, Ordering::Release);
                result?;
            }
            Ok(())
        });
    })
}

fn link_counters_dict(py: Python<'_>, counters: LinkCounters) -> PyResult<Bound<'_, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("map_peer_remap", counters.map_peer_remap)?;
    dict.set_item("zenoh_link_delete", counters.zenoh_link_delete)?;
    Ok(dict)
}

fn reply_parts(item: &Bound<'_, PyAny>) -> PyResult<(String, Vec<u8>)> {
    let mut parts = item.try_iter()?;
    let expected_pair = || PyTypeError::new_err("query reply must contain a key and a payload");
    let key = parts.next().transpose()?.ok_or_else(expected_pair)?;
    let payload = parts.next().transpose()?.ok_or_else(expected_pair)?;
    if parts.next().transpose()?.is_some() {
        return Err(expected_pair());
    }
    Ok((key.str()?.extract()?, reply_payload(&payload)?))
}

fn reply_payload(payload: &Bound<'_, PyAny>) -> PyResult<Vec<u8>> {
    if let Ok(bytes) = payload.cast::<PyBytes>() {
        return Ok(bytes.as_bytes().to_vec());
    }
    if let Ok(text) = payload.cast::<PyString>() {
        return Ok(text.to_str()?.as_bytes().to_vec());
    }
    match payload.getattr("__bytes__") {
        Ok(convert) => Ok(convert.call0()?.cast::<PyBytes>()?.as_bytes().to_vec()),
        Err(error) if error.is_instance_of::<PyAttributeError>(payload.py()) => payload.extract(),
        Err(error) => Err(error),
    }
}

fn validate_callable(py: Python<'_>, callback: &Py<PyAny>) -> PyResult<()> {
    if callback.bind(py).is_callable() {
        Ok(())
    } else {
        Err(PyTypeError::new_err("callback must be callable"))
    }
}

fn event_name(event: &TransportEvent) -> &'static str {
    match event {
        TransportEvent::SessionOpened => "zenoh.session.opened",
        TransportEvent::SessionClosed => "zenoh.session.closed",
        TransportEvent::SessionRebuilt => "zenoh.session.rebuilt",
        TransportEvent::SessionReopened => "zenoh.session.reopened",
        TransportEvent::SessionReplayFailed => "zenoh.session.replay_failed",
        TransportEvent::LinkEvent => "zenoh.link.event",
        TransportEvent::MapPeerRemap => "zenoh.forwarding.map_peer_remap",
        TransportEvent::DiagnosticUnavailable => "zenoh.diagnostic.unavailable",
        TransportEvent::DiagnosticDropped => "zenoh.diagnostic.dropped",
        TransportEvent::SubscriberOverflow => "zenoh.subscriber.overflow",
        TransportEvent::SubscriberCallbackFailed => "zenoh.subscriber.callback_failed",
        TransportEvent::QueryableOverflow => "zenoh.queryable.overflow",
        TransportEvent::QueryableCallbackFailed => "zenoh.queryable.callback_failed",
        TransportEvent::QueryableDropFailed => "zenoh.queryable.drop_failed",
        TransportEvent::QueryableRetireFailed => "zenoh.queryable.retire_failed",
        TransportEvent::LockWaitExceeded => "zenoh.lock.wait_exceeded",
        TransportEvent::PutSlow { .. } => "zenoh.put.slow",
        TransportEvent::Diagnostic { name, .. } => name,
    }
}

/// Log a diagnostic event the way the Python transport logs it, then let the
/// sink see the same fields. Logging must never break event delivery.
fn log_diagnostic(py: Python<'_>, name: &str, fields: &Bound<'_, PyDict>) {
    let text = |key: &str| -> String {
        fields
            .get_item(key)
            .ok()
            .flatten()
            .and_then(|value| {
                value
                    .str()
                    .ok()
                    .map(|text| text.to_string_lossy().into_owned())
            })
            .unwrap_or_default()
    };
    let Some(message) = diagnostic_message(name, &text) else {
        return;
    };
    let logged = (|| -> PyResult<()> {
        let extra = fields.copy()?;
        extra.set_item("event", name)?;
        let kwargs = PyDict::new(py);
        kwargs.set_item("extra", extra)?;
        transport_logger(py)?.call_method("info", (message,), Some(&kwargs))?;
        Ok(())
    })();
    let _ = logged;
}

/// The log text of one diagnostic event, with Python's own wording. Every
/// name in ``mobe_transport::diagnostics::EVENT_NAMES`` has a format.
fn diagnostic_message(name: &str, text: &dyn Fn(&str) -> String) -> Option<String> {
    let message = match name {
        "zenoh.session.opened" => format!(
            "zenoh.session.opened zid={} listen={} connect={}",
            text("zid"),
            text("listen"),
            text("connect")
        ),
        "zenoh.session.closed" => format!(
            "zenoh.session.closed zid={} reason={}",
            text("zid"),
            text("reason")
        ),
        "zenoh.session.rebuilt" => format!(
            "zenoh.session.rebuilt zid={} listen={} connect={}",
            text("zid"),
            text("listen"),
            text("connect")
        ),
        "zenoh.link.event" | "zenoh.transport.event" => format!(
            "{name} kind={} zid={} src={} dst={}",
            text("kind"),
            text("zid"),
            text("src"),
            text("dst")
        ),
        "zenoh.forwarding.map_peer_remap" => format!(
            "zenoh.forwarding.map_peer_remap peer={} previous={} current={} count={}",
            text("peerNode"),
            text("previousEndpoint"),
            text("currentEndpoint"),
            text("mapPeerRemapCount")
        ),
        "zenoh.diagnostic.dropped" => {
            format!("zenoh.diagnostic.dropped count={}", text("count"))
        }
        "zenoh.diagnostic.unavailable" => format!(
            "zenoh.diagnostic.unavailable reason={} error={}",
            text("reason"),
            text("error")
        ),
        "zenoh.session.reopened" => format!(
            "zenoh.session.reopened zid={} attempts={}",
            text("zid"),
            text("attempts")
        ),
        "zenoh.session.replay_failed" => {
            format!("zenoh.session.replay_failed detail={}", text("detail"))
        }
        _ => return None,
    };
    Some(message)
}

#[cfg(test)]
mod diagnostic_log_tests {
    #[test]
    fn rebuild_hook_returns_when_the_exit_gate_is_closed() {
        use pyo3::prelude::*;

        if std::env::var_os("MOBE_TEST_CLOSED_REBUILD_GATE").is_none() {
            let status = std::process::Command::new(std::env::current_exe().unwrap())
                .arg("transport::diagnostic_log_tests::rebuild_hook_returns_when_the_exit_gate_is_closed")
                .arg("--exact")
                .env("MOBE_TEST_CLOSED_REBUILD_GATE", "1")
                .status()
                .unwrap();
            assert!(status.success());
            return;
        }
        Python::initialize();
        let hook = Python::attach(|py| super::rebuild_hook(py.None()));
        let (entered, finished) = std::sync::mpsc::channel();
        crate::gate::close_for_test();
        let worker = std::thread::spawn(move || {
            hook();
            entered.send(()).unwrap();
        });
        let answer = finished.recv_timeout(std::time::Duration::from_secs(1));
        crate::gate::reopen_for_test();
        if answer.is_ok() {
            worker.join().unwrap();
        }
        assert_eq!(answer, Ok(()));
    }

    #[test]
    fn every_diagnostic_name_has_a_log_format() {
        for name in mobe_transport::diagnostics::EVENT_NAMES {
            assert!(
                super::diagnostic_message(name, &|_| "x".to_owned()).is_some(),
                "no log format for {name}"
            );
        }
    }

    #[test]
    fn recovery_formats_match_the_python_transport() {
        let fields = |key: &str| {
            match key {
                "zid" => "zid-1",
                "attempts" => "2",
                "detail" => "boom",
                _ => "",
            }
            .to_owned()
        };
        assert_eq!(
            super::diagnostic_message("zenoh.session.reopened", &fields).as_deref(),
            Some("zenoh.session.reopened zid=zid-1 attempts=2")
        );
        assert_eq!(
            super::diagnostic_message("zenoh.session.replay_failed", &fields).as_deref(),
            Some("zenoh.session.replay_failed detail=boom")
        );
    }
}

fn to_py_err(py: Python<'_>, error: TransportError) -> PyErr {
    match error {
        TransportError::Closed => TransportClosed::new_err("session closed"),
        TransportError::Timeout
        | TransportError::RebuildQueryDrainTimeout
        | TransportError::CloseQueryDrainTimeout => TransportTimeout::new_err(error.to_string()),
        TransportError::Overloaded => TransportOverloaded::new_err("transport overloaded"),
        TransportError::KeyRejected => TransportKeyRejected::new_err("transport key rejected"),
        TransportError::ConfigInvalid(message) => TransportConfigInvalid::new_err(message),
        TransportError::Native(message) => TransportNativeError::new_err(message),
        TransportError::Noted { error, note } => {
            let result = to_py_err(py, *error);
            let _ = result.add_note(py, note);
            result
        }
    }
}
