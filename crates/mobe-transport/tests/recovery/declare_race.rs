//! Close against a declaration that is still inside the session's native call.

use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::Duration;

use mobe_transport::recovery::SessionOwner;
use mobe_transport::{Session, SessionFactory, TransportConfig, TransportResult};

const KEY: &str = "mobe/v1/inbox/race/item";
const WAIT: Duration = Duration::from_secs(10);
const SETTLE: Duration = Duration::from_millis(100);

type Log = Arc<Mutex<Vec<&'static str>>>;

struct Held {
    log: Log,
    entered: mpsc::Sender<()>,
    release: Arc<Mutex<mpsc::Receiver<()>>>,
}

impl Session for Held {
    fn close(&self, _: Option<Duration>) -> TransportResult<()> {
        self.log.lock().unwrap().push("session closed");
        Ok(())
    }

    fn declare(&self, _: &str, _: u64) -> TransportResult<()> {
        self.entered.send(()).unwrap();
        let _ = self.release.lock().unwrap().recv_timeout(WAIT);
        self.log.lock().unwrap().push("declaration returned");
        Ok(())
    }
}

struct Factory(Mutex<Option<Held>>);

impl SessionFactory for Factory {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        Ok(Arc::new(
            self.0.lock().unwrap().take().expect("one session"),
        ))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

#[test]
fn close_waits_for_a_declaration_in_flight() {
    let log = Log::default();
    let (entered, started) = mpsc::channel();
    let (release, held) = mpsc::channel();
    let factory = Factory(Mutex::new(Some(Held {
        log: log.clone(),
        entered,
        release: Arc::new(Mutex::new(held)),
    })));
    let owner = SessionOwner::with_factory(TransportConfig::default(), Arc::new(factory)).unwrap();
    let owner = Arc::new(owner);

    let declaring_owner = owner.clone();
    let declaring = thread::spawn(move || declaring_owner.declare(KEY, 1));
    started.recv_timeout(WAIT).unwrap();
    let closing_owner = owner.clone();
    let closing = thread::spawn(move || closing_owner.close(Some(WAIT)));
    thread::sleep(SETTLE);
    let returned_early = closing.is_finished();
    let early = log.lock().unwrap().clone();
    release.send(()).unwrap();

    assert_eq!(declaring.join().unwrap(), Ok(()));
    assert_eq!(closing.join().unwrap(), Ok(()));
    assert!(!returned_early, "close returned during the declaration");
    assert_eq!(early, Vec::<&str>::new(), "close reached the session early");
    assert_eq!(
        *log.lock().unwrap(),
        ["declaration returned", "session closed"]
    );
}
