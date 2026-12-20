use std::sync::Arc;
use std::time::Duration;

use mobe_transport::{
    HealthSnapshot, LinkCounters, SampleKind, Session, SessionFactory, Sink, Transport,
    TransportConfig, TransportError, TransportEvent, TransportSample,
};

struct TestSession;

impl Session for TestSession {
    fn close(&mut self, _deadline: Option<Duration>) -> Result<(), TransportError> {
        Ok(())
    }
}

struct TestFactory;

impl SessionFactory for TestFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Box<dyn Session>, TransportError> {
        Ok(Box::new(TestSession))
    }

    fn close(
        &self,
        mut session: Box<dyn Session>,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

struct TestSink;

impl Sink for TestSink {
    fn send(&self, _sample: TransportSample) {}
}

#[test]
fn public_types_cover_the_transport_contract() {
    let sample = TransportSample {
        key: "mobe/v1/inbox/actor/message".to_owned(),
        payload: vec![1, 2, 3],
        kind: SampleKind::Put,
        generation: 7,
    };
    assert_eq!(sample.kind, SampleKind::Put);
    assert_eq!(sample.generation, 7);

    let _health = HealthSnapshot::default();
    let _counters = LinkCounters::default();
    let _event = TransportEvent::SessionOpened;
    let _error = TransportError::Closed;
}

#[test]
fn session_factory_is_injectable_without_exposing_zenoh() {
    let factory: Arc<dyn SessionFactory> = Arc::new(TestFactory);
    let transport = Transport::with_factory(TransportConfig::default(), factory).unwrap();
    assert_eq!(transport.config(), &TransportConfig::default());
}

#[test]
fn registration_and_sink_have_callback_safe_shapes() {
    let sink: Arc<dyn Sink> = Arc::new(TestSink);
    let transport = Transport::new(TransportConfig::default());
    let mut registration = transport.subscribe("mobe/v1/inbox/*/**", sink, 1).unwrap();
    registration.close();
    assert_eq!(transport.callback_overflow_count(), 0);
}

#[test]
fn operation_signatures_are_byte_oriented() {
    let transport =
        Transport::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap();
    transport
        .put("mobe/v1/inbox/actor/message", b"payload")
        .unwrap_err();
    transport
        .get("mobe/v1/receipt/**", Duration::from_secs(1), None, false)
        .unwrap_err();
    transport
        .query(
            "mobe/v1/agent-teleport/node/chunk/id",
            b"payload",
            Duration::from_secs(1),
            None,
            true,
        )
        .unwrap_err();
}
