use std::collections::HashMap;
use std::mem::{discriminant, Discriminant};
use std::sync::{Arc, Mutex};

use crate::{EventSink, TransportEvent};

#[derive(Clone, Default)]
pub(crate) struct EventRecorder {
    events: Arc<Mutex<Vec<TransportEvent>>>,
    overflow_counts: Arc<Mutex<HashMap<(Discriminant<TransportEvent>, String), u64>>>,
    sink: Arc<Mutex<Option<EventSink>>>,
}

impl EventRecorder {
    pub(crate) fn record(&self, event: TransportEvent) {
        if let Some(sink) = self.store(&event) {
            sink(event);
        }
    }

    fn store(&self, event: &TransportEvent) -> Option<EventSink> {
        if let Ok(mut events) = self.events.lock() {
            events.push(event.clone());
        }
        self.sink.lock().ok().and_then(|sink| sink.clone())
    }

    pub(crate) fn set_sink(&self, sink: EventSink) {
        if let Ok(mut current) = self.sink.lock() {
            *current = Some(sink);
        }
    }

    pub(crate) fn record_overflow(&self, event: TransportEvent, key_expr: &str) {
        if self.sample_overflow(&event, key_expr) {
            self.record(event);
        }
    }

    pub(crate) fn record_query_overflow(&self, key_expr: &str) {
        let event = TransportEvent::QueryableOverflow;
        if !self.sample_overflow(&event, key_expr) {
            return;
        }
        if let Some(sink) = self.store(&event) {
            zenoh_runtime::ZRuntime::Application.spawn_blocking(move || sink(event));
        }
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
        self.events
            .lock()
            .map(|events| events.iter().filter(|current| **current == event).count())
            .unwrap_or(0)
    }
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
