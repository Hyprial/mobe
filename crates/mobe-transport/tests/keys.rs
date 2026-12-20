use std::sync::Arc;
use std::time::Duration;

use mobe_transport::{Session, SessionFactory, Transport, TransportConfig, TransportError};

struct TestSession;

impl Session for TestSession {
    fn close(&mut self, _deadline: Option<Duration>) -> Result<(), TransportError> {
        Ok(())
    }

    fn put(&mut self, _key: &str, _payload: &[u8]) -> Result<(), TransportError> {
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

fn transport() -> Transport {
    Transport::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap()
}

#[test]
fn put_accepts_a_known_family_and_rejects_unknown_keys() {
    let transport = transport();

    transport
        .put("mobe/v1/inbox/actor/message", b"payload")
        .unwrap();
    assert_eq!(
        transport.put("mobe/v1/unknown/actor/message", b"payload"),
        Err(TransportError::KeyRejected)
    );
}

#[test]
fn query_key_validation_accepts_selector_parameters() {
    let transport = transport();

    let error = transport
        .query(
            "mobe/v1/agent-teleport/node/chunk/id?kind=request",
            b"payload",
            Duration::from_secs(1),
            None,
            true,
        )
        .unwrap_err();
    assert_eq!(
        error,
        TransportError::Native("session operation unavailable".to_owned())
    );
}
