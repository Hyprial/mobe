// One rebuild is one reservation, whoever runs it: inline reconfigure, the
// reopen worker, background recovery and the public ``recover``. At most one
// exists at a time. ``RebuildGuard`` owns it from reservation to installation;
// dropping the guard on any path, a panic in a user hook included, ends it.
//
// Retiring: the producer closes the old, installed session, which was reported
// ``opened``. ``closed`` is sent only after a native close that worked. After
// a failed one the session stays in the retiring slot, unreported, and belongs
// to close or to the next rebuild. Close waits for this phase only.
//
// Opening: everything from there to installation. The candidate belongs to the
// producer alone and the producer reports nothing for it. Close does not wait;
// the state is checked before every open and, under ``inner``, before and
// after the before hooks, so a cancelled candidate is never installed.
//
// Installation, its events and the end of the reservation are one step under
// ``inner``. Completion hooks run after it, when a panic or a close in a hook
// meets an ordinary installed session. The candidate refuses queries until its
// declarations are replayed; queries.rs says what else may hold them back.
//
// A guard dropped without an installation leaves Degraded and starts recovery,
// unless the transport is closing. Then it closes its candidate outside
// ``inner``. A failure of that close is offered to the hub and is lost after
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
use std::sync::atomic::Ordering;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use super::{
    ensure_not_closing, error_type, lock_poison, short_error, unavailable, Announce, Inner, Opened,
    Shared,
};
use crate::deadline::{lock_before, remaining};
use crate::{
    SessionFactory, SessionState, TransportConfig, TransportError, TransportEvent, TransportResult,
};

const SESSION_CLOSE_BUDGET: Duration = Duration::from_secs(5);
pub(super) const REBUILD_CLOSE_BUDGET: Duration = Duration::from_secs(11);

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
    candidate: Option<Opened>,
    failure: Option<TransportError>,
    tell_waiters: bool,
    installed: bool,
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
            candidate: None,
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
                let retry = ensure_not_closing(&self.shared.inner.lock_poison())
                    .and_then(|()| remaining(end));
                match retry {
                    Ok(budget) => match close(budget, true) {
                        Err(TransportError::Timeout)
                            if first == TransportError::CloseQueryDrainTimeout =>
                        {
                            Err(first)
                        }
                        result => result,
                    },
                    Err(TransportError::Timeout) => Err(first),
                    Err(error) => Err(error),
                }
            }
            result => result,
        };
        if closed.is_ok() {
            old.emit_closed(&self.shared.diagnostics, reason);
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
        ensure_not_closing(&self.shared.inner.lock_poison())?;
        self.candidate = Some(Opened::new(self.factory.open(config)?));
        Ok(())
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
        let opened = self.candidate.take().expect("an opened candidate");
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
        let closing = {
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
            closing
        };
        if let Some(candidate) = self.candidate.take() {
            candidate
                .session
                .mark_closing(match (closing, self.reservation.foreground) {
                    (true, true) => "transport-close-during-reconfigure",
                    (true, false) => "recovery-race-close",
                    (false, _) => "rebuild-abandoned",
                });
            if let Err(error) = self
                .factory
                .close_candidate(candidate.session, Some(SESSION_CLOSE_BUDGET))
            {
                self.shared
                    .diagnostics
                    .unavailable("candidate_close_failed", &error.to_string());
            }
        }
        self.shared.recovery.start(&self.shared);
    }
}
