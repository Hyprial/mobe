// Reconfigure reserves the current session while draining it. The owner lock
// remains available to data operations and to close, which cancels the drain.
use std::mem;
use std::sync::{Mutex, MutexGuard, PoisonError, TryLockError};
use std::thread;
use std::time::{Duration, Instant};

use super::data::DEFAULT_LOCK_WAIT;
use super::{ensure_accepting, lock_poison, Inner, SessionOwner};
use crate::{SessionState, TransportError, TransportEvent, TransportResult};

pub(super) const REBUILD_QUERY_DRAIN_BUDGET: Duration = Duration::from_secs(5);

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
            inner.stop_query_admission();
            self.shared.query_changed.notify_all();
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
            inner.session.clone()
        };
        if let Some(session) = session {
            session.close(Some(remaining(end)?))?;
        }
        remaining(end)?;
        let _unfinished;
        let mut inner = lock_before(&self.shared.inner, end)?;
        _unfinished = mem::take(&mut inner.unfinished_sessions);
        inner.session = None;
        inner.state = SessionState::Closed;
        inner.events.push(TransportEvent::SessionClosed);
        Ok(())
    }

    pub(super) fn wait_for_reconfigure_drain<'a>(
        &self,
        inner: MutexGuard<'a, Inner>,
        deadline: Instant,
    ) -> TransportResult<MutexGuard<'a, Inner>> {
        let (inner, _) = self
            .shared
            .query_changed
            .wait_timeout_while(inner, remaining(deadline)?, |inner| {
                inner.draining_for_reconfigure && inner.state == SessionState::Open
            })
            .unwrap_or_else(PoisonError::into_inner);
        remaining(deadline)?;
        Ok(inner)
    }

    pub(super) fn lock_drained_for_reconfigure(&self) -> TransportResult<MutexGuard<'_, Inner>> {
        let end = Instant::now() + DEFAULT_LOCK_WAIT;
        let mut inner = self.lock_open_session(end)?;
        while inner.draining_for_reconfigure {
            drop(self.wait_for_reconfigure_drain(inner, end)?);
            inner = self.lock_open_session(end)?;
        }
        let session = inner.session.clone().ok_or(TransportError::Closed)?;
        if session.is_closed() {
            return Ok(inner);
        }
        inner.draining_for_reconfigure = true;
        session.pause_query_admission();
        drop(inner);

        let drained = session.wait_for_rebuild_queries(Instant::now() + REBUILD_QUERY_DRAIN_BUDGET);
        let mut inner = lock_poison(&self.shared.inner);
        inner.draining_for_reconfigure = false;
        self.shared.query_changed.notify_all();
        ensure_accepting(&inner)?;
        if let Err(error) = drained {
            inner.resume_query_admission();
            return Err(error);
        }
        Ok(inner)
    }
}

pub(super) fn remaining(end: Instant) -> TransportResult<Duration> {
    end.checked_duration_since(Instant::now())
        .filter(|duration| !duration.is_zero())
        .ok_or(TransportError::Timeout)
}

pub(super) fn lock_before<T>(mutex: &Mutex<T>, end: Instant) -> TransportResult<MutexGuard<'_, T>> {
    loop {
        match mutex.try_lock() {
            Ok(guard) => return Ok(guard),
            Err(TryLockError::Poisoned(error)) => return Ok(error.into_inner()),
            Err(TryLockError::WouldBlock) => {
                thread::sleep(remaining(end)?.min(Duration::from_millis(1)));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::{mpsc, Arc};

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
