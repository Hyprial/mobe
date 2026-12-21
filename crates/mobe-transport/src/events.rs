use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use crate::TransportEvent;

#[derive(Clone, Default)]
pub(crate) struct EventRecorder {
    events: Arc<Mutex<Vec<TransportEvent>>>,
    overflow_counts: Arc<Mutex<HashMap<(TransportEvent, String), u64>>>,
    sink: Arc<Mutex<Option<Arc<dyn Fn(TransportEvent) + Send + Sync>>>>,
}

impl EventRecorder {
    pub(crate) fn record(&self, event: TransportEvent) {
        if let Ok(mut events) = self.events.lock() {
            events.push(event.clone());
        }
        let sink = self.sink.lock().ok().and_then(|sink| sink.clone());
        if let Some(sink) = sink {
            sink(event);
        }
    }

    pub(crate) fn set_sink(&self, sink: Arc<dyn Fn(TransportEvent) + Send + Sync>) {
        if let Ok(mut current) = self.sink.lock() {
            *current = Some(sink);
        }
    }

    pub(crate) fn record_overflow(&self, event: TransportEvent, key_expr: &str) {
        let should_record = self
            .overflow_counts
            .lock()
            .map(|mut counts| {
                let count = counts
                    .entry((event.clone(), key_expr.to_owned()))
                    .or_insert(0);
                *count += 1;
                *count == 1 || *count % 100 == 0
            })
            .unwrap_or(false);
        if should_record {
            self.record(event);
        }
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
