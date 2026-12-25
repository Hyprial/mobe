// Bounded waits for the transport's locks, and the record of who holds the
// owner lock.
//
// std has no timed lock, so a bounded acquire is a loop of ``try_lock`` with
// short sleeps. The record of the holder is kept apart from the lock it
// describes, so a reader can answer "who holds the lock" while it is held.
//
// The record is written only by a thread that holds the lock: on acquire, and
// again after a condition variable wait has returned the lock to it. A thread
// waiting on a condition variable has released the lock, so the record is
// cleared before the wait and set again after it. Dropping a guard clears the
// record before it releases the lock, which keeps an earlier holder from
// forgetting a later one; an unwinding holder drops its guard like any other.
//
// Nothing is allocated on acquire. The holder is identified by its thread
// handle, cloned by reference count, and by the label a thread got when it
// first entered through the Python binding: a Python thread has no Rust name,
// and its Python name and identifier are what a reader can use. The location
// of an acquire is a static value the compiler keeps per call site.
use std::cell::RefCell;
use std::fmt;
use std::ops::{Deref, DerefMut};
use std::panic::Location;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, TryLockError, WaitTimeoutResult};
use std::thread::{self, Thread};
use std::time::{Duration, Instant};

use crate::{LockHolder, LockRole, TransportError, TransportResult};

pub(crate) fn remaining(end: Instant) -> TransportResult<Duration> {
    end.checked_duration_since(Instant::now())
        .filter(|duration| !duration.is_zero())
        .ok_or(TransportError::Timeout)
}

pub(crate) fn lock_before<T>(mutex: &Mutex<T>, end: Instant) -> TransportResult<MutexGuard<'_, T>> {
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

/// A mutex that records who holds it, for the owner lock.
pub(crate) struct TrackedMutex<T> {
    inner: Mutex<T>,
    holder: Mutex<Option<Holder>>,
    #[cfg(test)]
    waits: std::sync::atomic::AtomicUsize,
}

struct Holder {
    thread: Thread,
    label: Option<Label>,
    since: Instant,
    site: &'static Location<'static>,
}

#[derive(Clone)]
struct Label {
    name: Arc<str>,
    python_ident: u64,
}

thread_local! {
    static THREAD_LABEL: RefCell<Option<Label>> = const { RefCell::new(None) };
}

/// Name the calling thread for lock-holder reports.
///
/// The binding calls this once for each Python thread that enters it: Python
/// threads have no Rust name, and the Python name and thread identifier are
/// what a reader of ``lock_holder`` can use. The label dies with the thread;
/// a holder only borrows it while it holds a lock.
pub fn name_current_thread(name: &str, python_ident: u64) {
    THREAD_LABEL.with(|slot| {
        *slot.borrow_mut() = Some(Label {
            name: Arc::from(name),
            python_ident,
        });
    });
}

fn current_label() -> Option<Label> {
    THREAD_LABEL.with(|slot| slot.borrow().clone())
}

impl<T> TrackedMutex<T> {
    pub(crate) fn new(value: T) -> Self {
        Self {
            inner: Mutex::new(value),
            holder: Mutex::new(None),
            #[cfg(test)]
            waits: std::sync::atomic::AtomicUsize::new(0),
        }
    }

    #[cfg(test)]
    pub(crate) fn wait_count(&self) -> usize {
        self.waits.load(std::sync::atomic::Ordering::SeqCst)
    }

    /// Test-only lock check that does not read, write or clear the holder
    /// record, so observing a release cannot itself clear it.
    #[cfg(test)]
    pub(crate) fn try_lock_untracked(&self) -> bool {
        self.inner.try_lock().is_ok()
    }

    /// Acquire with std's behaviour on a poisoned lock: the caller decides.
    #[track_caller]
    pub(crate) fn lock(&self) -> Result<TrackedGuard<'_, T>, PoisonError<TrackedGuard<'_, T>>> {
        self.lock_inner().map_err(PoisonError::new)
    }

    /// Acquire without waiting for a free lock: the caller decides.
    #[cfg(test)]
    #[track_caller]
    #[allow(clippy::result_large_err)]
    pub(crate) fn try_lock(
        &self,
    ) -> Result<TrackedGuard<'_, T>, TryLockError<TrackedGuard<'_, T>>> {
        match self.inner.try_lock() {
            Ok(guard) => Ok(self.track(guard)),
            Err(TryLockError::Poisoned(error)) => Err(TryLockError::Poisoned(PoisonError::new(
                self.track(error.into_inner()),
            ))),
            Err(TryLockError::WouldBlock) => Err(TryLockError::WouldBlock),
        }
    }

    /// Acquire without a deadline, using a poisoned lock as it is.
    #[track_caller]
    pub(crate) fn lock_poison(&self) -> TrackedGuard<'_, T> {
        self.lock_inner()
            .unwrap_or_else(|guard| PoisonError::new(guard).into_inner())
    }

    /// Acquire before ``end`` or fail with ``Timeout``, using a poisoned lock.
    #[track_caller]
    pub(crate) fn lock_before(&self, end: Instant) -> TransportResult<TrackedGuard<'_, T>> {
        loop {
            match self.inner.try_lock() {
                Ok(guard) => return Ok(self.track(guard)),
                Err(TryLockError::Poisoned(error)) => {
                    return Ok(self.track(error.into_inner()))
                }
                Err(TryLockError::WouldBlock) => {
                    thread::sleep(remaining(end)?.min(Duration::from_millis(1)));
                }
            }
        }
    }

    /// Who holds the lock, without waiting for it. The record has a lock of
    /// its own, held for a store only; the reader tries it and answers with a
    /// marked record if a writer is descheduled inside that store.
    pub(crate) fn holder(&self) -> Option<LockHolder> {
        for _ in 0..100 {
            match self.holder.try_lock() {
                Ok(holder) => return holder.as_ref().map(read),
                Err(TryLockError::Poisoned(error)) => {
                    return error.into_inner().as_ref().map(read)
                }
                Err(TryLockError::WouldBlock) => thread::yield_now(),
            }
        }
        Some(LockHolder {
            thread: "<holder record busy>".to_owned(),
            role: LockRole::Lock,
            since: Instant::now(),
            acquired_at: None,
            python_thread: None,
        })
    }

    #[track_caller]
    fn lock_inner(&self) -> Result<TrackedGuard<'_, T>, TrackedGuard<'_, T>> {
        match self.inner.lock() {
            Ok(guard) => Ok(self.track(guard)),
            Err(error) => Err(self.track(error.into_inner())),
        }
    }

    #[track_caller]
    fn track<'a>(&'a self, guard: MutexGuard<'a, T>) -> TrackedGuard<'a, T> {
        self.set(Some(Holder {
            thread: thread::current(),
            label: current_label(),
            since: Instant::now(),
            site: Location::caller(),
        }));
        TrackedGuard {
            inner: Some(guard),
            record: self,
        }
    }

    fn set(&self, holder: Option<Holder>) {
        *self
            .holder
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = holder;
    }

    fn clear(&self) {
        self.set(None);
    }
}

fn read(holder: &Holder) -> LockHolder {
    LockHolder {
        thread: holder_name(holder.thread.name(), holder.thread.id(), holder.label.as_ref()),
        role: LockRole::Lock,
        since: holder.since,
        acquired_at: Some(holder.site),
        python_thread: holder.label.as_ref().map(|label| label.python_ident),
    }
}

fn holder_name(name: Option<&str>, id: thread::ThreadId, label: Option<&Label>) -> String {
    label
        .map(|label| label.name.to_string())
        .or_else(|| name.map(str::to_owned))
        .unwrap_or_else(|| format!("<unnamed thread: {id:?}>"))
}

/// The calling thread as the holder of a rebuild, which runs without the lock.
pub(crate) fn current_rebuild_holder() -> LockHolder {
    let thread = thread::current();
    let label = current_label();
    LockHolder {
        thread: holder_name(thread.name(), thread.id(), label.as_ref()),
        role: LockRole::Rebuild,
        since: Instant::now(),
        acquired_at: None,
        python_thread: label.map(|label| label.python_ident),
    }
}

/// The guard of a ``TrackedMutex``. It derefs to the protected value like
/// ``MutexGuard`` and clears the record when it is dropped.
pub(crate) struct TrackedGuard<'a, T> {
    inner: Option<MutexGuard<'a, T>>,
    record: &'a TrackedMutex<T>,
}

impl<'a, T> TrackedGuard<'a, T> {
    /// Wait on ``condition`` for up to ``duration``. The lock is released for
    /// the wait and held again on return.
    #[track_caller]
    pub(crate) fn wait_timeout(
        mut self,
        condition: &Condvar,
        duration: Duration,
    ) -> (Self, WaitTimeoutResult) {
        #[cfg(test)]
        self.record
            .waits
            .fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        self.record.clear();
        let guard = self.inner.take().expect("a waiting guard owns its lock");
        let (guard, result) = condition
            .wait_timeout(guard, duration)
            .unwrap_or_else(PoisonError::into_inner);
        (self.record.track(guard), result)
    }

    /// Wait on ``condition`` while ``predicate`` holds, for up to ``duration``.
    #[track_caller]
    pub(crate) fn wait_timeout_while(
        mut self,
        condition: &Condvar,
        duration: Duration,
        predicate: impl FnMut(&mut T) -> bool,
    ) -> (Self, WaitTimeoutResult) {
        #[cfg(test)]
        self.record
            .waits
            .fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        self.record.clear();
        let guard = self.inner.take().expect("a waiting guard owns its lock");
        let (guard, result) = condition
            .wait_timeout_while(guard, duration, predicate)
            .unwrap_or_else(PoisonError::into_inner);
        (self.record.track(guard), result)
    }
}

impl<T> Deref for TrackedGuard<'_, T> {
    type Target = T;

    fn deref(&self) -> &T {
        self.inner.as_deref().expect("a waiting guard owns its lock")
    }
}

impl<T> DerefMut for TrackedGuard<'_, T> {
    fn deref_mut(&mut self) -> &mut T {
        self.inner
            .as_deref_mut()
            .expect("a waiting guard owns its lock")
    }
}

impl<T> Drop for TrackedGuard<'_, T> {
    fn drop(&mut self) {
        if let Some(guard) = self.inner.take() {
            self.record.clear();
            drop(guard);
        }
    }
}

impl<T> fmt::Debug for TrackedGuard<'_, T> {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("TrackedGuard")
    }
}

/// The rebuild record, written by the thread that actually rebuilds.
///
/// A reopen runs on its own worker, so the waiting caller is not the
/// rebuilder. Each attempt writes its own record and clears only that record,
/// on unwinding too: a late attempt can never clear a newer one.
pub(crate) struct RebuildRecord {
    slot: Mutex<Option<(u64, LockHolder)>>,
    next: AtomicU64,
}

pub(crate) struct RebuildAttempt {
    record: Arc<RebuildRecord>,
    attempt: u64,
}

impl RebuildRecord {
    pub(crate) fn new() -> Arc<Self> {
        Arc::new(Self {
            slot: Mutex::new(None),
            next: AtomicU64::new(0),
        })
    }

    #[track_caller]
    pub(crate) fn begin(self: &Arc<Self>) -> RebuildAttempt {
        let attempt = self.next.fetch_add(1, Ordering::Relaxed) + 1;
        let holder = LockHolder {
            acquired_at: Some(std::panic::Location::caller()),
            ..current_rebuild_holder()
        };
        *self.slot.lock().unwrap_or_else(PoisonError::into_inner) = Some((attempt, holder));
        RebuildAttempt {
            record: Arc::clone(self),
            attempt,
        }
    }

    pub(crate) fn snapshot(&self) -> Option<LockHolder> {
        for _ in 0..100 {
            match self.slot.try_lock() {
                Ok(record) => return record.as_ref().map(|(_, holder)| holder.clone()),
                Err(TryLockError::Poisoned(error)) => {
                    return error.into_inner().as_ref().map(|(_, holder)| holder.clone());
                }
                Err(TryLockError::WouldBlock) => thread::yield_now(),
            }
        }
        None
    }
}

impl Drop for RebuildAttempt {
    fn drop(&mut self) {
        let mut slot = self
            .record
            .slot
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if slot
            .as_ref()
            .is_some_and(|(attempt, _)| *attempt == self.attempt)
        {
            *slot = None;
        }
    }
}
