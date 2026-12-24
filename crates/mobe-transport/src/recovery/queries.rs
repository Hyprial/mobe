// Query control for the owner of the transport (#2144). The pause set by
// drain_queries belongs to the transport: it is kept beside the session and is
// put on every newly installed session before its declarations are replayed, so
// neither a reconfigure nor a reopen nor a recovery lifts it.
// A rebuild has a pause of its own, independent of that one: resume_queries never
// lifts it, and its end never lifts the pause of drain_queries. The session a
// rebuild takes out is paused and stays so; the new one accepts queries when its
// declarations are replayed, unless drain_queries still holds them.
// A session that was replaced while a handler was still running stays listed
// until that handler ends, because a drain promises that every accepted query is
// finished, also one of an earlier session. A native reconfigure pauses the
// current session for itself; a resume in that window takes effect when the
// reconfigure ends. Waiting happens without the owner lock. Close stops the
// admission of every listed session, which ends the wait at once; the caller of
// drain_queries then gets the timeout error the Python transport raises.
use std::mem;
use std::sync::Arc;
use std::time::Instant;

use super::close::REBUILD_QUERY_DRAIN_BUDGET;
use super::{lock_poison, Inner, SessionOwner};
use crate::{Session, SessionState, TransportError, TransportResult};

impl Inner {
    pub(super) fn retire_session(&mut self) -> Option<Arc<dyn Session>> {
        let session = self.session.take()?;
        session.pause_query_admission();
        self.unfinished_sessions.push(Arc::clone(&session));
        Some(session)
    }

    pub(super) fn stop_query_admission(&self) {
        for session in self.sessions_with_queries() {
            session.stop_query_admission();
        }
    }

    pub(super) fn resume_query_admission(&self) {
        if self.queries_held || self.draining_for_reconfigure {
            return;
        }
        if let Some(session) = &self.session {
            session.resume_query_admission();
        }
    }

    fn sessions_with_queries(&self) -> impl Iterator<Item = &Arc<dyn Session>> {
        self.session.iter().chain(&self.unfinished_sessions)
    }
}

impl SessionOwner {
    pub fn drain_queries(&self) -> TransportResult<()> {
        let end = Instant::now() + REBUILD_QUERY_DRAIN_BUDGET;
        let sessions: Vec<_> = {
            let mut inner = lock_poison(&self.shared.inner);
            if matches!(inner.state, SessionState::Closing | SessionState::Closed) {
                return Err(TransportError::RebuildQueryDrainTimeout);
            }
            inner.queries_held = true;
            let sessions: Vec<_> = inner.sessions_with_queries().cloned().collect();
            for session in &sessions {
                session.pause_query_admission();
            }
            sessions
        };
        for session in &sessions {
            session
                .wait_for_rebuild_queries(end)
                .map_err(|_| TransportError::RebuildQueryDrainTimeout)?;
        }
        Ok(())
    }

    pub fn resume_queries(&self) {
        let mut inner = lock_poison(&self.shared.inner);
        inner.queries_held = false;
        inner.resume_query_admission();
    }

    pub(super) fn forget_finished_sessions(&self) {
        let _finished: Vec<_> = {
            let mut inner = lock_poison(&self.shared.inner);
            let (finished, unfinished) = mem::take(&mut inner.unfinished_sessions)
                .into_iter()
                .partition(|session| session.wait_for_rebuild_queries(Instant::now()).is_ok());
            inner.unfinished_sessions = unfinished;
            finished
        };
    }
}
