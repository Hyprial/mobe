// The only module that touches Zenoh's unstable listener APIs and event
// accessors, as scripts/ci/check_rust_zenoh_deps.py requires.
//
// Both listeners are declared with history, like the Python transport's, so a
// link that is already up when the session is declared is reported as a PUT.
// A link callback reads its own session's close reason at callback time: a
// DELETE that arrives after this session was closed is still a real event,
// and its reason is the one recorded for the session it belonged to. Zenoh
// 1.9.0 delivers no DELETE for a session's own close (measured), so no close
// event is invented here.
use std::any::Any;
use std::sync::{Arc, Mutex, PoisonError};

use zenoh::handlers::Callback;
use zenoh::sample::SampleKind;
use zenoh::session::{LinkEvent, TransportEvent};
use zenoh::Wait;

use super::{DiagnosticHub, LinkIdentity};

/// The close reason of one session, shared with its link listener.
pub(crate) type CloseReason = Arc<Mutex<Option<String>>>;

pub(crate) fn close_reason() -> CloseReason {
    Arc::new(Mutex::new(None))
}

pub(crate) fn mark_closing(reason: &CloseReason, value: &str) {
    *reason.lock().unwrap_or_else(PoisonError::into_inner) = Some(value.to_owned());
}

/// Keeps the declared listeners alive for as long as the session does.
pub(crate) struct Listeners {
    #[allow(dead_code)]
    handles: Vec<Box<dyn Any + Send + Sync>>,
}

pub(crate) fn zid(session: &zenoh::Session) -> String {
    session.zid().to_string()
}

pub(crate) fn declare(
    session: &zenoh::Session,
    hub: &Arc<DiagnosticHub>,
    closing: CloseReason,
) -> Listeners {
    let mut handles: Vec<Box<dyn Any + Send + Sync>> = Vec::new();
    let declared = declare_all(session, hub, closing, &mut handles);
    if let Err(error) = declared {
        handles.clear();
        let name = std::any::type_name_of_val(&error);
        hub.listener_failed(name.rsplit("::").next().unwrap_or(name));
    }
    Listeners { handles }
}

fn declare_all(
    session: &zenoh::Session,
    hub: &Arc<DiagnosticHub>,
    closing: CloseReason,
    handles: &mut Vec<Box<dyn Any + Send + Sync>>,
) -> zenoh::Result<()> {
    let transport_hub = Arc::clone(hub);
    let transports = session
        .info()
        .transport_events_listener()
        .history(true)
        .with(Callback::new(Arc::new(move |event: TransportEvent| {
            let kind = kind(event.kind());
            let transport = event.transport();
            transport_hub.transport_event(
                kind,
                transport.zid().to_string(),
                transport.whatami().to_string(),
            );
        })))
        .wait()?;
    handles.push(Box::new(transports));
    let link_hub = Arc::clone(hub);
    let links = session
        .info()
        .link_events_listener()
        .history(true)
        .with(Callback::new(Arc::new(move |event: LinkEvent| {
            let link = event.link();
            let identity = LinkIdentity {
                zid: link.zid().to_string(),
                src: link.src().to_string(),
                dst: link.dst().to_string(),
            };
            match event.kind() {
                SampleKind::Put => link_hub.link_put(identity),
                SampleKind::Delete => {
                    let reason = closing
                        .lock()
                        .unwrap_or_else(PoisonError::into_inner)
                        .clone();
                    link_hub.link_delete(identity, reason);
                }
            }
        })))
        .wait()?;
    handles.push(Box::new(links));
    Ok(())
}

fn kind(value: SampleKind) -> &'static str {
    match value {
        SampleKind::Put => "put",
        SampleKind::Delete => "delete",
    }
}

#[cfg(test)]
mod tests;
