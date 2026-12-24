use std::time::{Duration, Instant};

use mobe_transport::diagnostics::{DiagnosticEvent, LinkDiagnostics, LinkIdentity, LinkKind};

fn link(src: &str, dst: &str) -> LinkIdentity {
    LinkIdentity {
        zid: "zid-1".to_owned(),
        src: src.to_owned(),
        dst: dst.to_owned(),
    }
}

fn put_event(event: DiagnosticEvent) -> mobe_transport::diagnostics::LinkEvent {
    match event {
        DiagnosticEvent::Link(event) => event,
        other => panic!("expected link event, got {other:?}"),
    }
}

#[test]
fn put_then_delete_uses_put_attribution_and_age() {
    let mut diagnostics = LinkDiagnostics::new(16);
    diagnostics.set_endpoint_peers([("peer-a".to_owned(), "tcp/127.0.0.1:7447".to_owned())]);
    let started = Instant::now();
    diagnostics.record_put(link("tcp/127.0.0.1:50000", "tcp/127.0.0.1:7447"), started);

    let event = put_event(diagnostics.record_delete(
        link("tcp/127.0.0.1:50000", "tcp/127.0.0.1:7447"),
        started + Duration::from_millis(37),
        None,
        None,
    ));

    assert_eq!(event.kind, LinkKind::Delete);
    assert_eq!(event.peer_node.as_deref(), Some("peer-a"));
    assert_eq!(event.local_ephemeral_port, Some(50000));
    assert_eq!(event.peer_map_port, Some(7447));
    assert_eq!(event.age_ms, Some(37));
    assert_eq!(event.reason.as_deref(), Some("native-cause-unavailable"));
    assert_eq!(event.zenoh_link_delete_count, 1);
}

#[test]
fn delete_without_put_and_duplicate_delete_are_counted_with_null_age() {
    let mut diagnostics = LinkDiagnostics::new(16);
    let identity = link("tcp/127.0.0.1:50001", "tcp/127.0.0.1:7448");
    let first = put_event(diagnostics.record_delete(identity.clone(), Instant::now(), None, None));
    let second = put_event(diagnostics.record_delete(identity, Instant::now(), None, None));

    assert_eq!(first.age_ms, None);
    assert_eq!(second.age_ms, None);
    assert_eq!(first.zenoh_link_delete_count, 1);
    assert_eq!(second.zenoh_link_delete_count, 2);
}

#[test]
fn native_reason_wins_over_session_close_reason() {
    let mut diagnostics = LinkDiagnostics::new(16);
    let identity = link("tcp/127.0.0.1:50002", "tcp/127.0.0.1:7449");

    let native = put_event(diagnostics.record_delete(
        identity.clone(),
        Instant::now(),
        Some("remote reset"),
        Some("reconfigure"),
    ));
    let local = put_event(diagnostics.record_delete(
        identity.clone(),
        Instant::now(),
        None,
        Some("recovery-race-close"),
    ));
    let unavailable = put_event(diagnostics.record_delete(identity, Instant::now(), None, None));

    assert_eq!(native.reason.as_deref(), Some("remote reset"));
    assert_eq!(
        local.reason.as_deref(),
        Some("session_close:recovery-race-close")
    );
    assert_eq!(
        unavailable.reason.as_deref(),
        Some("native-cause-unavailable")
    );
}

#[test]
fn remap_does_not_rewrite_attribution_saved_by_put() {
    let mut diagnostics = LinkDiagnostics::new(16);
    let started = Instant::now();
    let identity = link("tcp/127.0.0.1:50003", "tcp/127.0.0.1:7450");
    diagnostics.set_endpoint_peers([("peer-a".to_owned(), "tcp/127.0.0.1:7450".to_owned())]);
    diagnostics.record_put(identity.clone(), started);
    diagnostics.set_endpoint_peers([("peer-a".to_owned(), "tcp/127.0.0.1:7451".to_owned())]);

    let event = put_event(diagnostics.record_delete(
        identity,
        started + Duration::from_millis(2),
        None,
        None,
    ));

    assert_eq!(event.peer_node.as_deref(), Some("peer-a"));
    assert_eq!(event.peer_map_port, Some(7450));
    assert_eq!(diagnostics.map_peer_remap_count(), 1);
}

#[test]
fn bounded_queue_counts_dropped_events_and_listener_failure_is_emitted_once() {
    let mut diagnostics = LinkDiagnostics::new(1);
    diagnostics.record_put(
        link("tcp/127.0.0.1:50004", "tcp/127.0.0.1:7452"),
        Instant::now(),
    );
    diagnostics.record_put(
        link("tcp/127.0.0.1:50005", "tcp/127.0.0.1:7453"),
        Instant::now(),
    );
    diagnostics.listener_failed("declare failed");
    diagnostics.listener_failed("declare failed again");

    assert_eq!(diagnostics.dropped_count(), 2);
    let events = diagnostics.drain();
    assert_eq!(events.len(), 1);
}
