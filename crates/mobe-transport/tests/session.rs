use std::sync::{Arc, Mutex};
use std::time::Duration;

use mobe_transport::{Session, SessionFactory, Transport, TransportConfig, TransportError};

#[derive(Clone, Default)]
struct Calls {
    puts: Arc<Mutex<Vec<(String, Vec<u8>)>>>,
    closes: Arc<Mutex<Vec<Option<Duration>>>>,
}

struct RecordingSession {
    calls: Calls,
}

impl Session for RecordingSession {
    fn close(&mut self, deadline: Option<Duration>) -> Result<(), TransportError> {
        self.calls.closes.lock().unwrap().push(deadline);
        Ok(())
    }

    fn put(&mut self, key: &str, payload: &[u8]) -> Result<(), TransportError> {
        self.calls
            .puts
            .lock()
            .unwrap()
            .push((key.to_owned(), payload.to_vec()));
        Ok(())
    }

    fn get(
        &mut self,
        _key_expr: &str,
        _timeout: Duration,
        _all_replies: bool,
        _errors: Option<&mut Vec<String>>,
    ) -> Result<Vec<mobe_transport::TransportSample>, TransportError> {
        Ok(vec![mobe_transport::TransportSample {
            key: "mobe/v1/inbox/actor/message".to_owned(),
            payload: vec![4, 5, 6],
            kind: mobe_transport::SampleKind::Put,
            generation: 0,
        }])
    }

    fn query(
        &mut self,
        _key_expr: &str,
        payload: &[u8],
        _timeout: Duration,
        _all_replies: bool,
        _errors: Option<&mut Vec<String>>,
    ) -> Result<Vec<mobe_transport::TransportSample>, TransportError> {
        assert_eq!(payload, b"request");
        Ok(vec![mobe_transport::TransportSample {
            key: "mobe/v1/org/request/node".to_owned(),
            payload: vec![7, 8, 9],
            kind: mobe_transport::SampleKind::Put,
            generation: 0,
        }])
    }
}

struct RecordingFactory {
    calls: Calls,
}

#[derive(Clone, Default)]
struct FlakyCloseFactory {
    attempts: Arc<Mutex<u32>>,
}

impl SessionFactory for FlakyCloseFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Box<dyn Session>, TransportError> {
        Ok(Box::new(RecordingSession {
            calls: Calls::default(),
        }))
    }

    fn close(
        &self,
        session: &mut dyn Session,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        let mut attempts = self.attempts.lock().unwrap();
        *attempts += 1;
        if *attempts == 1 {
            return Err(TransportError::Native("close failed".to_owned()));
        }
        session.close(deadline)
    }
}

impl SessionFactory for RecordingFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Box<dyn Session>, TransportError> {
        Ok(Box::new(RecordingSession {
            calls: self.calls.clone(),
        }))
    }

    fn close(
        &self,
        session: &mut dyn Session,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

fn transport(calls: Calls) -> Transport {
    Transport::with_factory(
        TransportConfig::default(),
        Arc::new(RecordingFactory { calls }),
    )
    .unwrap()
}

#[test]
fn opening_uses_the_injected_session_factory() {
    let calls = Calls::default();
    let transport = transport(calls.clone());

    assert_eq!(transport.health().state, mobe_transport::SessionState::Open);
}

#[test]
fn put_forwards_key_and_bytes_to_the_open_session() {
    let calls = Calls::default();
    let transport = transport(calls.clone());

    transport
        .put("mobe/v1/inbox/actor/message", &[1, 2, 3])
        .unwrap();

    assert_eq!(
        *calls.puts.lock().unwrap(),
        vec![("mobe/v1/inbox/actor/message".to_owned(), vec![1, 2, 3])]
    );
}

#[test]
fn get_returns_samples_from_the_open_session() {
    let calls = Calls::default();
    let transport = transport(calls);

    let samples = transport
        .get(
            "mobe/v1/receipt/actor/message",
            Duration::from_secs(1),
            None,
            false,
        )
        .unwrap();

    assert_eq!(samples[0].payload, vec![4, 5, 6]);
    assert_eq!(samples[0].kind, mobe_transport::SampleKind::Put);
}

#[test]
fn query_forwards_the_payload_to_the_open_session() {
    let calls = Calls::default();
    let transport = transport(calls);

    let samples = transport
        .query(
            "mobe/v1/agent-teleport/node/chunk/id",
            b"request",
            Duration::from_secs(1),
            None,
            true,
        )
        .unwrap();

    assert_eq!(samples[0].key, "mobe/v1/org/request/node");
    assert_eq!(samples[0].payload, vec![7, 8, 9]);
}

#[test]
fn close_forwards_the_deadline_to_the_session_factory() {
    let calls = Calls::default();
    let transport = transport(calls.clone());
    let deadline = Some(Duration::from_millis(250));

    transport.close(deadline).unwrap();

    assert_eq!(*calls.closes.lock().unwrap(), vec![deadline]);
    assert_eq!(
        transport.health().state,
        mobe_transport::SessionState::Closed
    );
}

#[test]
fn close_failure_keeps_the_session_for_retry() {
    let factory = FlakyCloseFactory::default();
    let attempts = Arc::clone(&factory.attempts);
    let transport = Transport::with_factory(TransportConfig::default(), Arc::new(factory)).unwrap();

    assert_eq!(
        transport.close(Some(Duration::from_millis(250))),
        Err(TransportError::Native("close failed".to_owned()))
    );
    assert_eq!(transport.health().state, mobe_transport::SessionState::Open);

    transport.close(Some(Duration::from_millis(250))).unwrap();

    assert_eq!(*attempts.lock().unwrap(), 2);
    assert_eq!(
        transport.health().state,
        mobe_transport::SessionState::Closed
    );
}
