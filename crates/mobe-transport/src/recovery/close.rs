// A rebuild retains the usual 5-second close attempt, then waits within an
// 11-second total budget. Zenoh 1.9.0 allows 10 seconds for native close. The
// extra second covers worker scheduling and shutdown of local callback workers.
// Reconfigure reserves the current session while draining it. The owner lock
// remains available to data operations and to close, which cancels the drain.
//
// The owner lock reports its holder. ``close`` waits on the query condition
// variable with the lock released, so a closer waiting there is not the holder
// and becomes it again when it wakes up.
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::{ensure_accepting, validate_rebuild, Inner, SessionOwner};
use crate::deadline::{lock_before, remaining, TrackedGuard};
use crate::{SessionFactory, SessionState, TransportError, TransportEvent, TransportResult};

pub(super) const SESSION_CLOSE_BUDGET: Duration = Duration::from_secs(5);
const REBUILD_CLOSE_BUDGET: Duration = Duration::from_secs(11);
const REBUILD_QUERY_DRAIN_BUDGET: Duration = Duration::from_secs(5);

impl Inner {
    pub(super) fn retire_session(&mut self) -> Option<super::Opened> {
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
            let mut inner = self.shared.inner.lock_before(end)?;
            if inner.state == SessionState::Closed {
                return Ok(());
            }
            inner.state = SessionState::Closing;
            if let Some(opened) = inner.session.as_ref().or(inner.retiring_session.as_ref()) {
                opened.session.stop_query_admission();
            }
            self.shared.query_changed.notify_all();
        }
        self.shared.recovery.cancel_and_join(end)?;
        self.wait_for_producer(end)?;
        let opened = {
            let mut inner = self.shared.inner.lock_before(end)?;
            while inner.active_queries > 0 {
                let (next, _) = inner.wait_timeout(&self.shared.query_changed, remaining(end)?);
                inner = next;
            }
            inner
                .session
                .clone()
                .or_else(|| inner.retiring_session.clone())
        };
        if let Some(opened) = opened {
            opened.session.mark_closing("transport-close");
            let result = opened.session.close(Some(remaining(end)?));
            if result.is_ok() {
                self.emit_closed(&opened, "transport-close");
            }
            result?;
        }
        remaining(end)?;
        let mut inner = self.shared.inner.lock_before(end)?;
        inner.session = None;
        inner.retiring_session = None;
        inner.state = SessionState::Closed;
        inner.events.push(TransportEvent::SessionClosed);
        Ok(())
    }

    /// Wait for the candidate producer, if one is reserved, so its install
    /// events are published or its candidate discarded before admission ends.
    /// A close called from inside that attempt's own hook cannot wait for
    /// itself: it cancels the installation instead.
    fn wait_for_producer(&self, end: Instant) -> TransportResult<()> {
        loop {
            let rebuild = self
                .shared
                .inner
                .lock_before(end)?
                .foreground_rebuild
                .clone();
            let Some(rebuild) = rebuild else {
                return Ok(());
            };
            if rebuild.is_producer_thread() || rebuild.in_hooks() {
                return Ok(());
            }
            match rebuild.wait(end) {
                Err(TransportError::Timeout) => {
                    if self.shared.inner.lock_poison().foreground_rebuild.is_some() {
                        return Err(TransportError::Timeout);
                    }
                }
                _ => return Ok(()),
            }
        }
    }

    pub(super) fn wait_for_reconfigure_drain<'a>(
        &self,
        inner: TrackedGuard<'a, Inner>,
        deadline: Instant,
    ) -> TransportResult<TrackedGuard<'a, Inner>> {
        let (inner, _) = inner.wait_timeout_while(
            &self.shared.query_changed,
            remaining(deadline)?,
            |inner| inner.draining_for_reconfigure && inner.state == SessionState::Open,
        );
        remaining(deadline)?;
        Ok(inner)
    }

    pub(super) fn lock_drained_for_reconfigure(&self) -> TransportResult<TrackedGuard<'_, Inner>> {
        let end = self.lock_wait_deadline()?;
        let mut inner = self.lock_open_session(end)?;
        while inner.draining_for_reconfigure {
            drop(self.wait_for_reconfigure_drain(inner, end)?);
            inner = self.lock_open_session(end)?;
        }
        let opened = inner.session.clone().ok_or(TransportError::Closed)?;
        if opened.session.is_closed() {
            return Ok(inner);
        }
        inner.draining_for_reconfigure = true;
        opened.session.pause_query_admission();
        drop(inner);

        let drained = opened
            .session
            .wait_for_rebuild_queries(Instant::now() + REBUILD_QUERY_DRAIN_BUDGET);
        let mut inner = self.shared.inner.lock_poison();
        inner.draining_for_reconfigure = false;
        self.shared.query_changed.notify_all();
        ensure_accepting(&inner)?;
        if let Err(error) = drained {
            opened.session.resume_query_admission();
            return Err(error);
        }
        Ok(inner)
    }

    /// Close the retired session of a rebuild and publish its close event.
    pub(super) fn close_retiring(
        &self,
        factory: &dyn SessionFactory,
        old_session: &Option<super::Opened>,
        generation: u64,
    ) -> TransportResult<Option<TransportError>> {
        if let Some(opened) = old_session.as_ref() {
            opened.session.mark_closing("reconfigure");
        }
        let closed = self.finish_retiring_session(factory, old_session.clone(), generation);
        if let Some(opened) = old_session.as_ref() {
            self.emit_closed(opened, "reconfigure");
        }
        closed
    }

    pub(super) fn finish_retiring_session(
        &self,
        factory: &dyn SessionFactory,
        session: Option<super::Opened>,
        generation: u64,
    ) -> TransportResult<Option<TransportError>> {
        let close_error = if let Some(opened) = session {
            let session = opened.session;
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
        let mut inner = self.shared.inner.lock_poison();
        validate_rebuild(&inner, generation)?;
        inner.retiring_session = None;
        Ok(close_error)
    }
}

#[cfg(test)]
mod tests;
