use std::collections::HashMap;
use std::mem::{discriminant, Discriminant};
use std::sync::{Arc, Mutex};

use crate::TransportEvent;

/// Counts events and hands every one of them to the transport's hub.
///
/// The exact counts never depend on the queue: frequent variants (overflow
/// and callback failures) are kept as counts, not one entry each, so a full
/// diagnostic queue cannot grow this record without bound. Rare session
/// variants keep their entries for ``event_count``.
#[derive(Clone, Default)]
pub(crate) struct EventRecorder {
    events: Arc<Mutex<Vec<TransportEvent>>>,
    frequent: Arc<Mutex<HashMap<Discriminant<TransportEvent>, u64>>>,
    overflow_counts: Arc<Mutex<HashMap<(Discriminant<TransportEvent>, String), u64>>>,
    hub: Option<Arc<crate::diagnostics::DiagnosticHub>>,
}

impl EventRecorder {
    pub(crate) fn with_hub(hub: Arc<crate::diagnostics::DiagnosticHub>) -> Self {
        Self {
            hub: Some(hub),
            ..Self::default()
        }
    }

    pub(crate) fn record(&self, event: TransportEvent) {
        self.store(&event);
        if let Some(hub) = self.hub.as_ref() {
            hub.offer(event.clone(), bounded(&event));
        }
    }

    fn store(&self, event: &TransportEvent) {
        if frequent(event) {
            if let Ok(mut counts) = self.frequent.lock() {
                *counts.entry(discriminant(event)).or_insert(0) += 1;
            }
            return;
        }
        if let Ok(mut events) = self.events.lock() {
            events.push(event.clone());
        }
    }

    pub(crate) fn record_overflow(&self, event: TransportEvent, key_expr: &str) {
        if self.sample_overflow(&event, key_expr) {
            self.record(event);
        }
    }

    pub(crate) fn record_query_overflow(&self, key_expr: &str) {
        self.record_overflow(TransportEvent::QueryableOverflow, key_expr);
    }

    fn sample_overflow(&self, event: &TransportEvent, key_expr: &str) -> bool {
        self.overflow_counts
            .lock()
            .map(|mut counts| {
                let count = counts
                    .entry((discriminant(event), key_expr.to_owned()))
                    .or_insert(0);
                *count += 1;
                *count == 1 || *count % 100 == 0
            })
            .unwrap_or(false)
    }

    pub(crate) fn count(&self, event: TransportEvent) -> usize {
        if frequent(&event) {
            return self
                .frequent
                .lock()
                .map(|counts| counts.get(&discriminant(&event)).copied().unwrap_or(0) as usize)
                .unwrap_or(0);
        }
        self.events
            .lock()
            .map(|events| events.iter().filter(|current| **current == event).count())
            .unwrap_or(0)
    }
}

fn frequent(event: &TransportEvent) -> bool {
    matches!(
        event,
        TransportEvent::SubscriberOverflow
            | TransportEvent::SubscriberCallbackFailed
            | TransportEvent::QueryableOverflow
            | TransportEvent::QueryableCallbackFailed
            | TransportEvent::QueryableDropFailed
            | TransportEvent::QueryableRetireFailed
    )
}

fn bounded(event: &TransportEvent) -> bool {
    frequent(event)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overflow_events_are_key_scoped_and_sampled() {
        let recorder = EventRecorder::default();
        for _ in 0..199 {
            recorder.record_overflow(TransportEvent::SubscriberOverflow, "mobe/v1/inbox/*/**");
        }
        assert_eq!(recorder.count(TransportEvent::SubscriberOverflow), 2);

        recorder.record_overflow(TransportEvent::SubscriberOverflow, "mobe/v1/inbox/*/**");
        assert_eq!(recorder.count(TransportEvent::SubscriberOverflow), 3);

        recorder.record_overflow(TransportEvent::SubscriberOverflow, "mobe/v1/user/*/**");
        assert_eq!(recorder.count(TransportEvent::SubscriberOverflow), 4);
    }
}
