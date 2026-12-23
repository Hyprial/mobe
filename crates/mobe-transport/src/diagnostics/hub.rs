// One diagnostics hub per transport, shared by every session it opens.
//
// The counters are the transport's, not a generation's: a rebuild must not
// reset them, and an explicit empty peer mapping reaches a new session too.
// The hub therefore lives beside the session owner and is handed to each
// session the factory opens, exactly like the dropped-callback record.
//
// Zenoh's listener callbacks only do bookkeeping and a bounded, non-blocking
// hand-off; they never call a sink. A drain thread named like the Python
// transport's delivers queued events without holding any hub lock, so a slow
// Python sink cannot block a Zenoh callback or the owner lock. Session events
// (opened, closed, rebuilt) and peer remaps are emitted synchronously on the
// calling thread, as the Python transport emits them, because their order
// against the close or rebuild that caused them is what a reader relies on.
//
// Closing keeps its deadline: stopping the drain thread is a bounded join,
// and a thread still stuck in a sink is detached rather than waited on.
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use super::{DiagnosticEvent, LinkDiagnostics, LinkEvent, LinkIdentity, LinkKind};
use crate::{DiagnosticValue, EventSink, LinkCounters, TransportEvent};

const CAPACITY: usize = 1024;
const POLL: Duration = Duration::from_millis(100);

pub struct DiagnosticHub {
    links: Mutex<LinkDiagnostics>,
    outbound: Mutex<Outbound>,
    wake: Condvar,
    sink: Mutex<Option<EventSink>>,
    pending_opened: Mutex<Option<Vec<(&'static str, DiagnosticValue)>>>,
    stop: AtomicBool,
    worker: Mutex<Option<JoinHandle<()>>>,
}

#[derive(Default)]
struct Outbound {
    events: VecDeque<TransportEvent>,
    dropped: u64,
}

impl DiagnosticHub {
    pub(crate) fn new() -> Arc<Self> {
        let hub = Arc::new(Self {
            links: Mutex::new(LinkDiagnostics::new(CAPACITY)),
            outbound: Mutex::new(Outbound::default()),
            wake: Condvar::new(),
            sink: Mutex::new(None),
            pending_opened: Mutex::new(None),
            stop: AtomicBool::new(false),
            worker: Mutex::new(None),
        });
        let weak = Arc::downgrade(&hub);
        let worker = thread::Builder::new()
            .name("mobe-zenoh-events".to_owned())
            .spawn(move || drain(weak));
        *lock(&hub.worker) = worker.ok();
        hub
    }

    /// Install the sink. ``replay_pending`` delivers the initial
    /// ``zenoh.session.opened`` to the first real sink exactly once; the
    /// binding's logging-only sink must not consume it.
    pub(crate) fn set_sink(&self, sink: EventSink, replay_pending: bool) {
        *lock(&self.sink) = Some(sink);
        if replay_pending {
            let pending = lock(&self.pending_opened).take();
            if let Some(fields) = pending {
                self.emit("zenoh.session.opened", fields);
            }
        }
    }

    pub(crate) fn arm_initial_opened(&self, zid: String, config: &crate::TransportConfig) {
        *lock(&self.pending_opened) = Some(opened_fields(zid, config, "initial"));
    }

    pub(crate) fn session_opened(&self, zid: &str, config: &crate::TransportConfig, reason: &str) {
        self.emit(
            "zenoh.session.opened",
            opened_fields(zid.to_owned(), config, reason),
        );
    }

    pub(crate) fn session_rebuilt(&self, zid: &str, config: &crate::TransportConfig) {
        self.emit(
            "zenoh.session.rebuilt",
            vec![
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
        );
    }

    pub(crate) fn session_closed(&self, zid: &str, reason: &str) {
        self.emit(
            "zenoh.session.closed",
            vec![
                ("zid", DiagnosticValue::Text(zid.to_owned())),
                ("reason", DiagnosticValue::Text(reason.to_owned())),
            ],
        );
    }

    pub(crate) fn emit(&self, name: &'static str, fields: Vec<(&'static str, DiagnosticValue)>) {
        self.deliver(TransportEvent::Diagnostic { name, fields });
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
        self.offer(TransportEvent::Diagnostic {
            name: "zenoh.transport.event",
            fields: vec![
                ("kind", DiagnosticValue::Text(kind.to_owned())),
                ("zid", DiagnosticValue::Text(zid)),
                ("whatami", DiagnosticValue::Text(whatami)),
            ],
        });
    }

    pub(crate) fn listener_failed(&self, error: &str) {
        let failed = {
            let mut links = lock(&self.links);
            links.listener_failed("declare_failed");
            !links.drain().is_empty()
        };
        if failed {
            self.emit(
                "zenoh.diagnostic.unavailable",
                vec![
                    (
                        "reason",
                        DiagnosticValue::Text("declare_failed".to_owned()),
                    ),
                    ("error", DiagnosticValue::Text(error.to_owned())),
                ],
            );
        }
    }

    pub(crate) fn stop(&self, deadline: Instant) {
        self.stop.store(true, Ordering::Release);
        self.wake.notify_all();
        let worker = lock(&self.worker).take();
        if let Some(worker) = worker {
            while !worker.is_finished() && Instant::now() < deadline {
                thread::sleep(Duration::from_millis(1));
            }
            if worker.is_finished() {
                let _ = worker.join();
            }
        }
    }

    fn offer(&self, event: TransportEvent) {
        {
            let mut outbound = lock(&self.outbound);
            if outbound.events.len() >= CAPACITY {
                outbound.dropped += 1;
                return;
            }
            outbound.events.push_back(event);
        }
        self.wake.notify_one();
    }

    fn dispatch(&self, event: DiagnosticEvent) {
        match event {
            DiagnosticEvent::Link(link) => self.offer(link_event(link)),
            DiagnosticEvent::MapPeerRemap {
                peer_node,
                previous_endpoint,
                current_endpoint,
                count,
            } => self.emit(
                "zenoh.forwarding.map_peer_remap",
                vec![
                    ("peerNode", DiagnosticValue::Text(peer_node)),
                    ("previousEndpoint", DiagnosticValue::Text(previous_endpoint)),
                    ("currentEndpoint", DiagnosticValue::Text(current_endpoint)),
                    ("mapPeerRemapCount", DiagnosticValue::Integer(count as i64)),
                ],
            ),
            DiagnosticEvent::Unavailable { reason } => {
                self.emit(
                    "zenoh.diagnostic.unavailable",
                    vec![("reason", DiagnosticValue::Text(reason))],
                );
            }
            DiagnosticEvent::Dropped { count } => {
                self.emit(
                    "zenoh.diagnostic.dropped",
                    vec![("count", DiagnosticValue::Integer(count as i64))],
                );
            }
        }
    }

    fn deliver(&self, event: TransportEvent) {
        let sink = lock(&self.sink).clone();
        if let Some(sink) = sink {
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
        if hub.stop.load(Ordering::Acquire) {
            return;
        }
        let (event, dropped) = {
            let mut outbound = lock(&hub.outbound);
            if outbound.events.is_empty() {
                let (waited, _) = hub
                    .wake
                    .wait_timeout(outbound, POLL)
                    .unwrap_or_else(PoisonError::into_inner);
                outbound = waited;
            }
            let event = outbound.events.pop_front();
            let dropped = if event.is_some() {
                std::mem::take(&mut outbound.dropped)
            } else {
                0
            };
            (event, dropped)
        };
        if dropped > 0 {
            hub.emit(
                "zenoh.diagnostic.dropped",
                vec![("count", DiagnosticValue::Integer(dropped as i64))],
            );
        }
        if let Some(event) = event {
            hub.deliver(event);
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

    use super::*;

    #[test]
    fn a_full_queue_reports_how_many_events_were_dropped() {
        let hub = DiagnosticHub::new();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let (entered, entered_rx) = mpsc::channel();
        let (leave, leave_rx) = mpsc::channel();
        let first = AtomicBool::new(true);
        let leave_rx = Mutex::new(leave_rx);
        let sink_seen = Arc::clone(&seen);
        hub.set_sink(
            Arc::new(move |event| {
                lock(&sink_seen).push(event);
                if !first.swap(false, AtomicOrdering::SeqCst) {
                    return;
                }
                entered.send(()).unwrap();
                lock(&leave_rx).recv().unwrap();
            }),
            false,
        );
        hub.transport_event("put", "first".to_owned(), "peer".to_owned());
        entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();
        for _ in 0..CAPACITY + 50 {
            hub.transport_event("put", "queued".to_owned(), "peer".to_owned());
        }
        leave.send(()).unwrap();
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if lock(&seen)
                .iter()
                .any(|event| matches!(event, TransportEvent::Diagnostic { name, .. } if *name == "zenoh.diagnostic.dropped"))
            {
                break;
            }
            thread::sleep(Duration::from_millis(1));
        }
        hub.stop(Instant::now() + Duration::from_secs(5));
        let events = lock(&seen);
        let dropped = events
            .iter()
            .find_map(|event| match event {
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
                .filter(|event| matches!(event, TransportEvent::Diagnostic { name, .. } if *name == "zenoh.transport.event"))
                .count(),
            CAPACITY + 1,
            "the parked event and every queued event were delivered"
        );
    }

    #[test]
    fn the_initial_opened_goes_only_to_a_sink_that_replays_it() {
        let hub = DiagnosticHub::new();
        hub.arm_initial_opened(
            "zid".to_owned(),
            &crate::TransportConfig::default(),
        );
        let quiet = Arc::new(Mutex::new(Vec::new()));
        let quiet_seen = Arc::clone(&quiet);
        hub.set_sink(
            Arc::new(move |event| lock(&quiet_seen).push(event)),
            false,
        );
        assert!(lock(&quiet).is_empty(), "the logging sink does not consume it");
        let real = Arc::new(Mutex::new(Vec::new()));
        let real_seen = Arc::clone(&real);
        hub.set_sink(Arc::new(move |event| lock(&real_seen).push(event)), true);
        assert_eq!(lock(&real).len(), 1);
        let again = Arc::clone(&real);
        hub.set_sink(Arc::new(move |event| lock(&again).push(event)), true);
        assert_eq!(lock(&real).len(), 1, "it is delivered exactly once");
        hub.stop(Instant::now() + Duration::from_secs(5));
    }
}
