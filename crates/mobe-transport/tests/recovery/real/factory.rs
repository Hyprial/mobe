//! `WitnessFactory` hands the transport's drop record and diagnostics hub to
//! the real factory. A subscriber queue of a session it opened overflows on
//! purpose: the transport reads the drop from its own record, and the event
//! sink gets the event only through the shared hub. One session delivers to
//! itself, so no link to another session is needed.

use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use mobe_transport::{Sink, Transport, TransportConfig, TransportEvent, TransportSample};

use super::real_support::{WitnessFactory, wait_until};

const WAIT: Duration = Duration::from_secs(10);

struct Parked {
    entered: Sender<()>,
    release: Mutex<Receiver<()>>,
}

impl Sink for Parked {
    fn send(&self, _: TransportSample) {
        let _ = self.entered.send(());
        let _ = self.release.lock().unwrap().recv();
    }
}

#[test]
fn the_real_factory_shares_the_drop_record_and_the_diagnostics_hub() {
    let (reported, overflow) = channel();
    let factory = WitnessFactory::new();
    let transport = Transport::with_factory_and_sink(
        TransportConfig {
            callback_queue_capacity: 1,
            ..TransportConfig::default()
        },
        factory.clone(),
        Some(Arc::new(move |event| {
            if event == TransportEvent::SubscriberOverflow {
                let _ = reported.send(());
            }
        })),
    )
    .unwrap();
    let (entered, started) = channel();
    let (release, held) = channel();
    let key = "mobe/v1/inbox/actor/overflow";
    let subscription = transport
        .subscribe(
            key,
            Arc::new(Parked {
                entered,
                release: Mutex::new(held),
            }),
            1,
        )
        .unwrap();
    transport.put(key, b"parked").unwrap();
    started.recv_timeout(WAIT).unwrap();
    transport.put(key, b"queued").unwrap();
    transport.put(key, b"dropped").unwrap();

    let dropped = || factory.real(0).callback_overflow_count() == 1;
    let seen = wait_until("the dropped sample", WAIT, dropped);
    let shared = transport.callback_overflow_count();
    let event = overflow.recv_timeout(WAIT);
    drop(release);
    drop(subscription);
    transport.close(Some(WAIT)).unwrap();
    assert!(seen, "the session dropped nothing");
    assert_eq!(shared, 1, "the transport does not see its session's drop");
    assert_eq!(event, Ok(()), "the session's event missed the sink");
}
