// One diagnostics hub per transport: one queue, one thread, one sender.
//
// Every event of the transport goes through the channel, slow puts, overflow
// and callback failures included. Order is the order of sending under the one
// sender mutex; reopening a session creates neither a new queue nor a new
// thread. The hub owns the only Sender as ``Mutex<Option<Sender>>``: taking
// it out is the end marker, so the worker finishes the backlog and ends when
// the channel closes, and dropping the last hub owner does the same, also
// after a failed open. There is no polling and no reference from the worker
// back to the hub, so an idle worker can never keep the hub or a sink alive.
//
// Link, transport, overflow and callback-failure events share 1024 waiting
// places. Session, recovery, remap and unavailable events and slow puts are
// never dropped: the accepted trade-off is that a live transport whose sink
// is stuck for good keeps those few. The exact counters (dropped callbacks,
// dropped queries, link counters, event_count) never depend on the queue.
// A refused event is counted apart from those loss counters, and the count
// goes out as ``zenoh.diagnostic.dropped`` before the next accepted event,
// before a sink change (to the OLD sink) and before the end, including an
// implicit drop; the report and what follows it are sent in one step under
// the mutex. Sending never waits for capacity or for the consumer.
//
// Only ``mobe-zenoh-events`` calls a sink, holding no lock. A raising or
// panicking sink loses that one event; sink destruction sits inside the same
// panic boundary and outside every lock. Completion is signalled after the
// last delivery AND after the sink is released, on unwinding too, by a guard
// the worker owns together with the receiver and the current sink.
//
// Close follows Python's ``join_stopped``: once the native session is closed
// the transport is Closed, the sender is taken, and the closer waits at most
// one second or what is left of its deadline, whichever is less. A worker
// still busy then is reported as ``zenoh.thread.still_running`` by the
// binding and close returns success: no Timeout, no kept handle, no retry
// for this step. The event thread itself skips that wait. All earlier close
// steps keep their Timeout and retry behaviour.
//
// A sink stuck for good leaves one worker thread per closed transport, as
// Python's daemon threads do. There is deliberately NO cap and no refusal to
// open: diagnostics must never decide whether the transport works. The
// process-exit gate in the binding refuses new attaches after the
// interpreter starts exiting, so safety goes before the backlog; a callable
// already inside Python beyond the gate's grace is the documented limit.
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::{self, ThreadId};
use std::time::{Duration, Instant};

use super::{DiagnosticEvent, LinkDiagnostics, LinkEvent, LinkIdentity, LinkKind};
use crate::{DiagnosticValue, EventSink, LinkCounters, TransportError, TransportEvent, TransportResult};

const CAPACITY: usize = 1024;
const JOIN: Duration = Duration::from_secs(1);

enum Message {
    Event(TransportEvent, bool),
    SetSink(EventSink),
    Dropped(u64),
}

#[derive(Default)]
struct Completion {
    finished: Mutex<bool>,
    wake: Condvar,
}

pub struct DiagnosticHub {
    sender: Mutex<Option<Sender<Message>>>,
    links: Mutex<LinkDiagnostics>,
    pending: Arc<AtomicUsize>,
    dropped: AtomicU64,
    completion: Arc<Completion>,
    worker: ThreadId,
}

impl DiagnosticHub {
    pub fn new(sink: Option<EventSink>) -> TransportResult<Arc<Self>> {
        let (sender, receiver) = channel();
        let pending = Arc::new(AtomicUsize::new(0));
        let completion = Arc::new(Completion::default());
        let worker_pending = Arc::clone(&pending);
        let worker_completion = Arc::clone(&completion);
        let worker = thread::Builder::new()
            .name("mobe-zenoh-events".to_owned())
            .spawn(move || run(receiver, sink, worker_pending, worker_completion))
            .map_err(|error| {
                TransportError::Native(format!("could not start diagnostics drain worker: {error}"))
            })?;
        Ok(Arc::new(Self {
            sender: Mutex::new(Some(sender)),
            links: Mutex::new(LinkDiagnostics::new(usize::MAX)),
            pending,
            dropped: AtomicU64::new(0),
            completion,
            worker: worker.thread().id(),
        }))
    }

    /// A sink change is an entry in the queue, after a pending drop report.
    pub(crate) fn set_sink(&self, sink: EventSink) {
        let sender = lock(&self.sender);
        let Some(sender) = sender.as_ref() else {
            return;
        };
        self.flush_dropped(sender);
        let _ = sender.send(Message::SetSink(sink));
    }

    pub(crate) fn counters(&self) -> LinkCounters {
        let links = lock(&self.links);
        LinkCounters {
            map_peer_remap: links.map_peer_remap_count(),
            zenoh_link_delete: links.zenoh_link_delete_count(),
        }
    }

    pub(crate) fn set_endpoint_peers(&self, peers: Vec<(String, String)>) {
        let mut links = lock(&self.links);
        links.set_endpoint_peers(peers);
        for event in links.drain() {
            self.dispatch(event);
        }
    }

    pub(crate) fn link_put(&self, identity: LinkIdentity) {
        let mut links = lock(&self.links);
        links.record_put(identity, Instant::now());
        for event in links.drain() {
            self.dispatch(event);
        }
    }

    pub(crate) fn link_delete(&self, identity: LinkIdentity, close_reason: Option<String>) {
        let mut links = lock(&self.links);
        links.record_delete(identity, Instant::now(), None, close_reason.as_deref());
        for event in links.drain() {
            self.dispatch(event);
        }
    }

    pub(crate) fn transport_event(&self, kind: &'static str, zid: String, whatami: String) {
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.transport.event",
                fields: vec![
                    ("kind", DiagnosticValue::Text(kind.to_owned())),
                    ("zid", DiagnosticValue::Text(zid)),
                    ("whatami", DiagnosticValue::Text(whatami)),
                ],
            },
            true,
        );
    }

    pub(crate) fn listener_failed(&self, error: &str) {
        let mut links = lock(&self.links);
        links.listener_failed("declare_failed");
        if links.drain().is_empty() {
            return;
        }
        drop(links);
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.diagnostic.unavailable",
                fields: vec![
                    (
                        "reason",
                        DiagnosticValue::Text("declare_failed".to_owned()),
                    ),
                    ("error", DiagnosticValue::Text(error.to_owned())),
                ],
            },
            false,
        );
    }

    pub(crate) fn session_opened(&self, zid: &str, config: &crate::TransportConfig, reason: &str) {
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.session.opened",
                fields: opened_fields(zid.to_owned(), config, reason),
            },
            false,
        );
    }

    pub(crate) fn session_rebuilt(&self, zid: &str, config: &crate::TransportConfig) {
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.session.rebuilt",
                fields: vec![
                    ("zid", DiagnosticValue::Text(zid.to_owned())),
                    (
                        "listen",
                        DiagnosticValue::Strings(config.listen.clone()),
                    ),
                    (
                        "connect",
                        DiagnosticValue::Strings(config.connect.clone()),
                    ),
                ],
            },
            false,
        );
    }

    /// Claim this candidate's one ``closed`` report and send it in the same
    /// step. The flag belongs to the session candidate it describes, so no
    /// pointer, zid or generation can suppress another candidate's event.
    pub(crate) fn session_closed(&self, claimed: &AtomicBool, zid: &str, reason: &str) {
        if claimed.swap(true, Ordering::AcqRel) {
            return;
        }
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.session.closed",
                fields: vec![
                    ("zid", DiagnosticValue::Text(zid.to_owned())),
                    ("reason", DiagnosticValue::Text(reason.to_owned())),
                ],
            },
            false,
        );
    }

    pub(crate) fn session_reopened(&self, zid: &str, attempts: u64) {
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.session.reopened",
                fields: vec![
                    ("zid", DiagnosticValue::Text(zid.to_owned())),
                    ("attempts", DiagnosticValue::Integer(attempts as i64)),
                ],
            },
            false,
        );
    }

    pub(crate) fn session_replay_failed(&self, detail: String, error_type: &str) {
        self.offer(
            TransportEvent::Diagnostic {
                name: "zenoh.session.replay_failed",
                fields: vec![
                    ("detail", DiagnosticValue::Text(detail)),
                    ("errorType", DiagnosticValue::Text(error_type.to_owned())),
                ],
            },
            false,
        );
    }

    /// End admission and wait for the worker at most one second or the rest
    /// of ``end``. Returns whether the worker finished; a false answer is a
    /// warning, never an error, and the worker drains by itself.
    pub(crate) fn stop(&self, end: Instant) -> bool {
        self.disconnect();
        if thread::current().id() == self.worker {
            return true;
        }
        let deadline = end.min(Instant::now() + JOIN);
        let mut finished = lock(&self.completion.finished);
        while !*finished {
            let now = Instant::now();
            if now >= deadline {
                return false;
            }
            let (next, _) = self
                .completion
                .wake
                .wait_timeout(finished, deadline - now)
                .unwrap_or_else(PoisonError::into_inner);
            finished = next;
        }
        true
    }

    fn disconnect(&self) {
        let mut sender = lock(&self.sender);
        if let Some(sender) = sender.as_ref() {
            self.flush_dropped(sender);
        }
        sender.take();
    }

    pub(crate) fn offer(&self, event: TransportEvent, bounded: bool) {
        let sender = lock(&self.sender);
        let Some(sender) = sender.as_ref() else {
            return;
        };
        if bounded && self.pending.load(Ordering::Acquire) >= CAPACITY {
            self.dropped.fetch_add(1, Ordering::AcqRel);
            return;
        }
        self.flush_dropped(sender);
        if bounded {
            self.pending.fetch_add(1, Ordering::AcqRel);
        }
        if sender.send(Message::Event(event, bounded)).is_err() && bounded {
            self.pending.fetch_sub(1, Ordering::AcqRel);
        }
    }

    fn flush_dropped(&self, sender: &Sender<Message>) {
        let count = self.dropped.swap(0, Ordering::AcqRel);
        if count > 0 {
            let _ = sender.send(Message::Dropped(count));
        }
    }

    fn dispatch(&self, event: DiagnosticEvent) {
        match event {
            DiagnosticEvent::Link(link) => self.offer(link_event(link), true),
            DiagnosticEvent::MapPeerRemap {
                peer_node,
                previous_endpoint,
                current_endpoint,
                count,
            } => self.offer(
                TransportEvent::Diagnostic {
                    name: "zenoh.forwarding.map_peer_remap",
                    fields: vec![
                        ("peerNode", DiagnosticValue::Text(peer_node)),
                        ("previousEndpoint", DiagnosticValue::Text(previous_endpoint)),
                        ("currentEndpoint", DiagnosticValue::Text(current_endpoint)),
                        ("mapPeerRemapCount", DiagnosticValue::Integer(count as i64)),
                    ],
                },
                false,
            ),
            DiagnosticEvent::Unavailable { reason } => self.offer(
                TransportEvent::Diagnostic {
                    name: "zenoh.diagnostic.unavailable",
                    fields: vec![("reason", DiagnosticValue::Text(reason))],
                },
                false,
            ),
            DiagnosticEvent::Dropped { count } => self.offer(
                TransportEvent::Diagnostic {
                    name: "zenoh.diagnostic.dropped",
                    fields: vec![("count", DiagnosticValue::Integer(count as i64))],
                },
                false,
            ),
        }
    }
}

impl Drop for DiagnosticHub {
    fn drop(&mut self) {
        self.disconnect();
    }
}

fn opened_fields(
    zid: String,
    config: &crate::TransportConfig,
    reason: &str,
) -> Vec<(&'static str, DiagnosticValue)> {
    vec![
        ("zid", DiagnosticValue::Text(zid)),
        (
            "listen",
            DiagnosticValue::Strings(config.listen.clone()),
        ),
        (
            "connect",
            DiagnosticValue::Strings(config.connect.clone()),
        ),
        ("reason", DiagnosticValue::Text(reason.to_owned())),
    ]
}

fn run(
    receiver: std::sync::mpsc::Receiver<Message>,
    sink: Option<EventSink>,
    pending: Arc<AtomicUsize>,
    completion: Arc<Completion>,
) {
    let _finish = Finish(completion);
    let delivered = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let mut sink = sink;
        for message in receiver {
            match message {
                Message::SetSink(new) => {
                    let old = sink.replace(new);
                    release_sink(old);
                }
                Message::Dropped(count) => deliver(
                    &sink,
                    TransportEvent::Diagnostic {
                        name: "zenoh.diagnostic.dropped",
                        fields: vec![("count", DiagnosticValue::Integer(count as i64))],
                    },
                ),
                Message::Event(event, bounded) => {
                    if bounded {
                        pending.fetch_sub(1, Ordering::AcqRel);
                    }
                    deliver(&sink, event);
                }
            }
        }
        release_sink(sink);
    }));
    if delivered.is_err() {
        eprintln!("zenoh diagnostic worker ended after a sink panic");
    }
}

struct Finish(Arc<Completion>);

impl Drop for Finish {
    fn drop(&mut self) {
        *lock(&self.0.finished) = true;
        self.0.wake.notify_all();
    }
}

fn deliver(sink: &Option<EventSink>, event: TransportEvent) {
    if let Some(sink) = sink.as_ref() {
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| sink(event)));
    }
}

fn release_sink(sink: Option<EventSink>) {
    let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| drop(sink)));
}

fn link_event(event: LinkEvent) -> TransportEvent {
    let mut fields = vec![
        (
            "kind",
            DiagnosticValue::Text(
                match event.kind {
                    LinkKind::Put => "put",
                    LinkKind::Delete => "delete",
                }
                .to_owned(),
            ),
        ),
        ("zid", DiagnosticValue::Text(event.zid)),
        ("src", DiagnosticValue::Text(event.src)),
        ("dst", DiagnosticValue::Text(event.dst)),
        ("peerNode", text_or_missing(event.peer_node)),
        (
            "localEphemeralPort",
            port_or_missing(event.local_ephemeral_port),
        ),
        ("peerMapPort", port_or_missing(event.peer_map_port)),
    ];
    if event.kind == LinkKind::Delete {
        fields.push(("reason", text_or_missing(event.reason)));
        fields.push((
            "ageMs",
            event
                .age_ms
                .map(|age| DiagnosticValue::Integer(age as i64))
                .unwrap_or(DiagnosticValue::Missing),
        ));
        fields.push((
            "zenohLinkDeleteCount",
            DiagnosticValue::Integer(event.zenoh_link_delete_count as i64),
        ));
        fields.push((
            "mapPeerRemapCount",
            DiagnosticValue::Integer(event.map_peer_remap_count as i64),
        ));
    }
    TransportEvent::Diagnostic {
        name: "zenoh.link.event",
        fields,
    }
}

fn text_or_missing(value: Option<String>) -> DiagnosticValue {
    value.map_or(DiagnosticValue::Missing, DiagnosticValue::Text)
}

fn port_or_missing(value: Option<u16>) -> DiagnosticValue {
    value.map_or(DiagnosticValue::Missing, |port| {
        DiagnosticValue::Integer(i64::from(port))
    })
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

#[cfg(test)]
mod tests;
