// A rebuild retains the usual 5-second close attempt, then waits within an
// 11-second total budget. Zenoh 1.9.0 allows 10 seconds for native close. The
// extra second covers worker scheduling and shutdown of local callback workers.
use std::sync::{Arc, PoisonError};
use std::time::{Duration, Instant};

use super::{lock_poison, validate_rebuild, Inner, SessionOwner};
use crate::deadline::{lock_before, remaining};
use crate::{
    Session, SessionFactory, SessionState, TransportError, TransportEvent, TransportResult,
};

pub(super) const SESSION_CLOSE_BUDGET: Duration = Duration::from_secs(5);
const REBUILD_CLOSE_BUDGET: Duration = Duration::from_secs(11);

impl Inner {
    pub(super) fn retire_session(&mut self) -> Option<Arc<dyn Session>> {
        if let Some(session) = self.session.take() {
            self.retiring_session = Some(session);
        }
        self.retiring_session.clone()
    }
}

impl SessionOwner {
    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let end = Instant::now() + deadline.unwrap_or(Duration::from_secs(5));
        let _closing = lock_before(&self.shared.closing, end)?;
        {
            let mut inner = lock_before(&self.shared.inner, end)?;
            if inner.state == SessionState::Closed {
                return Ok(());
            }
            inner.state = SessionState::Closing;
            inner.finish_foreground_rebuild(Err(TransportError::Closed));
        }
        self.shared.recovery.cancel_and_join(end)?;
        let session = {
            let mut inner = lock_before(&self.shared.inner, end)?;
            while inner.active_queries > 0 {
                let (next, _) = self
                    .shared
                    .query_changed
                    .wait_timeout(inner, remaining(end)?)
                    .unwrap_or_else(PoisonError::into_inner);
                inner = next;
            }
            inner
                .session
                .clone()
                .or_else(|| inner.retiring_session.clone())
        };
        if let Some(session) = session {
            session.close(Some(remaining(end)?))?;
        }
        remaining(end)?;
        let mut inner = lock_before(&self.shared.inner, end)?;
        inner.session = None;
        inner.retiring_session = None;
        inner.state = SessionState::Closed;
        inner.events.push(TransportEvent::SessionClosed);
        Ok(())
    }

    pub(super) fn finish_retiring_session(
        &self,
        factory: &dyn SessionFactory,
        session: Option<Arc<dyn Session>>,
        generation: u64,
    ) -> TransportResult<Option<TransportError>> {
        let close_error = if let Some(session) = session {
            let end = Instant::now() + REBUILD_CLOSE_BUDGET;
            match factory.close_for_rebuild(Arc::clone(&session), Some(SESSION_CLOSE_BUDGET)) {
                Err(TransportError::Timeout) => {
                    factory.close_for_rebuild(session, Some(remaining(end)?))?
                }
                result => result?,
            }
        } else {
            None
        };
        let mut inner = lock_poison(&self.shared.inner);
        validate_rebuild(&inner, generation)?;
        inner.retiring_session = None;
        Ok(close_error)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::{mpsc, Arc};
    use std::thread;

    use super::*;
    use crate::{session::ZenohSessionFactory, TransportConfig};

    #[test]
    fn close_times_out_while_waiting_for_the_initial_state_lock() {
        let owner =
            SessionOwner::with_factory(TransportConfig::default(), Arc::new(ZenohSessionFactory))
                .unwrap();
        let inner = owner.shared.inner.lock().unwrap();
        let closing = owner.clone();
        let (send, receive) = mpsc::channel();
        let worker = thread::spawn(move || {
            send.send(closing.close(Some(Duration::from_millis(25))))
                .unwrap();
        });

        let result = receive.recv_timeout(Duration::from_secs(2));
        drop(inner);
        worker.join().unwrap();
        assert_eq!(result.unwrap(), Err(TransportError::Timeout));
        owner.close(Some(Duration::from_secs(2))).unwrap();
    }
}
