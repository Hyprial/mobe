use zenoh::info::{LinkEvent, TransportEvent};

fn watch(session: &zenoh::Session, transport: TransportEvent, link: LinkEvent) {
    session.info().transport_events_listener();
    session.info().link_events_listener();
    let _ = (transport.transport().zid(), link.link().src(), link.link().dst());
}
