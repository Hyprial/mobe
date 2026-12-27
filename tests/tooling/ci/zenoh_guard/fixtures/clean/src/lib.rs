mod diagnostics;

pub enum TransportEvent {
    Local,
}

pub enum LinkEvent {
    Local,
}

pub struct Transport {
    session: zenoh::Session,
}

fn private_session() -> zenoh::Session {
    todo!()
}

pub fn put(transport: &Transport, key: &str) {
    let _ = (&transport.session, key, private_session);
}
