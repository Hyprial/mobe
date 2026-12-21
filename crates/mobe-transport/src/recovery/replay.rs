use std::mem;
use std::sync::Arc;
use std::time::Duration;

use super::{ensure_accepting, lock_poison, short_error, validate_rebuild, Inner, SessionOwner};
use crate::{Session, SessionState, TransportError, TransportEvent, TransportResult};

impl Inner {
    pub(super) fn install_open_session(
        &mut self,
        session: Arc<dyn Session>,
        event: TransportEvent,
    ) {
        if let Some(sink) = self.event_sink.clone() {
            session.set_event_sink(sink);
        }
        if !self.endpoint_peers.is_empty() {
            session.set_endpoint_peers(self.endpoint_peers.clone());
        }
        for declaration in &mut self.declarations {
            if let Some(mut registration) = declaration.registration.take() {
                registration.disarm();
            }
        }
        self.session = Some(session);
        self.state = SessionState::Open;
        self.generation += 1;
        self.recovery_attempts = 0;
        self.replay_completion_hooks.clear();
        self.replay_missing();
        if self.recovery_last_error.is_some() {
            self.events.push(TransportEvent::SessionReplayFailed);
        }
        self.events.push(event);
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
            let mut inner = lock_poison(&self.shared.inner);
            if inner.state != SessionState::Open
                || inner.generation != generation
                || inner.recovery_last_error.is_none()
            {
                return;
            }
            inner.recovery_attempts = inner.recovery_attempts.saturating_add(1);
            inner.replay_missing();
            if inner.recovery_last_error.is_some() {
                return;
            }
            mem::take(&mut inner.replay_completion_hooks)
        };
        for hook in hooks {
            hook();
        }
    }

    pub(super) fn reopen_for_put(&self, generation: u64) -> TransportResult<()> {
        let _reopening = lock_poison(&self.shared.put_reopen);
        let (factory, config, old_session) = {
            let mut inner = lock_poison(&self.shared.inner);
            ensure_accepting(&inner)?;
            if inner.generation != generation {
                return Ok(());
            }
            let old_session = inner.session.take().ok_or(TransportError::Closed)?;
            inner.state = SessionState::Rebuilding;
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                old_session,
            )
        };

        let _ = factory.close(old_session, Some(Duration::from_secs(5)));
        let candidate = factory.open(&config);
        let mut inner = lock_poison(&self.shared.inner);
        if let Err(error) = validate_rebuild(&inner, generation) {
            drop(inner);
            if let Ok(session) = candidate {
                let _ = factory.close(session, Some(Duration::from_secs(5)));
            }
            return Err(error);
        }
        match candidate {
            Ok(session) => {
                inner.install_open_session(session, TransportEvent::SessionReopened);
                Ok(())
            }
            Err(error) => {
                inner.state = SessionState::Degraded;
                inner.recovery_attempts = 0;
                inner.recovery_last_error = Some(short_error(&error));
                Err(error)
            }
        }
    }
}
