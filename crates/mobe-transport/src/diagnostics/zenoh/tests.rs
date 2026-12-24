// Real sessions over loopback: a link listener reports a DELETE with the close
// reason saved for the session it was declared on.
use std::net::TcpListener;
use std::time::{Duration, Instant};

use zenoh::Wait;

use super::*;
use crate::test_support::wait_for;
use crate::{DiagnosticValue, TransportConfig, TransportEvent};

type Links = Arc<Mutex<Vec<(String, String, Option<String>)>>>;

fn open(listen: Vec<String>, connect: Vec<String>) -> zenoh::Session {
    let config = TransportConfig {
        listen,
        connect,
        ..TransportConfig::default()
    };
    let config = zenoh::Config::from_json5(&config.to_json5().unwrap()).unwrap();
    zenoh::open(config).wait().unwrap()
}

fn endpoint() -> String {
    let probe = TcpListener::bind("127.0.0.1:0").unwrap();
    format!("tcp/127.0.0.1:{}", probe.local_addr().unwrap().port())
}

fn hub(seen: &Links) -> Arc<DiagnosticHub> {
    let seen = Arc::clone(seen);
    DiagnosticHub::new(Some(Arc::new(move |event| {
        let TransportEvent::Diagnostic { name, fields } = event else {
            return;
        };
        if name != "zenoh.link.event" {
            return;
        }
        let text = |wanted: &str| {
            fields.iter().find_map(|(key, value)| match value {
                DiagnosticValue::Text(text) if *key == wanted => Some(text.clone()),
                _ => None,
            })
        };
        seen.lock()
            .unwrap()
            .push((text("kind").unwrap(), text("src").unwrap(), text("reason")));
    })))
    .unwrap()
}

fn count(seen: &Links, kind: &str) -> usize {
    seen.lock().unwrap().iter().filter(|e| e.0 == kind).count()
}

fn delete_reason(seen: &Links, at: &str) -> Option<String> {
    seen.lock()
        .unwrap()
        .iter()
        .find(|e| e.0 == "delete" && e.1.starts_with(at))
        .and_then(|e| e.2.clone())
}

#[test]
fn a_late_delete_of_the_old_session_uses_its_saved_close_reason() {
    let (old_at, new_at) = (endpoint(), endpoint());
    let old = open(vec![old_at.clone()], Vec::new());
    let new = open(vec![new_at.clone()], Vec::new());
    let seen = Links::default();
    let hub = hub(&seen);
    let old_reason = close_reason();
    let _old_listeners = declare(&old, &hub, Arc::clone(&old_reason));
    let _new_listeners = declare(&new, &hub, close_reason());
    let peer = open(Vec::new(), vec![old_at.clone(), new_at.clone()]);
    wait_for("both links", || count(&seen, "put") == 2);

    mark_closing(&old_reason, "recovery-race-close");
    peer.close().wait().unwrap();
    wait_for("both deletes", || count(&seen, "delete") == 2);
    hub.stop(Instant::now() + Duration::from_secs(5));

    let all = format!("{:?}", seen.lock().unwrap());
    assert_eq!(
        delete_reason(&seen, &old_at).as_deref(),
        Some("session_close:recovery-race-close"),
        "{all}"
    );
    assert_eq!(
        delete_reason(&seen, &new_at).as_deref(),
        Some("native-cause-unavailable"),
        "{all}"
    );
}
