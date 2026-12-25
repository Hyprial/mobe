use zenoh::info::{LinkEvent, TransportEvent};

fn inspect(transport: &TransportEvent, link: &LinkEvent) {
    let _ = (transport, link);
}
