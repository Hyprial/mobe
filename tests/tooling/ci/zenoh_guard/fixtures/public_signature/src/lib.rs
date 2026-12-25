pub struct Transport {
    session: zenoh::Session,
}

impl Transport {
    pub fn session(&self) -> zenoh::Session {
        self.session.clone()
    }
}
