// One diagnostics hub per transport, shared by every session it opens.
//
// The counters are the transport's, not a generation's: a rebuild must not
// reset them, and an explicit empty peer mapping reaches a new session too.
// The hub lives beside the session owner and is handed to each session the
// factory opens, exactly like the dropped-callback record. It is the only
// owner of the endpoint-to-peer mapping for real sessions.
//
// Every event goes into one queue in the order it happens, and only the
// hub's own thread calls the sink, holding no lock: no event is delivered on
// a caller's thread, so a sink can never wait on a lock its caller holds.
// The 1024 bound and the drop count apply to link and transport events only;
// session, remap, recovery and unavailable events are never dropped, as the
// Python transport never drops them. A drop report precedes the next event.
//
// The sink is supplied at construction, before the first session opens and
// its listeners are declared, so no event needs a replay and the binding can
// log even without a Python callable. Each queued event carries the sink that
// was current when it was accepted: a later setter replaces the sink for
// later events only, so no queued initial opened can reach a later sink as a
// stale replay, and the replaced sink is dropped outside the lock.
//
// Close is a drain, not a discard: admission ends and the end marker is set
// under the queue mutex, the worker delivers everything before the marker and
// then exits. The caller shares one absolute deadline with the other close
// steps; if the worker has not ended by then, stop returns Timeout and keeps
// the handle so a retry can finish the wait. A close called from the sink
// itself never joins its own thread. A worker that cannot be spawned fails
// the transport's construction instead of running silently undrained.
use std::collections::{HashSet, VecDeque};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use super::{DiagnosticEvent, LinkDiagnostics, LinkEvent, LinkIdentity, LinkKind};
use crate::{DiagnosticValue, EventSink, LinkCounters, TransportError, TransportEvent, TransportResult};

const CAPACITY: usize = 1024;
const POLL: Duration = Duration::from_millis(100);

pub struct DiagnosticHub {
    state: Mutex<HubState>,
    wake: Condvar,
    links: Mutex<LinkDiagnostics>,
    announced: Mutex<HashSet<String>>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

#[derive(Default)]
struct HubState {
    queue: VecDeque<Queued>,
    dropped: u64,
    buffered: usize,
    ended: bool,
    done: bool,
    sink: Option<EventSink>,
}

struct Queued {
    event: TransportEvent,
    bounded: bool,
    sink: Option<EventSink>,
}

impl DiagnosticHub {
    pub fn new(sink: Option<EventSink>) -> TransportResult<Arc<Self>> {
        let hub = Arc::new(Self {
            state: Mutex::new(HubState {
                sink,
                ..HubState::default()
            }),
            wake: Condvar::new(),
            links: Mutex::new(LinkDiagnostics::new(usize::MAX)),
            announced: Mutex::new(HashSet::new()),
            worker: Mutex::new(None),
        });
        let weak = Arc::downgrade(&hub);
        let worker = thread::Builder::new()
            .name("mobe-zenoh-events".to_owned())
            .spawn(move || drain(weak))
            .map_err(|error| {
                TransportError::Native(format!("could not start diagnostics drain worker: {error}"))
            })?;
        *lock(&hub.worker) = Some(worker);
        Ok(hub)
    }

    /// Replace the sink for later events. Nothing is replayed, and the old
    /// sink is dropped after the lock is released.
    pub(crate) fn set_sink(&self, sink: EventSink) {
        let previous = lock(&self.state).sink.replace(sink);
        drop(previous);
    }

    pub(crate) fn counters(&self) -> LinkCounters {
        let links = lock(&self.links);
        LinkCounters {
            map_peer_remap: links.map_peer_remap_count(),
            zenoh_link_delete: links.zenoh_link_delete_count(),
        }
    }

    pub(crate) fn set_endpoint_peers(&self, peers: Vec<(String, String)>) {
        let events = {
            let mut links = lock(&self.links);
            links.set_endpoint_peers(peers);
            links.drain()
        };
        for event in events {
            self.dispatch(event);
        }
    }

    pub(crate) fn link_put(&self, identity: LinkIdentity) {
        let events = {
            let mut links = lock(&self.links);
            links.record_put(identity, Instant::now());
            links.drain()
        };
        for event in events {
            self.dispatch(event);
        }
    }

    pub(crate) fn link_delete(&self, identity: LinkIdentity, close_reason: Option<String>) {
        let events = {
            let mut links = lock(&self.links);
            links.record_delete(identity, Instant::now(), None, close_reason.as_deref());
            links.drain()
        };
        for event in events {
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
        let failed = {
            let mut links = lock(&self.links);
            links.listener_failed("declare_failed");
            !links.drain().is_empty()
        };
        if failed {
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

    /// Queue ``closed`` for a session once, however often close is retried or
    /// a rebuild races it. ``key`` identifies the session, not the reason.
    pub(crate) fn session_closed_once(&self, key: &str, zid: &str, reason: &str) {
        if !lock(&self.announced).insert(key.to_owned()) {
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

    /// End admission, deliver everything accepted so far, and join the worker
    /// within ``end``. A timeout keeps the handle for a retry.
    pub(crate) fn stop(&self, end: Instant) -> TransportResult<()> {
        {
            let mut state = lock(&self.state);
            state.ended = true;
            self.wake.notify_all();
        }
        let on_worker = lock(&self.worker)
            .as_ref()
            .is_some_and(|worker| worker.thread().id() == thread::current().id());
        if on_worker {
            return Ok(());
        }
        let mut state = lock(&self.state);
        while !state.done {
            let (next, waited) = self
                .wake
                .wait_timeout(state, crate::deadline::remaining(end)?)
                .unwrap_or_else(PoisonError::into_inner);
            state = next;
            if waited.timed_out() && !state.done {
                return Err(TransportError::Timeout);
            }
        }
        drop(state);
        if let Some(worker) = lock(&self.worker).take() {
            let _ = worker.join();
        }
        Ok(())
    }

    fn offer(&self, event: TransportEvent, bounded: bool) {
        {
            let mut state = lock(&self.state);
            if state.ended {
                return;
            }
            if bounded && state.buffered >= CAPACITY {
                state.dropped += 1;
                return;
            }
            if bounded {
                state.buffered += 1;
            }
            let sink = state.sink.clone();
            state.queue.push_back(Queued { event, bounded, sink });
        }
        self.wake.notify_one();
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

    fn deliver(&self, queued: &Queued, event: TransportEvent) {
        if let Some(sink) = queued.sink.as_ref() {
            sink(event);
        }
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

fn drain(weak: Weak<DiagnosticHub>) {
    loop {
        let Some(hub) = weak.upgrade() else {
            return;
        };
        let (event, dropped, done) = {
            let mut state = lock(&hub.state);
            loop {
                if !state.queue.is_empty() || state.ended {
                    break;
                }
                let (waited, _) = hub
                    .wake
                    .wait_timeout(state, POLL)
                    .unwrap_or_else(PoisonError::into_inner);
                state = waited;
            }
            let event = state.queue.pop_front();
            if let Some(queued) = event.as_ref() {
                if queued.bounded {
                    state.buffered = state.buffered.saturating_sub(1);
                }
            }
            let dropped = if event.is_some() {
                std::mem::take(&mut state.dropped)
            } else {
                0
            };
            let done = state.ended && state.queue.is_empty();
            if done {
                state.done = true;
            }
            (event, dropped, done)
        };
        if let Some(queued) = event {
            if dropped > 0 {
                hub.deliver(
                    &queued,
                    TransportEvent::Diagnostic {
                        name: "zenoh.diagnostic.dropped",
                        fields: vec![("count", DiagnosticValue::Integer(dropped as i64))],
                    },
                );
            }
            hub.deliver(&queued, queued.event.clone());
        }
        if done {
            hub.wake.notify_all();
            return;
        }
    }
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
        hub.stop(Instant::now() + Duration::from_secs(5)).unwrap();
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
        hub.session_closed_once("key", "zid", "transport-close");
        let stopping = Arc::clone(&hub);
        let stopper = thread::spawn(move || stopping.stop(Instant::now() + Duration::from_secs(5)));
        leave.send(()).unwrap();
        stopper.join().unwrap().unwrap();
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
            hub.stop(Instant::now() + Duration::from_millis(20)).is_err(),
            "a parked sink makes the first stop time out"
        );
        leave.send(()).unwrap();
        hub.stop(Instant::now() + Duration::from_secs(5)).unwrap();
        assert_eq!(
            names(&seen),
            vec!["zenoh.transport.event", "zenoh.transport.event"],
            "a retry finishes the drain the first stop could not"
        );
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
        hub.stop(Instant::now() + Duration::from_secs(5)).unwrap();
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
