// A candidate that appears while, or after, close runs and cannot be closed.
use super::*;

const PANICKED: &str = "the close of a candidate panicked: injected close panic";

/// The first redial parks in its open; closes of its candidate fail as given.
fn late_candidate(failures: usize) -> (Gate, Scripted) {
    let (opening, park) = gate();
    let factory = Scripted {
        open: Box::new(move |index| {
            if index == 1 {
                park();
            }
            Ok(())
        }),
        ..stubborn_candidate(failures)
    };
    (opening, factory)
}

#[test]
fn close_checks_for_a_late_candidate_in_the_step_that_sets_closed() {
    let failed = Err(native("candidate close failed"));
    let (stopping, park) = gate();
    let first = AtomicBool::new(true);
    let (opening, factory) = late_candidate(2);
    let factory = Arc::new(Scripted {
        shutdown: Box::new(move |_| {
            if first.swap(false, Ordering::SeqCst) {
                park();
            }
            Ok(())
        }),
        ..factory
    });
    let (owner, _) = owner_with(&factory, Immediate);
    let attempt = redial(&owner);
    opening.entered.recv_timeout(WAIT).unwrap();
    let closing = owner.clone();
    let closer = thread::spawn(move || closing.close(Some(WAIT)));
    stopping.entered.recv_timeout(WAIT).unwrap();

    opening.release.send(()).unwrap();
    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    assert_eq!(factory.closes.load(Ordering::SeqCst), 1);
    stopping.release.send(()).unwrap();
    assert_eq!(closer.join().unwrap(), failed);
    assert_eq!(owner.health().state, SessionState::Closing);

    owner.close(Some(WAIT)).unwrap();
    assert_eq!(factory.closes.load(Ordering::SeqCst), 3);
    assert_eq!(owner.health().state, SessionState::Closed);
}

#[test]
fn the_transport_closes_a_candidate_that_failed_to_close_after_its_own_close() {
    let (opening, factory) = late_candidate(2);
    let factory = Arc::new(factory);
    let transport = Arc::new(
        crate::Transport::with_factory(
            TransportConfig::default(),
            Arc::clone(&factory) as Arc<dyn SessionFactory>,
        )
        .unwrap(),
    );
    let redialling = Arc::clone(&transport);
    let attempt = thread::spawn(move || redialling.reconfigure_connect(Vec::new()));
    opening.entered.recv_timeout(WAIT).unwrap();
    transport.close(Some(WAIT)).unwrap();

    opening.release.send(()).unwrap();
    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    assert_eq!(factory.closes.load(Ordering::SeqCst), 1);
    assert_eq!(
        transport.put("mobe/v1/inbox/a.safe/m.safe", b"x"),
        Err(TransportError::Closed)
    );
    assert_eq!(
        transport.close(Some(WAIT)),
        Err(native("candidate close failed"))
    );
    transport.close(Some(WAIT)).unwrap();
    transport.close(Some(WAIT)).unwrap();
    assert_eq!(factory.closes.load(Ordering::SeqCst), 3);
}

#[test]
fn a_closed_transport_waits_for_a_late_candidate_that_is_being_closed() {
    let (closing, park) = gate();
    let (opening, factory) = late_candidate(0);
    let factory = Arc::new(Scripted {
        close: Box::new(move |index| {
            if index == 0 {
                park();
                return Err(native("candidate close failed"));
            }
            Ok(())
        }),
        ..factory
    });
    let (owner, _) = owner_with(&factory, Immediate);
    let attempt = redial(&owner);
    opening.entered.recv_timeout(WAIT).unwrap();
    owner.close(Some(WAIT)).unwrap();
    opening.release.send(()).unwrap();
    closing.entered.recv_timeout(WAIT).unwrap();

    assert_eq!(
        owner.close(Some(Duration::from_millis(50))),
        Err(TransportError::Timeout)
    );
    closing.release.send(()).unwrap();
    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(factory.closes.load(Ordering::SeqCst), 2);
}

#[test]
fn a_panic_while_closing_a_candidate_is_an_error_and_is_tried_again() {
    let factory = Arc::new(Scripted {
        close: Box::new(|index| {
            assert!(index > 1, "injected close panic");
            Ok(())
        }),
        ..Scripted::default()
    });
    let (owner, _) = owner_with(&factory, Immediate);
    let closing = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        assert_eq!(close(&closing, false), Err(native(PANICKED)));
    }));
    assert_eq!(
        redial(&owner).join().expect("the panic left the rebuild"),
        Err(TransportError::Closed)
    );
    assert!(owner.shared.inner.lock_poison().rebuild.is_none());
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(factory.closes.load(Ordering::SeqCst), 3);
    assert_eq!(owner.health().state, SessionState::Closed);
}
