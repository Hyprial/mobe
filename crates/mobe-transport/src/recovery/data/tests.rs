use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use super::*;
use crate::recovery::RecoveryClock;
use crate::test_support::{names, owner_with_events, wait_for, TestFactory};
use crate::{LockRole, SessionFactory, SessionState, TransportConfig, TransportEvent};

struct RecordingClock(mpsc::Sender<Duration>);

impl RecoveryClock for RecordingClock {
    fn wait(&self, delay: Duration, _: &AtomicBool) -> bool {
        self.0.send(delay).unwrap();
        false
    }
}

#[test]
fn reopen_worker_launch_failure_completes_the_wait_and_starts_recovery() {
    let (recovery_started, backoff) = mpsc::channel();
    let owner = SessionOwner::with_factory_and_clock(
        TransportConfig::default(),
        Arc::new(TestFactory),
        Arc::new(RecordingClock(recovery_started)),
    )
    .unwrap();
    let wait = Duration::from_secs(5);
    let end = Instant::now() + wait;
    let (_, generation) = owner.current_session(end).unwrap();
    let mut waiting = None;
    let result = owner.reopen_after(generation, end, |_| {
        waiting = owner.shared.inner.lock_poison().rebuild.clone();
        Err(io::Error::other("injected launch failure"))
    });

    let error = TransportError::Native(
        "could not start session reopen worker: injected launch failure".to_owned(),
    );
    assert_eq!(result, Err(error.clone()));
    assert_eq!(
        waiting.unwrap().wait(end),
        Err(error.clone()),
        "waiters get the launch failure of the attempt they waited for"
    );
    assert_eq!(backoff.recv_timeout(wait).unwrap(), Duration::from_secs(1));
    let health = owner.health();
    assert_eq!(health.state, SessionState::Degraded);
    assert_eq!(health.generation, 0);
    assert_eq!(health.recovery_last_error, Some(error.to_string()));
    assert!(!owner.has_session());
    owner.close(Some(wait)).unwrap();
}

#[derive(Default)]
struct FlapFactory {
    opens: AtomicUsize,
}

struct FlapSession {
    usable: bool,
}

impl FlapSession {
    fn zid(&self) -> String {
        if self.usable { "new" } else { "old" }.to_owned()
    }
}

impl Session for FlapSession {
    fn put(&self, _key: &str, _payload: &[u8]) -> TransportResult<()> {
        if self.usable {
            Ok(())
        } else {
            Err(TransportError::Closed)
        }
    }

    fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }

    fn zid(&self) -> Option<String> {
        Some(FlapSession::zid(self))
    }
}

impl SessionFactory for FlapFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let usable = self.opens.fetch_add(1, Ordering::SeqCst) > 0;
        Ok(Arc::new(FlapSession { usable }))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

fn owner() -> (SessionOwner, crate::test_support::EventLog) {
    owner_with_events(Arc::new(FlapFactory::default()))
}

#[test]
fn an_operation_triggered_reopen_emits_the_reconfigure_sequence() {
    let (owner, seen) = owner();
    owner.put("key", b"payload").unwrap();
    wait_for("the rebuilt event", || {
        names(&seen).contains(&"zenoh.session.rebuilt")
    });
    let diagnostics = Arc::clone(owner.diagnostics());
    diagnostics.stop(Instant::now() + Duration::from_secs(5));
    assert_eq!(
        names(&seen),
        vec![
            "zenoh.session.opened",
            "zenoh.session.closed",
            "zenoh.session.opened",
            "zenoh.session.rebuilt"
        ],
        "Python's reopen_native_once is a reconfigure and reports as one"
    );
    let reasons = seen
        .lock()
        .unwrap()
        .iter()
        .filter_map(|event| match event {
            TransportEvent::Diagnostic { name, fields } if *name == "zenoh.session.closed" => {
                Some(fields.clone())
            }
            _ => None,
        })
        .collect::<Vec<_>>();
    assert_eq!(
        reasons.len(),
        1,
        "the old session is closed and reported once"
    );
    assert!(reasons[0].contains(&(
        "reason",
        crate::DiagnosticValue::Text("reconfigure".to_owned())
    )));
}

#[test]
fn the_reopen_worker_is_named_as_the_rebuilder() {
    let (owner, seen) = owner();
    let recorded = Arc::new(Mutex::new(None));
    let in_hook = Arc::clone(&recorded);
    let reading = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        *in_hook.lock().unwrap() = reading.lock_holder();
    }));
    owner.put("key", b"payload").unwrap();
    wait_for("the rebuilt event", || {
        names(&seen).contains(&"zenoh.session.rebuilt")
    });
    let holder = recorded.lock().unwrap().clone();
    let holder = holder.expect("the rebuild is recorded while the worker installs");
    assert_eq!(
        holder.thread, "mobe-zenoh-reopen",
        "the worker rebuilding is named, not the waiting caller"
    );
    assert_eq!(holder.role, LockRole::Rebuild);
    let diagnostics = Arc::clone(owner.diagnostics());
    diagnostics.stop(Instant::now() + Duration::from_secs(5));
}
