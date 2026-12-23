// A new session always receives the current peer mapping, including an empty
// one: an explicit empty mapping is a decision the new session must honour.
// The diagnostics hub already holds the same mapping, so this forwarding
// cannot produce a remap event, and no sink runs under the owner lock.
use std::mem;
use std::sync::Arc;

use super::{short_error, EventSink, Inner, SessionOwner};
use crate::{Session, SessionState, TransportEvent};

impl Inner {
    pub(super) fn install_open_session(
        &mut self,
        session: Arc<dyn Session>,
        event: TransportEvent,
        sink: Option<EventSink>,
        rebuild: &std::sync::Mutex<Option<crate::LockHolder>>,
    ) {
        if let Some(sink) = sink {
            session.set_event_sink(sink);
        }
        session.set_endpoint_peers(self.endpoint_peers.clone());
        for declaration in &mut self.declarations {
            if let Some(mut registration) = declaration.registration.take() {
                registration.disarm();
            }
        }
        self.session = Some(session);
        self.state = SessionState::Open;
        self.generation += 1;
        self.recovery_attempts = 0;
        self.replay_missing();
        if self.recovery_last_error.is_some() {
            self.events.push(TransportEvent::SessionReplayFailed);
        }
        self.events.push(event);
        self.reopen_error = None;
        self.finish_foreground_rebuild(rebuild, Ok(()));
    }

    pub(super) fn take_completed_replay_hooks(&mut self) -> Vec<Arc<dyn Fn() + Send + Sync>> {
        if self.recovery_last_error.is_some() {
            return Vec::new();
        }
        mem::take(&mut self.replay_completion_hooks)
    }

    fn replay_missing(&mut self) {
        let session = self.session.as_deref().expect("open session for replay");
        let mut first_error = None;
        for declaration in self
            .declarations
            .iter_mut()
            .filter(|d| d.registration.is_none())
        {
            match (declaration.replay)(session) {
                Ok(registration) => declaration.registration = Some(registration),
                Err(error) => {
                    first_error.get_or_insert(error);
                }
            }
        }
        self.recovery_last_error = first_error.as_ref().map(short_error);
        if first_error.is_none() {
            self.recovery_attempts = 0;
        }
    }
}

impl SessionOwner {
    pub(super) fn retry_missing_declarations(&self, generation: u64) {
        let hooks = {
            let mut inner = self.shared.inner.lock_poison();
            if inner.state != SessionState::Open
                || inner.generation != generation
                || inner.recovery_last_error.is_none()
            {
                return;
            }
            inner.recovery_attempts = inner.recovery_attempts.saturating_add(1);
            inner.replay_missing();
            inner.take_completed_replay_hooks()
        };
        for hook in hooks {
            hook();
        }
    }
}
