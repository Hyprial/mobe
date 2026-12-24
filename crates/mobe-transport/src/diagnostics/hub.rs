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
mod tests {
    use std::sync::atomic::{AtomicBool, Ordering as AtomicOrdering};
    use std::sync::mpsc;
    use std::thread::ThreadId;

    use super::*;

    type Seen = Arc<Mutex<Vec<(ThreadId, TransportEvent)>>>;

    fn names(seen: &Seen) -> Vec<&'static str> {
        lock(seen)
            .iter()
            .map(|(_, event)| match event {
                TransportEvent::Diagnostic { name, .. } => *name,
                _ => "other",
            })
            .collect()
    }

    fn wait_for(what: &str, condition: impl Fn() -> bool) {
        let end = Instant::now() + Duration::from_secs(10);
        while !condition() {
            assert!(Instant::now() < end, "{what} was not reached in time");
            thread::sleep(Duration::from_millis(1));
        }
    }

    fn parked_sink(seen: &Seen) -> (EventSink, mpsc::Receiver<()>, mpsc::Sender<()>) {
        let (entered, entered_rx) = mpsc::channel();
        let (leave, leave_rx) = mpsc::channel();
        let first = AtomicBool::new(true);
        let leave_rx = Mutex::new(leave_rx);
        let sink_seen = Arc::clone(seen);
        let sink = Arc::new(move |event: TransportEvent| {
            lock(&sink_seen).push((thread::current().id(), event));
            if !first.swap(false, AtomicOrdering::SeqCst) {
                return;
            }
            entered.send(()).unwrap();
            lock(&leave_rx).recv().unwrap();
        });
        (sink, entered_rx, leave)
    }

    fn plain_sink(seen: &Seen) -> EventSink {
        let sink_seen = Arc::clone(seen);
        Arc::new(move |event| lock(&sink_seen).push((thread::current().id(), event)))
    }

    #[test]
    fn every_event_is_delivered_on_one_worker_thread_in_order() {
        let hub = DiagnosticHub::new(None).unwrap();
        let seen = Seen::default();
        hub.set_sink(plain_sink(&seen));
        hub.session_opened("zid", &crate::TransportConfig::default(), "initial");
        hub.set_endpoint_peers(vec![("node".to_owned(), "tcp/one:1".to_owned())]);
        hub.set_endpoint_peers(vec![("node".to_owned(), "tcp/two:2".to_owned())]);
        hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
        wait_for("the last event", || {
            names(&seen).contains(&"zenoh.transport.event")
        });
        hub.stop(Instant::now() + Duration::from_secs(5));
        assert_eq!(
            names(&seen),
            vec![
                "zenoh.session.opened",
                "zenoh.forwarding.map_peer_remap",
                "zenoh.transport.event"
            ],
            "events keep the order they happened in"
        );
        let caller = thread::current().id();
        let threads = lock(&seen)
            .iter()
            .map(|(thread, _)| *thread)
            .collect::<std::collections::HashSet<_>>();
        assert_eq!(threads.len(), 1, "one delivering thread: {threads:?}");
        assert!(!threads.contains(&caller), "never the caller's thread");
    }

    #[test]
    fn stop_delivers_every_event_queued_before_it() {
        let hub = DiagnosticHub::new(None).unwrap();
        let seen = Seen::default();
        let (sink, entered, leave) = parked_sink(&seen);
        hub.set_sink(sink);
        hub.transport_event("put", "first".to_owned(), "peer".to_owned());
        entered.recv_timeout(Duration::from_secs(5)).unwrap();
        for _ in 0..5 {
            hub.transport_event("put", "queued".to_owned(), "peer".to_owned());
        }
        hub.session_closed(&std::sync::atomic::AtomicBool::new(false), "zid", "transport-close");
        let stopping = Arc::clone(&hub);
        let stopper = thread::spawn(move || stopping.stop(Instant::now() + Duration::from_secs(5)));
        leave.send(()).unwrap();
        stopper.join().unwrap();
        let mut expected = vec!["zenoh.transport.event"; 6];
        expected.push("zenoh.session.closed");
        assert_eq!(
            names(&seen),
            expected,
            "stop drains what was accepted before it, in order"
        );
    }

    #[test]
    fn a_stop_that_cannot_finish_can_be_retried() {
        let hub = DiagnosticHub::new(None).unwrap();
        let seen = Seen::default();
        let (sink, entered, leave) = parked_sink(&seen);
        hub.set_sink(sink);
        hub.transport_event("put", "first".to_owned(), "peer".to_owned());
        entered.recv_timeout(Duration::from_secs(5)).unwrap();
        hub.transport_event("put", "second".to_owned(), "peer".to_owned());
        assert!(
            !hub.stop(Instant::now() + Duration::from_millis(20)),
            "a parked sink leaves the worker unfinished, without failing the close"
        );
        leave.send(()).unwrap();
        hub.stop(Instant::now() + Duration::from_secs(5));
        assert_eq!(
            names(&seen),
            vec!["zenoh.transport.event", "zenoh.transport.event"],
            "a retry finishes the drain the first stop could not"
        );
    }


    #[test]
    fn a_panicking_sink_loses_only_that_event() {
        let hub = DiagnosticHub::new(None).unwrap();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink_seen = Arc::clone(&seen);
        let calls = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let sink_calls = Arc::clone(&calls);
        hub.set_sink(Arc::new(move |event| {
            if sink_calls.fetch_add(1, std::sync::atomic::Ordering::SeqCst) == 0 {
                panic!("injected sink panic");
            }
            if let TransportEvent::Diagnostic { name, .. } = event {
                sink_seen.lock().unwrap().push(name);
            }
        }));
        hub.session_opened("one", &crate::TransportConfig::default(), "initial");
        hub.session_opened("two", &crate::TransportConfig::default(), "initial");
        hub.stop(Instant::now() + Duration::from_secs(5));
        assert_eq!(
            seen.lock().unwrap().as_slice(),
            ["zenoh.session.opened"],
            "the event after the panic is still delivered"
        );
    }

    #[test]
    fn a_drop_report_keeps_its_position_and_its_old_sink() {
        let hub = DiagnosticHub::new(None).unwrap();
        let first = Arc::new(Mutex::new(Vec::new()));
        let second = Arc::new(Mutex::new(Vec::new()));
        let release = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let entered = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let sink_release = Arc::clone(&release);
        let sink_entered = Arc::clone(&entered);
        hub.set_sink(parking_sink(&first, sink_entered, sink_release));
        hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
        wait_for_sink(&entered);
        for _ in 0..CAPACITY {
            hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
        }
        hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
        let second_seen = Arc::clone(&second);
        hub.set_sink(Arc::new(move |event| {
            if let TransportEvent::Diagnostic { name, .. } = event {
                second_seen.lock().unwrap().push(name);
            }
        }));
        release.store(true, std::sync::atomic::Ordering::SeqCst);
        let end = Instant::now() + Duration::from_secs(5);
        while first.lock().unwrap().len() < CAPACITY + 2 {
            assert!(Instant::now() < end, "the old sink never finished its backlog");
            thread::sleep(Duration::from_millis(1));
        }
        hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
        hub.stop(Instant::now() + Duration::from_secs(5));
        let first = first.lock().unwrap().clone();
        assert_eq!(
            first.last(),
            Some(&"zenoh.diagnostic.dropped"),
            "the report is the old sink's last message, after the backlog: {first:?}"
        );
        assert_eq!(first.len(), CAPACITY + 2, "{first:?}");
        assert!(
            !second.lock().unwrap().contains(&"zenoh.diagnostic.dropped"),
            "the new sink does not inherit the old sink's loss"
        );
        assert_eq!(second.lock().unwrap().len(), 1);
    }

    fn parking_sink(
        seen: &Arc<Mutex<Vec<&'static str>>>,
        entered: Arc<std::sync::atomic::AtomicBool>,
        release: Arc<std::sync::atomic::AtomicBool>,
    ) -> EventSink {
        let seen = Arc::clone(seen);
        Arc::new(move |event| {
            entered.store(true, std::sync::atomic::Ordering::SeqCst);
            while !release.load(std::sync::atomic::Ordering::SeqCst) {
                thread::sleep(Duration::from_millis(1));
            }
            if let TransportEvent::Diagnostic { name, .. } = event {
                seen.lock().unwrap().push(name);
            }
        })
    }

    fn wait_for_sink(entered: &std::sync::atomic::AtomicBool) {
        let end = Instant::now() + Duration::from_secs(5);
        while !entered.load(std::sync::atomic::Ordering::SeqCst) {
            assert!(Instant::now() < end, "the sink was never entered");
            thread::sleep(Duration::from_millis(1));
        }
    }


    #[test]
    fn dropping_the_hub_flushes_the_drop_report_and_releases_the_sink() {
        struct Marker;
        let marker = Arc::new(Marker);
        let weak = Arc::downgrade(&marker);
        let sink_marker = Arc::clone(&marker);
        let seen = Arc::new(Mutex::new(Vec::new()));
        let entered = Arc::new(AtomicBool::new(false));
        let release = Arc::new(AtomicBool::new(false));
        {
            let hub = DiagnosticHub::new(None).unwrap();
            hub.set_sink(Arc::new({
                let seen = Arc::clone(&seen);
                let entered = Arc::clone(&entered);
                let release = Arc::clone(&release);
                move |event| {
                    entered.store(true, AtomicOrdering::SeqCst);
                    while !release.load(AtomicOrdering::SeqCst) {
                        thread::sleep(Duration::from_millis(1));
                    }
                    let _ = &sink_marker;
                    if let TransportEvent::Diagnostic { name, .. } = event {
                        seen.lock().unwrap().push(name);
                    }
                }
            }));
            hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
            wait_for_sink(&entered);
            for _ in 0..=CAPACITY {
                hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
            }
        }
        drop(marker);
        release.store(true, AtomicOrdering::SeqCst);
        let end = Instant::now() + Duration::from_secs(5);
        while weak.upgrade().is_some() {
            assert!(Instant::now() < end, "an implicit drop kept the sink alive");
            thread::sleep(Duration::from_millis(1));
        }
        let seen = seen.lock().unwrap().clone();
        assert_eq!(
            seen.last(),
            Some(&"zenoh.diagnostic.dropped"),
            "the pending loss is reported before the channel ends: {seen:?}"
        );
        assert_eq!(seen.len(), CAPACITY + 2, "{seen:?}");
    }

    #[test]
    fn completion_is_signalled_after_the_sink_is_released() {
        struct Marker(Arc<AtomicBool>);
        impl Drop for Marker {
            fn drop(&mut self) {
                self.0.store(true, AtomicOrdering::SeqCst);
            }
        }
        let released = Arc::new(AtomicBool::new(false));
        let marker = Marker(Arc::clone(&released));
        let hub = DiagnosticHub::new(Some(Arc::new(move |_| {
            let _ = &marker;
        })))
        .unwrap();
        hub.session_opened("zid", &crate::TransportConfig::default(), "initial");
        assert!(hub.stop(Instant::now() + Duration::from_secs(5)));
        assert!(
            released.load(AtomicOrdering::SeqCst),
            "completion came before the sink was dropped"
        );
    }

    #[test]
    fn overflow_and_callback_failures_share_the_bounded_capacity() {
        let hub = DiagnosticHub::new(None).unwrap();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let entered = Arc::new(AtomicBool::new(false));
        let release = Arc::new(AtomicBool::new(false));
        hub.set_sink(parking_sink(&seen, Arc::clone(&entered), Arc::clone(&release)));
        hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
        wait_for_sink(&entered);
        for index in 0..CAPACITY {
            if index % 2 == 0 {
                hub.offer(TransportEvent::SubscriberOverflow, true);
            } else {
                hub.offer(TransportEvent::QueryableCallbackFailed, true);
            }
        }
        hub.offer(TransportEvent::SubscriberCallbackFailed, true);
        hub.session_opened("zid", &crate::TransportConfig::default(), "initial");
        release.store(true, AtomicOrdering::SeqCst);
        assert!(hub.stop(Instant::now() + Duration::from_secs(5)));
        let seen = seen.lock().unwrap().clone();
        assert!(seen.contains(&"zenoh.session.opened"), "{seen:?}");
        assert!(seen.contains(&"zenoh.diagnostic.dropped"), "{seen:?}");
    }

    #[test]
    fn a_full_queue_reports_how_many_events_were_dropped() {
        let hub = DiagnosticHub::new(None).unwrap();
        let seen = Seen::default();
        let (sink, entered, leave) = parked_sink(&seen);
        hub.set_sink(sink);
        hub.transport_event("put", "first".to_owned(), "peer".to_owned());
        entered.recv_timeout(Duration::from_secs(5)).unwrap();
        for _ in 0..CAPACITY + 50 {
            hub.transport_event("put", "queued".to_owned(), "peer".to_owned());
        }
        leave.send(()).unwrap();
        wait_for("the last queued event", || {
            names(&seen)
                .iter()
                .filter(|name| **name == "zenoh.transport.event")
                .count()
                == CAPACITY + 1
        });
        hub.stop(Instant::now() + Duration::from_secs(5));
        let events = lock(&seen);
        let dropped = events
            .iter()
            .find_map(|(_, event)| match event {
                TransportEvent::Diagnostic { name, fields } if *name == "zenoh.diagnostic.dropped" => {
                    Some(fields.clone())
                }
                _ => None,
            })
            .expect("a dropped event is reported before the next delivered event");
        assert_eq!(
            dropped,
            vec![("count", DiagnosticValue::Integer(50))],
            "the queue held {CAPACITY} events and dropped the rest"
        );
        assert_eq!(
            events
                .iter()
                .filter(|(_, event)| matches!(event, TransportEvent::Diagnostic { name, .. } if *name == "zenoh.transport.event"))
                .count(),
            CAPACITY + 1,
            "the parked event and every queued event were delivered"
        );
    }
}
