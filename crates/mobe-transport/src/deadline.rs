use std::sync::{Mutex, MutexGuard, TryLockError};
use std::thread;
use std::time::{Duration, Instant};

use crate::{TransportError, TransportResult};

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
