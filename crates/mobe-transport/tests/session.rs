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
    fn close(&self, deadline: Option<Duration>) -> Result<(), TransportError> {
        self.calls.closes.lock().unwrap().push(deadline);
        Ok(())
    }

    fn put(&self, key: &str, payload: &[u8]) -> Result<(), TransportError> {
        self.calls
            .puts
            .lock()
            .unwrap()
            .push((key.to_owned(), payload.to_vec()));
        Ok(())
    }

    fn get(
        &self,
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
        &self,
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

impl SessionFactory for RecordingFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Arc<dyn Session>, TransportError> {
        Ok(Arc::new(RecordingSession {
            calls: self.calls.clone(),
        }))
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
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
fn close_forwards_the_remaining_budget_to_the_session() {
    let calls = Calls::default();
    let transport = transport(calls.clone());
    let budget = Duration::from_millis(250);

    transport.close(Some(budget)).unwrap();

    let deadlines = calls.closes.lock().unwrap();
    assert_eq!(deadlines.len(), 1);
    let remaining = deadlines[0].unwrap();
    assert!(!remaining.is_zero() && remaining <= budget);
    assert_eq!(
        transport.health().state,
        mobe_transport::SessionState::Closed
    );
}

struct LivelinessOutcomeSession;

impl Session for LivelinessOutcomeSession {
    fn close(&self, _deadline: Option<Duration>) -> Result<(), TransportError> {
        Ok(())
    }

    fn get_liveliness(
        &self,
        key_expr: &str,
        _timeout: Duration,
    ) -> Result<Vec<mobe_transport::TransportSample>, TransportError> {
        match key_expr {
            "mobe/v1/liveliness/actor/empty" => Ok(Vec::new()),
            "mobe/v1/liveliness/actor/timeout" => Err(TransportError::Timeout),
            "mobe/v1/liveliness/actor/error" => {
                Err(TransportError::Native("liveliness reply error".to_owned()))
            }
            other => Err(TransportError::Native(format!("unexpected key: {other}"))),
        }
    }
}

struct LivelinessOutcomeFactory;

impl SessionFactory for LivelinessOutcomeFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Arc<dyn Session>, TransportError> {
        Ok(Arc::new(LivelinessOutcomeSession))
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

#[test]
fn get_liveliness_keeps_empty_timeout_and_reply_error_distinct() {
    let transport = Transport::with_factory(
        TransportConfig::default(),
        Arc::new(LivelinessOutcomeFactory),
    )
    .unwrap();

    assert_eq!(
        transport
            .get_liveliness("mobe/v1/liveliness/actor/empty", Duration::from_secs(1))
            .unwrap(),
        Vec::new()
    );
    assert_eq!(
        transport.get_liveliness("mobe/v1/liveliness/actor/timeout", Duration::from_secs(1)),
        Err(TransportError::Timeout)
    );
    assert_eq!(
        transport.get_liveliness("mobe/v1/liveliness/actor/error", Duration::from_secs(1)),
        Err(TransportError::Native("liveliness reply error".to_owned()))
    );

    transport.close(Some(Duration::from_secs(5))).unwrap();
}

struct RefusedLivelinessSession {
    calls: Arc<Mutex<Vec<Duration>>>,
}

impl Session for RefusedLivelinessSession {
    fn close(&self, _deadline: Option<Duration>) -> Result<(), TransportError> {
        Ok(())
    }

    fn get_liveliness(
        &self,
        _key_expr: &str,
        timeout: Duration,
    ) -> Result<Vec<mobe_transport::TransportSample>, TransportError> {
        self.calls.lock().unwrap().push(timeout);
        Ok(Vec::new())
    }
}

struct RefusedLivelinessFactory {
    calls: Arc<Mutex<Vec<Duration>>>,
}

impl SessionFactory for RefusedLivelinessFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Arc<dyn Session>, TransportError> {
        Ok(Arc::new(RefusedLivelinessSession {
            calls: Arc::clone(&self.calls),
        }))
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

#[test]
fn get_liveliness_refuses_a_non_positive_timeout_before_the_session_is_asked() {
    let calls = Arc::new(Mutex::new(Vec::new()));
    let transport = Transport::with_factory(
        TransportConfig::default(),
        Arc::new(RefusedLivelinessFactory {
            calls: Arc::clone(&calls),
        }),
    )
    .unwrap();

    let absent = "mobe/v1/liveliness/actor/absent";
    let refused = transport.get_liveliness(absent, Duration::ZERO);
    assert_eq!(refused, Err(TransportError::Timeout));
    assert!(
        calls.lock().unwrap().is_empty(),
        "a spent budget reached the session"
    );

    let budget = Duration::from_secs(1);
    assert_eq!(transport.get_liveliness(absent, budget), Ok(Vec::new()));
    let asked = calls.lock().unwrap().clone();
    assert_eq!(asked.len(), 1);
    assert!(
        !asked[0].is_zero() && asked[0] <= budget,
        "the session was asked with {:?} for a budget of {budget:?}",
        asked
    );

    transport.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn liveliness_get_zero_timeout_returns_timeout_distinct_from_empty() {
    let transport = Transport::new(TransportConfig::default());
    let result = transport.get_liveliness("mobe/v1/liveliness/actor/absent", Duration::ZERO);
    transport.close(Some(Duration::from_secs(5))).unwrap();
    assert_eq!(result, Err(TransportError::Timeout));
}
