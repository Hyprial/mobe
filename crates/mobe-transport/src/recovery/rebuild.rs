// One rebuild is one reservation, whoever runs it: inline reconfigure, the
// reopen worker, background recovery and the public ``recover``. At most one
// exists at a time. ``RebuildGuard`` owns it from reservation to installation;
// dropping the guard on any path, a panic in a user hook included, ends it.
//
// Retiring: the producer closes the old, installed session, which was reported
// ``opened``. ``closed`` is sent only after a native close that worked. After
// a failed one the session stays in the retiring slot, unreported, and belongs
// to close or to the next rebuild. Close waits for this phase only.
// The phase ends when no query handler of the old session runs any more. While
// one does, the rebuild fails, says which one, and is tried again later: the old
// session is closed, which frees its listener, but no new one is opened.
//
// Opening: everything from there to installation. Nothing is reported for the
// candidate. Close does not wait, neither for an open that is running nor for a
// session that is open but not registered in ``inner`` yet: it may answer success,
// the producer is then rejected and closes the session, and a failure of that
// sets Closing again, so the next close tries it. The state is checked before every open and,
// under ``inner``, after it and before and after the before hooks, so a cancelled
// candidate is never installed. An opened candidate is kept in ``inner``, and
// whoever takes it out closes it: the producer, or close, which would otherwise
// leave it open for as long as a before hook runs. When that fails it goes back:
// close reports the error and tries again next time, and a later rebuild closes
// it before it opens another. Close waits for a producer that is closing it, so
// it never reports success for a candidate that may still be open.
//
// Installation, its events and the end of the reservation are one step under
// ``inner``. Completion hooks run after it, when a panic or a close in a hook
// meets an ordinary installed session. The candidate refuses queries until its
// declarations are replayed; queries.rs says what else may hold them back.
//
// A guard dropped without an installation leaves Degraded and starts recovery,
// unless the transport is closing. Then it closes its candidate, if close has
// not taken it, outside ``inner``. A failure of that close is offered to the hub and is lost after
// the end marker: a producer thread never calls the Python logger.
//
// Lock order: ``inner``, then a reservation's own mutex or the hub's sender.
// Waiters hold only the reservation's mutex.
//
// A rebuild retains the usual 5-second close attempt, then uses one 11-second
// total budget. Reconfigure starts that budget before its initial query drain.
// The last attempt starts native close alongside its query wait,
// so a handler that outlasts that wait cannot keep the old listener bound.
// Zenoh 1.9.0 allows 10 seconds for native close; the extra second covers
// worker scheduling. Rebuild close does not wait for local callback workers.
// The last attempt always runs, with at least one second, also when waiting for
// the owner lock used up the budget: a rebuild never gives up on a session
// without having started its native close.
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use super::close::REBUILD_QUERY_DRAIN_BUDGET;
use super::{
    ensure_not_closing, error_type, lock_poison, short_error, unavailable, Announce, Inner, Opened,
    Shared,
};
use crate::deadline::{lock_before, remaining};
use crate::{
    SessionFactory, SessionState, TransportConfig, TransportError, TransportEvent, TransportResult,
};

pub(super) const SESSION_CLOSE_BUDGET: Duration = Duration::from_secs(5);
pub(super) const REBUILD_CLOSE_BUDGET: Duration = Duration::from_secs(11);
const LAST_CLOSE_BUDGET: Duration = Duration::from_secs(1);

pub(super) fn rebuild_close_deadline(shared: &Shared) -> Instant {
    Instant::now() + *lock_poison(&shared.rebuild_close_budget)
}

/// What others see of a rebuild. Operations wait for ``answer``, and only for
/// a foreground rebuild; close waits while ``retiring``.
pub(super) struct Reservation {
    pub(super) foreground: bool,
    progress: Mutex<Progress>,
    changed: Condvar,
}

struct Progress {
    retiring: bool,
    answer: Option<TransportResult<()>>,
}

impl Reservation {
    /// Close answers the waiters at once; the producer's phase is unaffected.
    pub(super) fn cancel(&self) {
        self.update(|progress| {
            progress.answer.get_or_insert(Err(TransportError::Closed));
        });
    }

    pub(super) fn finish(&self, answer: TransportResult<()>) {
        self.update(|progress| {
            progress.retiring = false;
            progress.answer.get_or_insert(answer);
        });
    }

    pub(super) fn wait(&self, end: Instant) -> TransportResult<()> {
        let progress = self.wait_while(end, |progress| progress.answer.is_none())?;
        progress
            .answer
            .clone()
            .unwrap_or(Err(TransportError::Timeout))
    }

    pub(super) fn rejected_by_close(&self) -> &'static str {
        if self.foreground {
            "transport-close-during-reconfigure"
        } else {
            "recovery-race-close"
        }
    }

    pub(super) fn wait_retired(&self, end: Instant) -> TransportResult<()> {
        self.wait_while(end, |progress| progress.retiring).map(drop)
    }

    fn update(&self, change: impl FnOnce(&mut Progress)) {
        change(&mut lock_poison(&self.progress));
        self.changed.notify_all();
    }

    fn wait_while(
        &self,
        end: Instant,
        pending: fn(&Progress) -> bool,
    ) -> TransportResult<MutexGuard<'_, Progress>> {
        let mut progress = lock_before(&self.progress, end)?;
        while pending(&progress) {
            (progress, _) = self
                .changed
                .wait_timeout(progress, remaining(end)?)
                .unwrap_or_else(PoisonError::into_inner);
        }
        Ok(progress)
    }
}

pub(super) struct RebuildGuard {
    pub(super) shared: Arc<Shared>,
    pub(super) reservation: Arc<Reservation>,
    pub(super) config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    old_session: Option<Opened>,
    failure: Option<TransportError>,
    tell_waiters: bool,
    installed: bool,
}

impl Inner {
    /// A candidate is waiting to be closed or is being closed.
    pub(super) fn candidate_open(&self) -> bool {
        self.candidate.is_some() || self.candidate_closing
    }

    /// The caller closes it with ``Shared::close_candidate``.
    pub(super) fn take_candidate(&mut self) -> Option<Opened> {
        let candidate = self.candidate.take();
        self.candidate_closing |= candidate.is_some();
        candidate
    }
}

impl Shared {
    /// Close a candidate taken out of ``inner``. When that fails it goes back,
    /// and a transport that was already closed has to be closed again. A panic
    /// counts as a failure: it must not skip the reset below, nor leave a
    /// guard's drop before the reservation ends.
    pub(super) fn close_candidate(
        &self,
        factory: &dyn SessionFactory,
        candidate: Opened,
        reason: &str,
        budget: Duration,
    ) -> TransportResult<()> {
        let closed = catch_unwind(AssertUnwindSafe(|| {
            candidate.session.mark_closing(reason);
            factory.close_candidate(Arc::clone(&candidate.session), Some(budget))
        }))
        .unwrap_or_else(|panic| {
            let cause = panic
                .downcast_ref::<&str>()
                .copied()
                .or_else(|| panic.downcast_ref::<String>().map(String::as_str))
                .unwrap_or("unknown cause");
            Err(TransportError::Native(format!(
                "the close of a candidate panicked: {cause}"
            )))
        });
        let mut inner = self.inner.lock_poison();
        inner.candidate_closing = false;
        if closed.is_err() {
            inner.candidate = Some(candidate);
            if inner.state == SessionState::Closed {
                inner.state = SessionState::Closing;
            }
        }
        self.query_changed.notify_all();
        closed
    }
}

impl RebuildGuard {
    /// Reserve the rebuild. The caller holds ``inner`` and has checked that
    /// no other rebuild is reserved and the transport is not closing.
    pub(super) fn begin(shared: &Arc<Shared>, inner: &mut Inner, foreground: bool) -> Self {
        let old_session = inner.retire_session();
        let reservation = Arc::new(Reservation {
            foreground,
            progress: Mutex::new(Progress {
                retiring: old_session.is_some(),
                answer: None,
            }),
            changed: Condvar::new(),
        });
        inner.enter_rebuilding();
        inner.rebuild = Some(Arc::clone(&reservation));
        Self {
            shared: Arc::clone(shared),
            reservation,
            config: inner.config.clone(),
            factory: Arc::clone(&inner.factory),
            old_session,
            failure: None,
            tell_waiters: false,
            installed: false,
        }
    }

    /// The Retiring phase. ``Ok(Some(error))`` is a close the factory reports
    /// as failed while confirming that the session holds no listener any more.
    pub(super) fn retire(
        &mut self,
        reason: &str,
        end: Instant,
    ) -> TransportResult<Option<TransportError>> {
        let Some(old) = self.old_session.take() else {
            return Ok(None);
        };
        old.session.mark_closing(reason);
        let close = |budget, force_native| {
            self.factory
                .close_for_rebuild(Arc::clone(&old.session), Some(budget), force_native)
        };
        let first =
            remaining(end).and_then(|budget| close(budget.min(SESSION_CLOSE_BUDGET), false));
        let closed = match first {
            Err(first @ (TransportError::Timeout | TransportError::CloseQueryDrainTimeout)) => {
                let retry = ensure_not_closing(&self.shared.inner.lock_poison());
                let budget = end.saturating_duration_since(Instant::now());
                match retry.and_then(|()| close(budget.max(LAST_CLOSE_BUDGET), true)) {
                    Err(TransportError::Timeout)
                        if first == TransportError::CloseQueryDrainTimeout =>
                    {
                        Err(first)
                    }
                    result => result,
                }
            }
            result => result,
        };
        let closed = closed.and_then(|close_error| {
            old.emit_closed(&self.shared.diagnostics, reason);
            let handlers_end = end.min(Instant::now() + REBUILD_QUERY_DRAIN_BUDGET);
            old.session.finish_query_handlers(handlers_end)?;
            Ok(close_error)
        });
        if let Err(TransportError::Noted { note, .. }) = &closed {
            self.shared
                .diagnostics
                .unavailable("old_query_handlers_running", note);
        }
        let mut inner = self.shared.inner.lock_poison();
        if closed.is_ok() {
            inner.retiring_session = None;
            inner.forget_finished_queries();
        }
        self.reservation
            .update(|progress| progress.retiring = false);
        closed
    }

    pub(super) fn open(&mut self, config: &TransportConfig) -> TransportResult<()> {
        let leftover = {
            let mut inner = self.shared.inner.lock_poison();
            ensure_not_closing(&inner)?;
            inner.take_candidate()
        };
        if let Some(leftover) = leftover {
            self.shared.close_candidate(
                self.factory.as_ref(),
                leftover,
                "rebuild-abandoned",
                SESSION_CLOSE_BUDGET,
            )?;
        }
        let candidate = Opened::new(self.factory.open(config)?);
        let mut inner = self.shared.inner.lock_poison();
        inner.candidate = Some(candidate);
        admit(&mut inner)
    }

    /// Retire the old session, open its configuration again and install that.
    pub(super) fn reopen(mut self, reason: &str, announce: Announce) -> TransportResult<()> {
        let config = self.config.clone();
        let close_error = match self.retire(reason, rebuild_close_deadline(&self.shared)) {
            Ok(close_error) => close_error,
            Err(error) => {
                let foreground = self.reservation.foreground;
                return self.fail(error, foreground);
            }
        };
        match self.open(&config) {
            Ok(()) => self.install(config, TransportEvent::SessionReopened, announce),
            Err(error) => {
                let error = match close_error {
                    Some(close) => with_close_note(error, close),
                    None => error,
                };
                let foreground = self.reservation.foreground;
                self.fail(error, foreground)
            }
        }
    }

    /// End the rebuild without a session. Waiters get ``error`` itself or the
    /// general ``unavailable``; a closing transport answers ``Closed``.
    pub(super) fn fail(mut self, error: TransportError, tell_waiters: bool) -> TransportResult<()> {
        let shared = Arc::clone(&self.shared);
        self.failure = Some(error.clone());
        self.tell_waiters = tell_waiters;
        drop(self);
        ensure_not_closing(&shared.inner.lock_poison())?;
        Err(error)
    }

    pub(super) fn install(
        mut self,
        config: TransportConfig,
        event: TransportEvent,
        announce: Announce,
    ) -> TransportResult<()> {
        let shared = Arc::clone(&self.shared);
        let (before_hooks, mut after_hooks) = {
            let mut inner = shared.inner.lock_poison();
            admit(&mut inner)?;
            (
                inner.before_install_hooks.clone(),
                inner.after_install_hooks.clone(),
            )
        };
        for hook in before_hooks {
            hook();
        }
        let mut inner = shared.inner.lock_poison();
        admit(&mut inner)?;
        shared
            .lock_wait_seconds
            .store(config.lock_wait_seconds.to_bits(), Ordering::Relaxed);
        after_hooks.retain(|hook| {
            inner
                .after_install_hooks
                .iter()
                .any(|current| Arc::ptr_eq(current, hook))
        });
        inner.replay_completion_hooks = after_hooks;
        inner.config = config;
        let opened = inner.candidate.take().expect("an opened candidate");
        inner.install_open_session(opened, event, announce, &shared.diagnostics);
        self.installed = true;
        let hooks = inner.take_completed_replay_hooks();
        drop(inner);
        shared.recovery.start(&shared);
        for hook in hooks {
            hook();
        }
        Ok(())
    }
}

pub(super) fn with_close_note(
    error: TransportError,
    close_error: TransportError,
) -> TransportError {
    error.with_note(format!(
        "old close also failed: {}: {close_error}",
        error_type(&close_error)
    ))
}

/// The step that rejects a candidate also records why.
fn admit(inner: &mut Inner) -> TransportResult<()> {
    ensure_not_closing(inner).inspect_err(|_| {
        inner.recovery_last_error = Some("recovery-race-close".to_owned());
    })
}

impl Drop for RebuildGuard {
    fn drop(&mut self) {
        if self.installed {
            return;
        }
        let (closing, candidate) = {
            let mut inner = self.shared.inner.lock_poison();
            (ensure_not_closing(&inner).is_err(), inner.take_candidate())
        };
        if let Some(candidate) = candidate {
            let reason = if closing {
                self.reservation.rejected_by_close()
            } else {
                "rebuild-abandoned"
            };
            if let Err(error) = self.shared.close_candidate(
                self.factory.as_ref(),
                candidate,
                reason,
                SESSION_CLOSE_BUDGET,
            ) {
                self.shared
                    .diagnostics
                    .unavailable("candidate_close_failed", &error.to_string());
            }
        }
        {
            let mut inner = self.shared.inner.lock_poison();
            inner.rebuild = None;
            let closing = ensure_not_closing(&inner).is_err();
            let mut answer = TransportError::Closed;
            if !closing {
                let error = self.failure.take().unwrap_or_else(unavailable);
                inner.state = SessionState::Degraded;
                inner.recovery_attempts = if self.reservation.foreground {
                    0
                } else {
                    inner.recovery_attempts.saturating_add(1)
                };
                inner.recovery_last_error = Some(short_error(&error));
                answer = unavailable();
                if self.tell_waiters {
                    inner.reopen_error = Some(error.clone());
                    answer = error;
                }
            }
            self.reservation.finish(Err(answer));
        }
        self.shared.recovery.start(&self.shared);
    }
}
