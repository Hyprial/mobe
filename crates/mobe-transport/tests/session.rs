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
}

struct RecordingFactory {
    calls: Calls,
}

impl SessionFactory for RecordingFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Box<dyn Session>, TransportError> {
        Ok(Box::new(RecordingSession {
            calls: self.calls.clone(),
        }))
    }

    fn close(
        &self,
        mut session: Box<dyn Session>,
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
