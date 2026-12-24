use std::collections::{HashMap, VecDeque};
use std::time::Instant;

mod hub;
pub(crate) mod zenoh;

pub use hub::DiagnosticHub;

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct LinkIdentity {
    pub zid: String,
    pub src: String,
    pub dst: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LinkKind {
    Put,
    Delete,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LinkEvent {
    pub kind: LinkKind,
    pub zid: String,
    pub src: String,
    pub dst: String,
    pub reason: Option<String>,
    pub age_ms: Option<u64>,
    pub peer_node: Option<String>,
    pub local_ephemeral_port: Option<u16>,
    pub peer_map_port: Option<u16>,
    pub zenoh_link_delete_count: u64,
    pub map_peer_remap_count: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum DiagnosticEvent {
    Link(LinkEvent),
    MapPeerRemap {
        peer_node: String,
        previous_endpoint: String,
        current_endpoint: String,
        count: u64,
    },
    Unavailable {
        reason: String,
    },
    Dropped {
        count: u64,
    },
}

struct OpenedLink {
    opened_at: Instant,
    peer_node: Option<String>,
    local_ephemeral_port: Option<u16>,
    peer_map_port: Option<u16>,
}

pub struct LinkDiagnostics {
    endpoint_peers: HashMap<String, String>,
    peer_endpoint_history: HashMap<String, String>,
    opened_links: HashMap<LinkIdentity, OpenedLink>,
    map_peer_remap_count: u64,
    zenoh_link_delete_count: u64,
    queue: VecDeque<DiagnosticEvent>,
    capacity: usize,
    dropped_count: u64,
    listener_failure_emitted: bool,
}

impl LinkDiagnostics {
    pub fn new(capacity: usize) -> Self {
        Self {
            endpoint_peers: HashMap::new(),
            peer_endpoint_history: HashMap::new(),
            opened_links: HashMap::new(),
            map_peer_remap_count: 0,
            zenoh_link_delete_count: 0,
            queue: VecDeque::new(),
            capacity,
            dropped_count: 0,
            listener_failure_emitted: false,
        }
    }

    pub fn set_endpoint_peers<I>(&mut self, peers: I)
    where
        I: IntoIterator<Item = (String, String)>,
    {
        let current = peers
            .into_iter()
            .map(|(peer_node, endpoint)| (endpoint, peer_node))
            .collect::<HashMap<_, _>>();
        for (endpoint, peer_node) in &current {
            let previous = self
                .peer_endpoint_history
                .insert(peer_node.clone(), endpoint.clone());
            if let Some(previous_endpoint) = previous {
                if previous_endpoint != *endpoint {
                    self.map_peer_remap_count += 1;
                    self.offer(DiagnosticEvent::MapPeerRemap {
                        peer_node: peer_node.clone(),
                        previous_endpoint,
                        current_endpoint: endpoint.clone(),
                        count: self.map_peer_remap_count,
                    });
                }
            }
        }
        self.endpoint_peers = current;
    }

    pub fn record_put(&mut self, identity: LinkIdentity, opened_at: Instant) {
        let (peer_node, local_ephemeral_port, peer_map_port) = self.attribution(&identity);
        self.opened_links.insert(
            identity.clone(),
            OpenedLink {
                opened_at,
                peer_node: peer_node.clone(),
                local_ephemeral_port,
                peer_map_port,
            },
        );
        self.offer(DiagnosticEvent::Link(LinkEvent {
            kind: LinkKind::Put,
            zid: identity.zid,
            src: identity.src,
            dst: identity.dst,
            reason: None,
            age_ms: None,
            peer_node,
            local_ephemeral_port,
            peer_map_port,
            zenoh_link_delete_count: self.zenoh_link_delete_count,
            map_peer_remap_count: self.map_peer_remap_count,
        }));
    }

    pub fn record_delete(
        &mut self,
        identity: LinkIdentity,
        observed_at: Instant,
        native_reason: Option<&str>,
        session_close_reason: Option<&str>,
    ) -> DiagnosticEvent {
        let opened = self.opened_links.remove(&identity);
        let (peer_node, local_ephemeral_port, peer_map_port, age_ms) = match opened {
            Some(opened) => (
                opened.peer_node,
                opened.local_ephemeral_port,
                opened.peer_map_port,
                Some(
                    observed_at
                        .saturating_duration_since(opened.opened_at)
                        .as_millis() as u64,
                ),
            ),
            None => {
                let attribution = self.attribution(&identity);
                (attribution.0, attribution.1, attribution.2, None)
            }
        };
        self.zenoh_link_delete_count += 1;
        let reason = native_reason
            .filter(|reason| !reason.is_empty())
            .map(str::to_owned)
            .or_else(|| session_close_reason.map(|reason| format!("session_close:{reason}")))
            .unwrap_or_else(|| "native-cause-unavailable".to_owned());
        let event = DiagnosticEvent::Link(LinkEvent {
            kind: LinkKind::Delete,
            zid: identity.zid,
            src: identity.src,
            dst: identity.dst,
            reason: Some(reason),
            age_ms,
            peer_node,
            local_ephemeral_port,
            peer_map_port,
            zenoh_link_delete_count: self.zenoh_link_delete_count,
            map_peer_remap_count: self.map_peer_remap_count,
        });
        self.offer(event.clone());
        event
    }

    pub fn listener_failed(&mut self, reason: &str) {
        if !self.listener_failure_emitted {
            self.listener_failure_emitted = true;
            self.offer(DiagnosticEvent::Unavailable {
                reason: reason.to_owned(),
            });
        }
    }

    pub fn map_peer_remap_count(&self) -> u64 {
        self.map_peer_remap_count
    }

    pub fn zenoh_link_delete_count(&self) -> u64 {
        self.zenoh_link_delete_count
    }

    pub fn dropped_count(&self) -> u64 {
        self.dropped_count
    }

    pub fn drain(&mut self) -> Vec<DiagnosticEvent> {
        self.queue.drain(..).collect()
    }

    fn attribution(&self, identity: &LinkIdentity) -> (Option<String>, Option<u16>, Option<u16>) {
        let endpoint = if self.endpoint_peers.contains_key(&identity.src) {
            &identity.src
        } else {
            &identity.dst
        };
        let peer_node = self.endpoint_peers.get(endpoint).cloned();
        let peer_map_port = peer_node.as_ref().and_then(|_| locator_port(endpoint));
        let other = if endpoint == &identity.src {
            &identity.dst
        } else {
            &identity.src
        };
        let local_ephemeral_port = peer_node.as_ref().and_then(|_| locator_port(other));
        (peer_node, local_ephemeral_port, peer_map_port)
    }

    fn offer(&mut self, event: DiagnosticEvent) {
        if self.queue.len() >= self.capacity {
            self.dropped_count += 1;
            return;
        }
        self.queue.push_back(event);
    }
}

fn locator_port(locator: &str) -> Option<u16> {
    let address = locator
        .split_once('/')
        .map(|(_, rest)| rest)
        .unwrap_or_default()
        .split('?')
        .next()
        .unwrap_or_default();
    let (host, port) = address.rsplit_once(':')?;
    if host.is_empty() || port.is_empty() || !port.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    port.parse().ok()
}

#[cfg(test)]
mod port_tests {
    use super::locator_port;

    #[test]
    fn the_locator_grammar_matches_the_python_transport() {
        assert_eq!(locator_port("tcp/127.0.0.1:7447"), Some(7447));
        assert_eq!(locator_port("tcp/127.0.0.1:7447?timeout=1"), Some(7447));
        assert_eq!(locator_port("tls/host.example:7447"), Some(7447));
        assert_eq!(locator_port("tcp/127.0.0.1"), None);
        assert_eq!(locator_port("tcp/127.0.0.1:notaport"), None);
        assert_eq!(locator_port("tcp/:7447"), None);
        assert_eq!(locator_port("tcp/127.0.0.1:"), None);
        assert_eq!(locator_port("unixsock-stream//run/zenoh.sock"), None);
        assert_eq!(locator_port(""), None);
    }
}

/// Every diagnostic event name the transport can send. The binding's logger
/// has a format for each, tested against this list.
pub const EVENT_NAMES: &[&str] = &[
    "zenoh.link.event",
    "zenoh.transport.event",
    "zenoh.forwarding.map_peer_remap",
    "zenoh.diagnostic.dropped",
    "zenoh.diagnostic.unavailable",
    "zenoh.session.opened",
    "zenoh.session.closed",
    "zenoh.session.rebuilt",
    "zenoh.session.reopened",
    "zenoh.session.replay_failed",
];
