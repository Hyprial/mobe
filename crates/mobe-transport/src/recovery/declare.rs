use std::sync::atomic::AtomicUsize;
use std::sync::Arc;

use super::{ReplayDeclaration, SessionOwner, Subscription};
use crate::{Sink, TransportResult};

impl SessionOwner {
    pub fn declare(&self, key: &str, generation: u64) -> TransportResult<()> {
        let key = key.to_owned();
        let replay_key = key.clone();
        self.register_declaration(Arc::new(move |session| {
            session
                .declare(&replay_key, generation)
                .map(|_| crate::Registration::with_close_action(|| {}))
        }))
        .map(|_| ())
    }

    fn declare_with_replay(
        &self,
        replay: ReplayDeclaration,
    ) -> TransportResult<crate::Registration> {
        let id = self.register_declaration(replay)?;
        let owner = self.clone();
        Ok(crate::Registration::with_close_action(move || {
            owner.retire_declaration(id);
        }))
    }

    pub fn subscribe(
        &self,
        key: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<Subscription> {
        self.declare(key, generation)?;
        Ok(Subscription {
            key: key.to_owned(),
            generation,
            sink,
        })
    }

    pub fn subscribe_native(
        &self,
        key: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_sink = Arc::clone(&sink);
        self.declare_with_replay(Arc::new(move |session| {
            session.subscribe(&key, Arc::clone(&replay_sink), generation)
        }))
    }

    pub fn observe_liveliness_native(
        &self,
        key: &str,
        sink: Arc<dyn Sink>,
        history: bool,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_sink = Arc::clone(&sink);
        self.declare_with_replay(Arc::new(move |session| {
            session.observe_liveliness(&key, Arc::clone(&replay_sink), history, generation)
        }))
    }

    pub fn declare_queryable_native(
        &self,
        key: &str,
        handler: crate::QueryableHandler,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let handler: Arc<dyn Fn(&str) -> TransportResult<Option<Vec<u8>>> + Send + Sync> =
            handler.into();
        let replay_handler = Arc::clone(&handler);
        let outstanding = Arc::new(AtomicUsize::new(0));
        self.declare_with_replay(Arc::new(move |session| {
            let handler = Arc::clone(&replay_handler);
            session.declare_queryable_with_state(
                &key,
                Box::new(move |selector| handler(selector)),
                generation,
                Arc::clone(&outstanding),
            )
        }))
    }

    pub fn declare_query_handler_native(
        &self,
        key: &str,
        handler: crate::QueryHandler,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let handler: Arc<
            dyn Fn(&str, Option<&[u8]>) -> TransportResult<Vec<(String, Vec<u8>)>> + Send + Sync,
        > = handler.into();
        let replay_handler = Arc::clone(&handler);
        self.declare_with_replay(Arc::new(move |session| {
            let handler = Arc::clone(&replay_handler);
            session.declare_query_handler(
                &key,
                Box::new(move |selector, payload| handler(selector, payload)),
                generation,
            )
        }))
    }

    pub fn declare_streaming_query_handler(
        &self,
        key: &str,
        handler: Box<crate::StreamingQueryHandler>,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let handler: Arc<crate::StreamingQueryHandler> = handler.into();
        let outstanding = Arc::new(AtomicUsize::new(0));
        self.declare_with_replay(Arc::new(move |session| {
            let handler = Arc::clone(&handler);
            session.declare_streaming_query_handler_with_state(
                &key,
                Box::new(move |selector, payload, reply| handler(selector, payload, reply)),
                generation,
                Arc::clone(&outstanding),
            )
        }))
    }

    pub fn declare_liveliness_native(
        &self,
        key: &str,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        self.declare_with_replay(Arc::new(move |session| {
            session.declare_liveliness(&key, generation)
        }))
    }

    fn retire_declaration(&self, id: u64) {
        let registration = {
            let mut inner = self.shared.inner.lock_poison();
            let Some(position) = inner
                .declarations
                .iter()
                .position(|declaration| declaration.id == id)
            else {
                return;
            };
            inner.declarations.remove(position).registration
        };
        if let Some(mut registration) = registration {
            registration.close();
        }
    }
}
