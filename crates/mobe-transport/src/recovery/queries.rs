// Query control for the owner of the transport (#2144). The pause set by
// drain_queries belongs to the transport: it is kept beside the session and is
// put on every newly installed session before its declarations are replayed, so
// neither a reconfigure nor a reopen nor a recovery lifts it.
// A rebuild has a pause of its own, independent of that one: resume_queries never
// lifts it, and its end never lifts the pause of drain_queries. The session a
// rebuild takes out is paused and stays so; the new one accepts queries when its
// declarations are replayed, unless drain_queries still holds them.
// The query admission of a replaced session stays listed until its last handler
// ends, because a drain promises that every accepted query is
// finished, also one of an earlier session. The retired session itself is kept only
// until its listeners are gone; closing it for a rebuild leaves its admission
// paused, not stopped, so such a drain keeps waiting. A native reconfigure pauses the
// current session for itself; a resume in that window takes effect when the
// reconfigure ends. Waiting happens without the owner lock. Close stops the
// admission of every session, which ends the wait at once; the caller of
// drain_queries then gets the timeout error the Python transport raises.
// An outside drain (at most 5 s) and a reconfigure have separate limits.
use std::sync::Arc;
use std::time::Instant;

use super::close::REBUILD_QUERY_DRAIN_BUDGET;
use super::{Inner, Opened, SessionOwner};
use crate::query::{Admission, QueryAdmission};
use crate::{SessionState, TransportError, TransportResult};

impl Inner {
    pub(super) fn retire_session(&mut self) -> Option<Opened> {
        if let Some(opened) = self.session.take() {
            opened.session.pause_query_admission();
            self.replaced_queries
                .extend(opened.session.query_admission());
            self.retiring_session = Some(opened);
        }
        self.retiring_session.clone()
    }

    pub(super) fn forget_finished_queries(&mut self) {
        self.replaced_queries
            .retain(|queries| queries.drain(Instant::now(), true).is_err());
    }

    pub(super) fn stop_query_admission(&self) {
        for opened in self.session.iter().chain(&self.retiring_session) {
            opened.session.stop_query_admission();
        }
        for queries in &self.replaced_queries {
            queries.set_mode(Admission::Closed);
        }
    }

    pub(super) fn resume_query_admission(&self) {
        if self.queries_held || self.draining_for_reconfigure {
            return;
        }
        if let Some(opened) = &self.session {
            opened.session.resume_query_admission();
        }
    }

    fn hold_queries(&mut self) -> Vec<Arc<QueryAdmission>> {
        self.queries_held = true;
        let mut accepted = self.replaced_queries.clone();
        if let Some(opened) = &self.session {
            opened.session.pause_query_admission();
            accepted.extend(opened.session.query_admission());
        }
        accepted
    }
}

impl SessionOwner {
    pub fn drain_queries(&self) -> TransportResult<()> {
        let end = Instant::now() + REBUILD_QUERY_DRAIN_BUDGET;
        let accepted = {
            let mut inner = self.shared.inner.lock_poison();
            if matches!(inner.state, SessionState::Closing | SessionState::Closed) {
                return Err(TransportError::RebuildQueryDrainTimeout);
            }
            inner.hold_queries()
        };
        for queries in &accepted {
            queries
                .drain(end, true)
                .map_err(|_| TransportError::RebuildQueryDrainTimeout)?;
        }
        Ok(())
    }

    pub fn resume_queries(&self) {
        let mut inner = self.shared.inner.lock_poison();
        inner.queries_held = false;
        inner.resume_query_admission();
    }
}
