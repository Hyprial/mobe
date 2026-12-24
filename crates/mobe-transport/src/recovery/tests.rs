use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use super::*;
use crate::test_support::{count, names, owner_with_events, owner_with_names, stop, TestFactory};

#[test]
fn poisoned_mutex_keeps_transport_lock_usable() {
    let owner =
        SessionOwner::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap();
    let shared = Arc::clone(&owner.shared);
    let thread = thread::spawn(move || {
        let _guard = shared.inner.lock().unwrap();
        panic!("inject lock poison");
    });
    assert!(thread.join().is_err());
    assert_eq!(owner.health().state, SessionState::Open);
}

fn field(
    seen: &crate::test_support::EventLog,
    event_name: &str,
    key: &str,
) -> Option<crate::DiagnosticValue> {
    seen.lock().unwrap().iter().find_map(|event| match event {
        TransportEvent::Diagnostic { name, fields } if *name == event_name => fields
            .iter()
            .find(|(field, _)| *field == key)
            .map(|(_, value)| value.clone()),
        _ => None,
    })
}

#[test]
fn recovery_emits_reopened_with_the_attempt_number() {
    let (owner, seen) = owner_with_events(Arc::new(TestFactory));
    owner.recover().unwrap();
    stop(&owner);
    assert_eq!(
        field(&seen, "zenoh.session.reopened", "attempts"),
        Some(crate::DiagnosticValue::Integer(1)),
        "a successful degraded recovery reports its attempt: {:?}",
        seen.lock().unwrap()
    );
    assert!(field(&seen, "zenoh.session.reopened", "zid").is_some());
}

#[test]
fn a_failed_replay_emits_replay_failed_before_reopened() {
    let (owner, seen) = owner_with_events(Arc::new(TestFactory));
    let calls = Arc::new(AtomicUsize::new(0));
    let replay_calls = Arc::clone(&calls);
    owner
        .register_declaration(Arc::new(move |_session| {
            if replay_calls.fetch_add(1, Ordering::SeqCst) == 0 {
                Ok(crate::Registration::with_close_action(|| {}))
            } else {
                Err(TransportError::Native("replay boom".to_owned()))
            }
        }))
        .unwrap();
    owner.recover().unwrap();
    stop(&owner);
    let detail = field(&seen, "zenoh.session.replay_failed", "detail");
    assert!(
        matches!(
            detail,
            Some(crate::DiagnosticValue::Text(ref detail))
                if detail.ends_with("replay boom") && detail.chars().count() <= 300
        ),
        "the replay failure is reported as Python's str(error)[:300]: {:?}",
        seen.lock().unwrap()
    );
    assert!(field(&seen, "zenoh.session.replay_failed", "errorType").is_some());
    let names = names(&seen);
    let failed = names
        .iter()
        .position(|name| *name == "zenoh.session.replay_failed");
    let reopened = names
        .iter()
        .position(|name| *name == "zenoh.session.reopened");
    assert!(
        matches!((failed, reopened), (Some(failed), Some(reopened)) if failed < reopened),
        "replay_failed comes before reopened: {names:?}"
    );
}

#[test]
fn forty_reconfigures_report_forty_one_opens_and_forty_one_closes() {
    let (owner, seen) = owner_with_names();
    for _ in 0..40 {
        owner.reconfigure(TransportConfig::default()).unwrap();
    }
    owner.close(Some(Duration::from_secs(5))).unwrap();
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    assert_eq!(count(&seen, "zenoh.session.opened"), 41, "{seen:?}");
    assert_eq!(count(&seen, "zenoh.session.closed"), 41, "{seen:?}");
}

#[test]
fn a_completion_hook_that_closes_still_sees_the_install_events_in_order() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    let _registration = owner.on_rebuild_complete(Arc::new(move || {
        closing.close(Some(Duration::from_secs(5))).unwrap();
    }));
    owner.reconfigure(TransportConfig::default()).unwrap();
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    let opened = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.opened")
        .expect("the installed session reports opened");
    let rebuilt = seen
        .iter()
        .position(|name| *name == "zenoh.session.rebuilt")
        .expect("the installed session reports rebuilt");
    let last_closed = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.closed")
        .expect("the hook's close reports closed");
    assert!(
        opened < rebuilt && rebuilt < last_closed,
        "opened, rebuilt, closed must stay in that order: {seen:?}"
    );
    assert_eq!(count(&seen, "zenoh.session.opened"), 2, "{seen:?}");
    assert_eq!(count(&seen, "zenoh.session.closed"), 2, "{seen:?}");
}

#[test]
fn a_before_install_hook_that_closes_cancels_its_own_attempt() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        closing.close(Some(Duration::from_secs(2))).unwrap();
    }));
    let started = Instant::now();
    let result = owner.reconfigure(TransportConfig::default());
    assert!(result.is_err(), "the closed attempt cannot install");
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "a hook closing its own attempt must not wait for itself"
    );
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    assert!(
        !seen.contains(&"zenoh.session.rebuilt"),
        "a cancelled installation reports no rebuilt: {seen:?}"
    );
}

#[test]
fn a_before_install_hook_closing_through_another_lane_cancels_its_own_attempt() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        let lane = closing.clone();
        let started = Instant::now();
        let result = std::thread::spawn(move || lane.close(Some(Duration::from_secs(2))))
            .join()
            .unwrap();
        assert_eq!(
            result,
            Ok(()),
            "a close on the authority's own lane must not wait for this hook"
        );
        assert!(started.elapsed() < Duration::from_secs(3));
    }));
    let result = owner.reconfigure(TransportConfig::default());
    assert_eq!(result, Err(TransportError::Closed));
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    assert!(
        !seen.contains(&"zenoh.session.rebuilt"),
        "a cancelled installation reports no rebuilt: {seen:?}"
    );
}

#[test]
fn a_completion_hook_closing_through_another_lane_sees_the_install_events() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    let _registration = owner.on_rebuild_complete(Arc::new(move || {
        let lane = closing.clone();
        std::thread::spawn(move || lane.close(Some(Duration::from_secs(5))))
            .join()
            .unwrap()
            .unwrap();
    }));
    owner.reconfigure(TransportConfig::default()).unwrap();
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    let opened = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.opened")
        .expect("the installed session reports opened");
    let rebuilt = seen
        .iter()
        .position(|name| *name == "zenoh.session.rebuilt")
        .expect("the installed session reports rebuilt");
    let last_closed = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.closed")
        .expect("the lane's close reports closed");
    assert!(
        opened < rebuilt && rebuilt < last_closed,
        "opened, rebuilt, closed must stay in that order: {seen:?}"
    );
    assert_eq!(count(&seen, "zenoh.session.opened"), 2, "{seen:?}");
    assert_eq!(count(&seen, "zenoh.session.closed"), 2, "{seen:?}");
}
