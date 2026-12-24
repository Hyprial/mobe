use std::sync::atomic::{AtomicBool, Ordering as AtomicOrdering};
use std::sync::mpsc;
use std::thread::ThreadId;

use super::*;
use crate::test_support::wait_for;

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
    assert!(
        hub.stop(Instant::now() + Duration::from_secs(5)),
        "the retry finishes the drain the first stop could not"
    );
    assert_eq!(
        names(&seen),
        vec!["zenoh.transport.event", "zenoh.transport.event"],
        "both events are delivered by the retried stop"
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
    struct BlockingDrop {
        dropping: mpsc::Sender<()>,
        leave: Mutex<mpsc::Receiver<()>>,
    }
    impl Drop for BlockingDrop {
        fn drop(&mut self) {
            self.dropping.send(()).unwrap();
            lock(&self.leave).recv().unwrap();
        }
    }
    let (dropping, dropping_rx) = mpsc::channel();
    let (leave, leave_rx) = mpsc::channel();
    let guard = BlockingDrop {
        dropping,
        leave: Mutex::new(leave_rx),
    };
    let hub = DiagnosticHub::new(Some(Arc::new(move |_| {
        let _ = &guard;
    })))
    .unwrap();
    hub.session_opened("zid", &crate::TransportConfig::default(), "initial");
    let (done, done_rx) = mpsc::channel();
    let stopping = Arc::clone(&hub);
    thread::spawn(move || {
        done.send(stopping.stop(Instant::now() + Duration::from_secs(10)))
            .unwrap();
    });
    dropping_rx
        .recv_timeout(Duration::from_secs(5))
        .expect("the worker releases the sink after the last delivery");
    assert!(
        done_rx.recv_timeout(Duration::from_millis(200)).is_err(),
        "completion was signalled while the sink was still being dropped"
    );
    leave.send(()).unwrap();
    assert!(
        done_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        "completion follows the sink release"
    );
}

#[test]
fn overflow_and_callback_failures_share_the_bounded_capacity() {
    let hub = DiagnosticHub::new(None).unwrap();
    let seen = Arc::new(Mutex::new(Vec::new()));
    let entered = Arc::new(AtomicBool::new(false));
    let release = Arc::new(AtomicBool::new(false));
    let recorder = crate::events::EventRecorder::with_hub(Arc::clone(&hub));
    hub.set_sink(parking_sink(&seen, Arc::clone(&entered), Arc::clone(&release)));
    hub.transport_event("put", "zid".to_owned(), "peer".to_owned());
    wait_for_sink(&entered);
    for index in 0..CAPACITY {
        if index % 2 == 0 {
            recorder.record(TransportEvent::SubscriberOverflow);
        } else {
            recorder.record(TransportEvent::QueryableCallbackFailed);
        }
    }
    recorder.record(TransportEvent::SubscriberCallbackFailed);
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

#[test]
fn a_sink_offered_after_the_end_is_dropped_with_no_lock_held() {
    struct UsesTheHub(Arc<DiagnosticHub>);
    impl Drop for UsesTheHub {
        fn drop(&mut self) {
            self.0
                .transport_event("put", "zid".to_owned(), "peer".to_owned());
        }
    }
    let hub = DiagnosticHub::new(None).unwrap();
    assert!(hub.stop(Instant::now() + Duration::from_secs(5)));
    let (done, dropped) = mpsc::channel();
    thread::spawn(move || {
        let guard = UsesTheHub(Arc::clone(&hub));
        hub.set_sink(Arc::new(move |_| {
            let _ = &guard;
        }));
        done.send(()).unwrap();
    });
    dropped
        .recv_timeout(Duration::from_secs(5))
        .expect("dropping the late sink must not hold the sender lock");
}

#[test]
fn a_link_callback_returns_while_the_sink_is_still_logging() {
    let hub = DiagnosticHub::new(None).unwrap();
    let seen = Seen::default();
    let (sink, entered, leave) = parked_sink(&seen);
    hub.set_sink(sink);
    let link = |dst: &str| crate::diagnostics::LinkIdentity {
        zid: "peer".to_owned(),
        src: "tcp/127.0.0.1:7447".to_owned(),
        dst: dst.to_owned(),
    };
    let (done, returned) = mpsc::channel();
    let callback_hub = Arc::clone(&hub);
    let (first, second) = (link("tcp/127.0.0.1:50000"), link("tcp/127.0.0.1:50001"));
    let callback = thread::spawn(move || {
        callback_hub.link_put(first);
        callback_hub.link_put(second);
        done.send(thread::current().id()).unwrap();
    });
    entered.recv_timeout(Duration::from_secs(5)).unwrap();
    let caller = returned.recv_timeout(Duration::from_secs(2));
    leave.send(()).unwrap();
    callback.join().unwrap();
    hub.stop(Instant::now() + Duration::from_secs(5));

    let caller = caller.expect("the callback waited for the sink");
    assert_eq!(names(&seen), vec!["zenoh.link.event"; 2]);
    assert!(lock(&seen).iter().all(|(thread, _)| *thread != caller));
}
