// Installation publishes the attempt's own lifecycle events while ``inner``
// is still held, before waiters wake and before any completion hook runs, so
// no close or competing rebuild can overtake them. All values come from this
// attempt: the candidate's zid and close-once flag, the configuration it
// opened with, and the replay result just computed here. The lock order is
// ``inner`` then the hub's sender; nothing takes ``inner`` holding a hub
// lock, and delivery stays on the hub's own thread.
use std::mem;
use std::sync::Arc;

use super::{error_type, short_error, Announce, Inner, Opened, SessionOwner};
use crate::{SessionState, TransportEvent};

impl Inner {
    pub(super) fn install_open_session(
        &mut self,
        opened: Opened,
        event: TransportEvent,
        announced: crate::TransportConfig,
        announce: Option<Announce>,
        hub: &crate::diagnostics::DiagnosticHub,
    ) {
        for declaration in &mut self.declarations {
            if let Some(mut registration) = declaration.registration.take() {
                registration.disarm();
            }
        }
        let zid = opened
            .session
            .zid()
            .unwrap_or_else(|| "unavailable".to_owned());
        let attempts = u64::from(self.recovery_attempts) + 1;
        self.session = Some(opened);
        self.state = SessionState::Open;
        self.generation += 1;
        self.recovery_attempts = 0;
        self.replay_missing();
        if self.recovery_last_error.is_some() {
            self.events.push(TransportEvent::SessionReplayFailed);
        }
        self.events.push(event);
        self.reopen_error = None;
        let replay_error = self.recovery_last_error.clone();
        let replay_error_type = self.recovery_error_type.clone();
        match announce {
            Some(Announce::Reconfigure(reason)) => {
                hub.session_opened(&zid, &announced, reason);
                hub.session_rebuilt(&zid, &announced);
                if let Some(detail) = replay_error {
                    hub.session_replay_failed(
                        detail,
                        replay_error_type.as_deref().unwrap_or("Native"),
                    );
                }
            }
            Some(Announce::Recovery) => {
                if let Some(detail) = replay_error {
                    hub.session_replay_failed(
                        detail,
                        replay_error_type.as_deref().unwrap_or("Native"),
                    );
                }
                hub.session_reopened(&zid, attempts);
            }
            None => {}
        }
        self.finish_foreground_rebuild(Ok(()));
    }

    pub(super) fn take_completed_replay_hooks(&mut self) -> Vec<Arc<dyn Fn() + Send + Sync>> {
        if self.recovery_last_error.is_some() {
            return Vec::new();
        }
        mem::take(&mut self.replay_completion_hooks)
    }

    fn replay_missing(&mut self) {
        let session = self
            .session
            .as_ref()
            .expect("open session for replay")
            .session
            .as_ref();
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
        self.recovery_error_type = first_error.as_ref().map(error_type);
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
