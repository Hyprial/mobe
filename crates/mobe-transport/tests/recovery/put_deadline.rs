//! A put with an end time: nothing is sent after it, and no wait outlives it.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::recovery::SessionOwner;
use mobe_transport::{Session, SessionFactory, TransportConfig, TransportError, TransportResult};

const KEY: &str = "mobe/v1/inbox/actor/message";
const WAIT: Duration = Duration::from_secs(20);
const SHORT: Duration = Duration::from_millis(200);

type Action = dyn Fn(usize) -> TransportResult<()> + Send + Sync;

struct Scripted {
    index: usize,
    sends: Arc<AtomicUsize>,
    send: Arc<Action>,
}

impl Session for Scripted {
    fn close(&self, _: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }

    fn put(&self, _: &str, _: &[u8]) -> TransportResult<()> {
        self.sends.fetch_add(1, Ordering::SeqCst);
        (self.send)(self.index)
    }
}

struct Factory {
    opens: AtomicUsize,
    sends: Arc<AtomicUsize>,
    send: Arc<Action>,
    reopen: Mutex<Option<mpsc::Receiver<()>>>,
}

impl SessionFactory for Factory {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let index = self.opens.fetch_add(1, Ordering::SeqCst);
        if index > 0 {
            if let Some(gate) = self.reopen.lock().unwrap().take() {
                let _ = gate.recv_timeout(WAIT);
            }
        }
        Ok(Arc::new(Scripted {
            index,
            sends: self.sends.clone(),
            send: self.send.clone(),
        }))
    }

    fn close(&self, session: Arc<dyn Session>, timeout: Option<Duration>) -> TransportResult<()> {
        session.close(timeout)
    }
}

fn owner(
    reopen: Option<mpsc::Receiver<()>>,
    send: impl Fn(usize) -> TransportResult<()> + Send + Sync + 'static,
) -> (SessionOwner, Arc<AtomicUsize>) {
    let sends = Arc::new(AtomicUsize::new(0));
    let factory = Arc::new(Factory {
        opens: AtomicUsize::new(0),
        sends: sends.clone(),
        send: Arc::new(send),
        reopen: Mutex::new(reopen),
    });
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory).unwrap();
    (owner, sends)
}

#[test]
fn a_put_inside_its_time_is_sent_once() {
    let (owner, sends) = owner(None, |_| Ok(()));
    let year = Duration::from_secs(365 * 24 * 60 * 60);
    assert_eq!(
        owner.put_before(KEY, b"data", Instant::now() + year),
        Ok(())
    );
    assert_eq!(sends.load(Ordering::SeqCst), 1);
}

#[test]
fn an_expired_put_never_reaches_the_session() {
    let (owner, sends) = owner(None, |_| Ok(()));
    assert_eq!(
        owner.put_before(KEY, b"data", Instant::now()),
        Err(TransportError::Timeout)
    );
    assert_eq!(sends.load(Ordering::SeqCst), 0);
}

#[test]
fn a_put_that_expires_during_a_reopen_is_not_sent_afterwards() {
    let (release, gate) = mpsc::channel();
    let (owner, sends) = owner(Some(gate), |index| {
        if index == 0 {
            return Err(TransportError::Native("session closed".to_owned()));
        }
        Ok(())
    });
    let started = Instant::now();
    let result = owner.put_before(KEY, b"data", started + SHORT);
    assert_eq!(result, Err(TransportError::Timeout));
    assert!(started.elapsed() < WAIT / 2, "waited for the whole reopen");
    release.send(()).unwrap();
    owner.put(KEY, b"later").unwrap();
    assert_eq!(sends.load(Ordering::SeqCst), 2);
}

#[test]
fn a_send_that_ends_too_late_reports_a_timeout() {
    let (owner, sends) = owner(None, |_| {
        thread::sleep(SHORT * 2);
        Ok(())
    });
    assert_eq!(
        owner.put_before(KEY, b"data", Instant::now() + SHORT),
        Err(TransportError::Timeout)
    );
    assert_eq!(sends.load(Ordering::SeqCst), 1);
}

#[test]
fn a_definite_failure_after_the_end_time_stays_that_failure() {
    let refused = TransportError::Native("refused".to_owned());
    let answer = refused.clone();
    let (owner, _) = owner(None, move |_| {
        thread::sleep(SHORT * 2);
        Err(answer.clone())
    });
    assert_eq!(
        owner.put_before(KEY, b"data", Instant::now() + SHORT),
        Err(refused)
    );
}

#[test]
fn a_put_blocked_in_the_network_call_does_not_hold_up_another_thread() {
    let (entered, started) = mpsc::channel();
    let (release, gate) = mpsc::channel::<()>();
    let gate = Mutex::new(gate);
    let calls = AtomicUsize::new(0);
    let (owner, sends) = owner(None, move |_| {
        if calls.fetch_add(1, Ordering::SeqCst) == 0 {
            entered.send(()).unwrap();
            let _ = gate.lock().unwrap().recv_timeout(WAIT);
        }
        Ok(())
    });
    let owner = Arc::new(owner);
    let blocked_owner = owner.clone();
    let blocked = thread::spawn(move || blocked_owner.put(KEY, b"blocked"));
    started.recv_timeout(WAIT).unwrap();

    let (done, second) = mpsc::channel();
    let other_owner = owner.clone();
    thread::spawn(move || done.send(other_owner.put(KEY, b"other")));
    let answer = second.recv_timeout(WAIT / 4);
    let still_blocked = !blocked.is_finished();
    release.send(()).unwrap();

    assert_eq!(answer, Ok(Ok(())), "the second put waited for the first");
    assert!(
        still_blocked,
        "the first put was no longer in the network call"
    );
    assert_eq!(blocked.join().unwrap(), Ok(()));
    assert_eq!(sends.load(Ordering::SeqCst), 2);
}
