// Reconfigure reserves the current session while draining it. The owner lock
// remains available to data operations and to close, which cancels the drain.
//
// The owner lock reports its holder. ``close`` waits on the query condition
// variable with the lock released, so a closer waiting there is not the holder
// and becomes it again when it wakes up.
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::rebuild::{rebuild_close_deadline, Reservation, SESSION_CLOSE_BUDGET};
use super::{ensure_accepting, ensure_not_closing, lock_poison, Inner, SessionOwner};
use crate::deadline::{lock_before, remaining, TrackedGuard};
use crate::{SessionFactory, SessionState, TransportError, TransportEvent, TransportResult};

pub(super) const REBUILD_QUERY_DRAIN_BUDGET: Duration = Duration::from_secs(5);

impl SessionOwner {
    /// Closing is set and every waiter answered at once. Close then waits only
    /// for a producer that is closing the installed session; one that is
    /// opening is cancelled by the state. An opened candidate is closed here,
    /// because its producer may be held up in a hook. One may still appear while
    /// close runs, so the step that sets Closed checks again under the same lock.
    /// One that is registered after that, whether its open was still running or had
    /// just returned, is closed by its producer; if that fails it sets Closing
    /// again, and the next close tries it. A native close that
    /// failed still stops the shared workers; the error is returned and the
    /// next close tries that session again.
    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let end = Instant::now() + deadline.unwrap_or(Duration::from_secs(5));
        let _closing = lock_before(&self.shared.closing, end)?;
        let rebuild = {
            let mut inner = self.shared.inner.lock_before(end)?;
            if inner.state == SessionState::Closed && !inner.candidate_open() {
                return Ok(());
            }
            inner.state = SessionState::Closing;
            inner.stop_query_admission();
            if let Some(rebuild) = &inner.rebuild {
                rebuild.cancel();
            }
            self.shared.query_changed.notify_all();
            inner.rebuild.clone()
        };
        self.shared.recovery.cancel();
        if let Some(rebuild) = &rebuild {
            rebuild.wait_retired(end)?;
        }
        let (opened, factory) = {
            let mut inner = self.shared.inner.lock_before(end)?;
            while inner.active_queries > 0 {
                let (next, _) = inner.wait_timeout(&self.shared.query_changed, remaining(end)?);
                inner = next;
            }
            let opened = inner
                .session
                .clone()
                .or_else(|| inner.retiring_session.clone());
            (opened, Arc::clone(&inner.factory))
        };
        let no_session = opened.is_none();
        let without_candidate =
            |inner| self.without_candidate(inner, factory.as_ref(), rebuild.as_deref(), end);
        let inner = self.shared.inner.lock_before(end);
        let mut closed = inner.and_then(without_candidate).map(drop);
        if let Some(opened) = opened.filter(|_| closed.is_ok()) {
            opened.session.mark_closing("transport-close");
            closed = remaining(end).and_then(|budget| opened.session.close(Some(budget)));
            if closed.is_ok() {
                *lock_poison(&self.shared.callback_workers_still_running) =
                    opened.session.callback_workers_still_running();
                opened.emit_closed(&self.shared.diagnostics, "transport-close");
            }
        }
        if matches!(
            closed,
            Err(TransportError::Timeout | TransportError::CloseQueryDrainTimeout)
        ) {
            return closed;
        }
        let stopped = factory.shutdown_workers(end);
        closed?;
        let still_running = stopped?;
        if no_session {
            *lock_poison(&self.shared.callback_workers_still_running) = still_running;
        }
        let mut inner = without_candidate(self.shared.inner.lock_poison())?;
        inner.replaced_queries.clear();
        inner.session = None;
        inner.retiring_session = None;
        inner.state = SessionState::Closed;
        inner.events.push(TransportEvent::SessionClosed);
        Ok(())
    }

    /// Close the candidate and answer the owner lock, held since the check that
    /// none is left. A producer may be closing it already; its result counts.
    fn without_candidate<'a>(
        &'a self,
        mut inner: TrackedGuard<'a, Inner>,
        factory: &dyn SessionFactory,
        rebuild: Option<&Reservation>,
        end: Instant,
    ) -> TransportResult<TrackedGuard<'a, Inner>> {
        while inner.candidate_open() {
            let budget = remaining(end)?;
            let Some(candidate) = inner.take_candidate() else {
                (inner, _) = inner.wait_timeout(&self.shared.query_changed, budget);
                continue;
            };
            drop(inner);
            let reason = rebuild.map_or("transport-close", Reservation::rejected_by_close);
            let budget = budget.min(SESSION_CLOSE_BUDGET);
            self.shared
                .close_candidate(factory, candidate, reason, budget)?;
            inner = self.shared.inner.lock_before(end)?;
        }
        Ok(inner)
    }

    pub(super) fn wait_for_reconfigure_drain<'a>(
        &self,
        inner: TrackedGuard<'a, Inner>,
        deadline: Instant,
    ) -> TransportResult<TrackedGuard<'a, Inner>> {
        let (inner, _) =
            inner.wait_timeout_while(&self.shared.query_changed, remaining(deadline)?, |inner| {
                inner.draining_for_reconfigure && inner.state == SessionState::Open
            });
        remaining(deadline)?;
        Ok(inner)
    }

    fn lock_for_reconfigure(&self, end: Instant) -> TransportResult<TrackedGuard<'_, Inner>> {
        loop {
            let inner = self.shared.inner.lock_before(end)?;
            ensure_not_closing(&inner)?;
            if let Some(rebuild) = inner.rebuild.clone() {
                let foreground = rebuild.foreground;
                drop(inner);
                let answer = rebuild.wait(end);
                if foreground {
                    answer?;
                }
                remaining(end)?;
            } else {
                return Ok(inner);
            }
        }
    }

    pub(super) fn lock_drained_for_reconfigure(
        &self,
    ) -> TransportResult<(TrackedGuard<'_, Inner>, Instant)> {
        let end = self.lock_wait_deadline()?;
        let mut inner = self.lock_for_reconfigure(end)?;
        while inner.draining_for_reconfigure {
            drop(self.wait_for_reconfigure_drain(inner, end)?);
            inner = self.lock_for_reconfigure(end)?;
        }
        let rebuild_end = rebuild_close_deadline(&self.shared);
        let Some(opened) = inner.session.clone() else {
            return Ok((inner, rebuild_end));
        };
        if opened.session.is_closed() {
            return Ok((inner, rebuild_end));
        }
        inner.draining_for_reconfigure = true;
        opened.session.pause_query_admission();
        drop(inner);

        let drained = opened
            .session
            .wait_for_rebuild_queries(rebuild_end.min(Instant::now() + REBUILD_QUERY_DRAIN_BUDGET));
        let mut inner = self.shared.inner.lock_poison();
        inner.draining_for_reconfigure = false;
        self.shared.query_changed.notify_all();
        ensure_accepting(&inner)?;
        if let Err(error) = drained {
            inner.resume_query_admission();
            return Err(error);
        }
        Ok((inner, rebuild_end))
    }
}

#[cfg(test)]
mod tests;
