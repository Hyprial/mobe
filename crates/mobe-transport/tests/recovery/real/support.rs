//! Shared parts of the tests that run a real zenoh session through a real
//! fault (#2271). Nothing here replaces a session: every operation goes to
//! a session that `ZenohSessionFactory` opened.
//!
//! - `Relay` is a small TCP relay written here. The dialing transport
//!   connects to the relay and the relay connects to the listening peer, so
//!   a test can cut and restore the one connection between the two without
//!   touching a firewall or a network setting. A cut is silent: the relay
//!   keeps reading from both sockets of every connection and drops every
//!   byte, and it stops listening. Neither session is told that the
//!   connection is gone, so the link between them ends only when the lease
//!   runs out, as after a cable is pulled. `restore` listens again on the
//!   same port and forwards again.
//! - `WitnessFactory` opens real sessions, keeps an `Arc` to each one and
//!   hands the same `Arc` to the owner: no wrapper, so the owner drives the
//!   real session and a test can close that session while the transport
//!   keeps using it. The factory only forwards: `open`, `close`,
//!   `close_for_rebuild`, and the drop record and the diagnostics hub the
//!   transport shares with its sessions.
//! - `Pair` is the transport under test, which dials, and a peer that
//!   listens, with every kind of declaration made on both. Its proofs are
//!   polled with a deadline: a declaration reaches the other session only
//!   after the link has carried it, so no check is made on the first
//!   publish after a declaration.
//! - `channel`, `ChannelSink` and `Received` deliver samples to the test
//!   thread with a deadline. Every message a proof waits for has a payload
//!   no earlier call used, so a sample from before a fault cannot pass a
//!   check made after it.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::diagnostics::DiagnosticHub;
use mobe_transport::session::{CallbackDrops, ZenohSessionFactory};
use mobe_transport::{
    Registration, SampleKind, Session, SessionFactory, SessionState, Sink, Transport,
    TransportConfig, TransportError, TransportEvent, TransportResult, TransportSample,
};

pub const LOCALHOST: Ipv4Addr = Ipv4Addr::LOCALHOST;
const SINK_CAPACITY: usize = 1024;
const ACCEPT_POLL: Duration = Duration::from_millis(10);
const CONDITION_POLL: Duration = Duration::from_millis(20);
const PUMP_BUFFER: usize = 16 * 1024;
pub const GEN: u64 = 7;

pub const INBOX: &str = "mobe/v1/inbox/actor/message";
const INBOX_ALL: &str = "mobe/v1/inbox/actor/*";
const RECEIPT: &str = "mobe/v1/custody-receipt/sender/message";
const FEED: &str = "mobe/v1/feed-read/device";
const TOKEN: &str = "mobe/v1/liveliness/actor/transport";
const PEER_TOKEN: &str = "mobe/v1/liveliness/actor/peer";
const PROBE_TRANSPORT: &str = "mobe/v1/liveliness/actor/probe-transport";
const PROBE_PEER: &str = "mobe/v1/liveliness/actor/probe-peer";
const TOKENS: &str = "mobe/v1/liveliness/actor/*";

/// How long one answer is awaited inside a single poll of a proof.
pub const ANSWER_WAIT: Duration = Duration::from_secs(2);
/// How long a proof is polled before it counts as not holding.
pub const READY: Duration = Duration::from_secs(30);

pub struct ChannelSink(SyncSender<TransportSample>);

impl Sink for ChannelSink {
    fn send(&self, sample: TransportSample) {
        let _ = self.0.send(sample);
    }
}

/// The test's end of a subscriber callback. Samples that arrive while the
/// test waits for another one are put back, so none is lost.
#[derive(Clone)]
pub struct Received {
    receiver: Arc<Mutex<Receiver<TransportSample>>>,
    back: SyncSender<TransportSample>,
}

impl Received {
    /// Wait until a sample with this payload arrives; others are kept.
    pub fn payload(&self, payload: &[u8], wait: Duration) -> Option<TransportSample> {
        self.until(wait, |sample| sample.payload == payload)
    }

    /// Wait until a PUT with this key arrives; others are kept. A DELETE
    /// left over from an earlier token never satisfies this, which is why
    /// every observer proof asks for a PUT of a key made for its stage.
    pub fn put(&self, key: &str, wait: Duration) -> Option<TransportSample> {
        self.until(wait, |sample| {
            sample.key == key && sample.kind == SampleKind::Put
        })
    }

    fn until(
        &self,
        wait: Duration,
        matches: impl Fn(&TransportSample) -> bool,
    ) -> Option<TransportSample> {
        let receiver = self.receiver.lock().unwrap();
        let deadline = Instant::now() + wait;
        let mut kept = Vec::new();
        let found = loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break None;
            }
            match receiver.recv_timeout(remaining) {
                Ok(sample) if matches(&sample) => break Some(sample),
                Ok(sample) => kept.push(sample),
                Err(RecvTimeoutError::Timeout) | Err(RecvTimeoutError::Disconnected) => break None,
            }
        };
        for sample in kept {
            let _ = self.back.send(sample);
        }
        found
    }
}

pub fn channel() -> (Arc<ChannelSink>, Received) {
    let (sender, receiver) = sync_channel(SINK_CAPACITY);
    (
        Arc::new(ChannelSink(sender.clone())),
        Received {
            receiver: Arc::new(Mutex::new(receiver)),
            back: sender,
        },
    )
}

/// A payload no earlier call has used, so a sample from before a fault
/// cannot be mistaken for one from after it.
pub fn unique(label: &str) -> Vec<u8> {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    format!("{label}-{}", NEXT.fetch_add(1, Ordering::Relaxed)).into_bytes()
}

/// A liveliness key used by exactly one stage of one test, so an event left
/// over from another stage can never be its proof.
pub fn unique_token_key(side: &str) -> String {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    format!(
        "mobe/v1/liveliness/actor/{side}-later-{}",
        NEXT.fetch_add(1, Ordering::Relaxed)
    )
}

pub fn free_port() -> u16 {
    let probe = TcpListener::bind((LOCALHOST, 0)).unwrap();
    probe.local_addr().unwrap().port()
}

pub fn endpoint(port: u16) -> String {
    format!("tcp/{LOCALHOST}:{port}")
}

/// A lease of two seconds and a fast redial, so that a cut ends after a few
/// seconds and not after thirty, and a restored link comes back at once.
/// Each side of a link tracks the lease the other advertises, so both
/// sessions of a pair use it. Everything else is the product's default.
pub const SHORT_LEASE_MS: u64 = 2_000;

pub fn short_lease_config() -> TransportConfig {
    TransportConfig {
        lease_ms: SHORT_LEASE_MS,
        connect_retry_initial_ms: 200,
        connect_retry_max_ms: 400,
        ..TransportConfig::default()
    }
}

pub fn wait_until(what: &str, wait: Duration, mut holds: impl FnMut() -> bool) -> bool {
    let started = Instant::now();
    loop {
        if holds() {
            println!("  {what}: holds after {:?}", started.elapsed());
            return true;
        }
        if started.elapsed() >= wait {
            println!("  {what}: DID NOT hold within {wait:?}");
            return false;
        }
        thread::sleep(CONDITION_POLL);
    }
}

/// What the relay did. `open` counts the connections a session still has
/// not closed: it falls when a session drops its side of a connection.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RelaySnapshot {
    pub connections: u64,
    pub open: u64,
    pub bytes_to_listening: u64,
    pub bytes_from_listening: u64,
    pub bytes_discarded: u64,
}

impl RelaySnapshot {
    /// Bytes the relay passed on, both directions together.
    pub fn forwarded(self) -> u64 {
        self.bytes_to_listening + self.bytes_from_listening
    }
}

#[derive(Default)]
pub struct RelayCounters {
    connections: AtomicU64,
    open: AtomicU64,
    /// When the last open connection was closed by its sessions.
    closed_at: Mutex<Option<Instant>>,
    /// The counters when the relay was last cut, read after the listener
    /// stopped, so that a comparison with them covers the cut only.
    at_cut: Mutex<RelaySnapshot>,
    /// When the relay last forwarded a byte in either direction.
    last_activity: Mutex<Option<Instant>>,
    bytes_to_listening: AtomicU64,
    bytes_from_listening: AtomicU64,
    bytes_discarded: AtomicU64,
}

impl RelayCounters {
    fn snapshot(&self) -> RelaySnapshot {
        RelaySnapshot {
            connections: self.connections.load(Ordering::Relaxed),
            open: self.open.load(Ordering::Relaxed),
            bytes_to_listening: self.bytes_to_listening.load(Ordering::Relaxed),
            bytes_from_listening: self.bytes_from_listening.load(Ordering::Relaxed),
            bytes_discarded: self.bytes_discarded.load(Ordering::Relaxed),
        }
    }
}

pub struct Relay {
    port: Mutex<u16>,
    target: SocketAddr,
    counters: Arc<RelayCounters>,
    forwarding: Arc<AtomicBool>,
    /// Increased by every restore. A connection forwards only while the
    /// relay is forwarding and it was accepted in the current epoch, so the
    /// connections a cut black-holed stay black-holed for good.
    epoch: Arc<AtomicU64>,
    accept: Mutex<Option<thread::JoinHandle<()>>>,
    cut_at: Mutex<Option<Instant>>,
    /// Held around the liveness check, the write and the counters of one
    /// chunk, and around the cut's own flag and snapshot: a chunk is either
    /// wholly before the cut or wholly after it, never half forwarded.
    write_guard: Arc<Mutex<()>>,
    bridges: Arc<Mutex<Vec<thread::JoinHandle<()>>>>,
    streams: Arc<Mutex<Vec<TcpStream>>>,
}

impl Relay {
    /// Listen on a loopback port the operating system assigns; every
    /// connection is bridged to `target_port` until the relay is cut.
    pub fn start(target_port: u16) -> Self {
        let relay = Self {
            port: Mutex::new(0),
            target: SocketAddr::from((LOCALHOST, target_port)),
            counters: Arc::new(RelayCounters::default()),
            forwarding: Arc::new(AtomicBool::new(true)),
            epoch: Arc::new(AtomicU64::new(0)),
            accept: Mutex::new(None),
            cut_at: Mutex::new(None),
            write_guard: Arc::new(Mutex::new(())),
            bridges: Arc::new(Mutex::new(Vec::new())),
            streams: Arc::new(Mutex::new(Vec::new())),
        };
        relay.restore();
        relay
    }

    /// The loopback port the relay listens on while it is not cut.
    pub fn port(&self) -> u16 {
        *self.port.lock().unwrap()
    }

    /// The endpoint a dialing session connects to.
    pub fn endpoint(&self) -> String {
        endpoint(self.port())
    }

    pub fn snapshot(&self) -> RelaySnapshot {
        self.counters.snapshot()
    }

    /// The instant of the most recent cut, as the relay saw it.
    pub fn cut_at(&self) -> Instant {
        self.cut_at
            .lock()
            .unwrap()
            .expect("the relay was cut at least once")
    }

    /// Stop listening and black-hole the connections already open: the
    /// relay goes on reading from both sockets of each and drops every
    /// byte. No end of stream reaches either session, so the link ends only
    /// when the lease runs out.
    pub fn cut(&self) {
        {
            let _write = self.write_guard.lock().unwrap();
            self.forwarding.store(false, Ordering::Release);
            *self.cut_at.lock().unwrap() = Some(Instant::now());
        }
        if let Some(accept) = self.accept.lock().unwrap().take() {
            let _ = accept.join();
        }
        *self.counters.closed_at.lock().unwrap() = None;
        *self.counters.at_cut.lock().unwrap() = self.counters.snapshot();
    }

    /// The counters as they were when the relay was cut, after its
    /// listener stopped.
    pub fn at_cut(&self) -> RelaySnapshot {
        *self.counters.at_cut.lock().unwrap()
    }

    /// When the sessions on both ends of a connection closed it, if that
    /// happened since the last cut and no connection is open now.
    pub fn closed_at(&self) -> Option<Instant> {
        *self.counters.closed_at.lock().unwrap()
    }

    /// How long after the last byte the relay forwarded the sessions had
    /// closed every connection. The lease runs from the last traffic, not
    /// from the cut, so this is the duration to compare with it. The stamp
    /// is taken before the write, so no received byte is newer than it and
    /// the comparison holds by construction, without a margin.
    pub fn idle_at_close(&self) -> Option<Duration> {
        let closed = self.closed_at()?;
        let last = *self.counters.last_activity.lock().unwrap();
        last.and_then(|last| closed.checked_duration_since(last))
    }

    /// Listen again on the same port. Connections accepted from now on are
    /// forwarded; those black-holed by the cut never are. Forwarding is
    /// enabled before the accept thread starts, so the thread cannot exit
    /// immediately on a flag that is still false.
    pub fn restore(&self) {
        {
            let _write = self.write_guard.lock().unwrap();
            self.epoch.fetch_add(1, Ordering::Release);
            self.forwarding.store(true, Ordering::Release);
        }
        let listener = TcpListener::bind((LOCALHOST, self.port())).unwrap();
        *self.port.lock().unwrap() = listener.local_addr().unwrap().port();
        listener.set_nonblocking(true).unwrap();
        let accept = thread::Builder::new()
            .name("test-relay-accept".to_owned())
            .spawn({
                let counters = Arc::clone(&self.counters);
                let target = self.target;
                let forwarding = Arc::clone(&self.forwarding);
                let epoch = Arc::clone(&self.epoch);
                let write_guard = Arc::clone(&self.write_guard);
                let bridges = Arc::clone(&self.bridges);
                let streams = Arc::clone(&self.streams);
                move || {
                    Self::accept_loop(
                        listener,
                        target,
                        counters,
                        forwarding,
                        epoch,
                        write_guard,
                        bridges,
                        streams,
                    )
                }
            })
            .unwrap();
        *self.accept.lock().unwrap() = Some(accept);
    }

    /// The listener does not block, so that a cut can stop it. On macOS an
    /// accepted socket inherits that, and the first read of a bridge would
    /// end it, so the socket is set to block again.
    fn accept_loop(
        listener: TcpListener,
        target: SocketAddr,
        counters: Arc<RelayCounters>,
        forwarding: Arc<AtomicBool>,
        epoch: Arc<AtomicU64>,
        write_guard: Arc<Mutex<()>>,
        bridges: Arc<Mutex<Vec<thread::JoinHandle<()>>>>,
        streams: Arc<Mutex<Vec<TcpStream>>>,
    ) {
        loop {
            let dialed = match listener.accept() {
                Ok((dialed, _)) => dialed,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    if !forwarding.load(Ordering::Acquire) {
                        return;
                    }
                    thread::sleep(ACCEPT_POLL);
                    continue;
                }
                Err(error) => panic!("the relay could not accept: {error}"),
            };
            if !forwarding.load(Ordering::Acquire) {
                return;
            }
            dialed.set_nonblocking(false).unwrap();
            streams.lock().unwrap().push(dialed.try_clone().unwrap());
            let upstream = match TcpStream::connect(target) {
                Ok(upstream) => upstream,
                Err(_) => {
                    let _ = dialed.shutdown(std::net::Shutdown::Both);
                    continue;
                }
            };
            streams.lock().unwrap().push(upstream.try_clone().unwrap());
            counters.connections.fetch_add(1, Ordering::Relaxed);
            counters.open.fetch_add(1, Ordering::Relaxed);
            let bridge = thread::Builder::new()
                .name("test-relay-bridge".to_owned())
                .spawn({
                    let counters = Arc::clone(&counters);
                    let forwarding = Arc::clone(&forwarding);
                    let epoch = Arc::clone(&epoch);
                    let write_guard = Arc::clone(&write_guard);
                    move || Self::bridge(dialed, upstream, counters, forwarding, epoch, write_guard)
                })
                .unwrap();
            bridges.lock().unwrap().push(bridge);
        }
    }

    /// One thread per direction. Each owns its own handle of the socket it
    /// reads and of the socket it writes, so neither waits for the other.
    /// The connection counts as open until both directions have ended,
    /// which is when both sessions have closed their side of it.
    fn bridge(
        dialed: TcpStream,
        upstream: TcpStream,
        counters: Arc<RelayCounters>,
        forwarding: Arc<AtomicBool>,
        epoch: Arc<AtomicU64>,
        write_guard: Arc<Mutex<()>>,
    ) {
        let _ = dialed.set_nodelay(true);
        let _ = upstream.set_nodelay(true);
        let accepted_in = epoch.load(Ordering::Acquire);
        let dialed_read = dialed.try_clone().unwrap();
        let upstream_write = upstream.try_clone().unwrap();
        let state = (&*forwarding, &*epoch, &*write_guard);
        thread::scope(|scope| {
            let counters = &counters;
            let state = state;
            scope.spawn(move || {
                Self::pump(
                    dialed_read,
                    upstream_write,
                    true,
                    counters,
                    state.0,
                    state.1,
                    state.2,
                    accepted_in,
                )
            });
            Self::pump(
                upstream,
                dialed,
                false,
                counters,
                state.0,
                state.1,
                state.2,
                accepted_in,
            );
        });
        drop(forwarding);
        drop(epoch);
        drop(write_guard);
        if counters.open.fetch_sub(1, Ordering::Relaxed) == 1 {
            *counters.closed_at.lock().unwrap() = Some(Instant::now());
        }
    }

    /// Copy from `from` to `to`. While the connection is black-holed the
    /// copy goes on reading and drops what it read: the sender's buffer
    /// never fills, the connection stays open, and no end of stream reaches
    /// either session. The lease has to run out.
    fn pump(
        mut from: TcpStream,
        mut to: TcpStream,
        towards_listening: bool,
        counters: &RelayCounters,
        forwarding: &AtomicBool,
        epoch: &AtomicU64,
        write_guard: &Mutex<()>,
        accepted_in: u64,
    ) {
        let mut buffer = [0_u8; PUMP_BUFFER];
        loop {
            let read = match from.read(&mut buffer) {
                Ok(0) | Err(_) => return,
                Ok(read) => read,
            };
            let _guard = write_guard.lock().unwrap();
            if forwarding.load(Ordering::Acquire) && epoch.load(Ordering::Acquire) == accepted_in {
                let stamp = Instant::now();
                if to.write_all(&buffer[..read]).is_err() {
                    return;
                }
                let forwarded = if towards_listening {
                    &counters.bytes_to_listening
                } else {
                    &counters.bytes_from_listening
                };
                forwarded.fetch_add(read as u64, Ordering::Relaxed);
                *counters.last_activity.lock().unwrap() = Some(stamp);
            } else {
                counters
                    .bytes_discarded
                    .fetch_add(read as u64, Ordering::Relaxed);
            }
        }
    }
}

impl Drop for Relay {
    fn drop(&mut self) {
        self.cut();
        for stream in self.streams.lock().unwrap().drain(..) {
            let _ = stream.shutdown(std::net::Shutdown::Both);
        }
        for bridge in self.bridges.lock().unwrap().drain(..) {
            let _ = bridge.join();
        }
    }
}

/// Every session the real factory opened for this transport, in order, and
/// how many opens the owner asked for.
#[derive(Default)]
pub struct Opened {
    real: Mutex<Vec<Arc<dyn Session>>>,
    pub opens: AtomicU64,
}

/// Opens real sessions and retains an `Arc` to each, so a test can close
/// the real session behind the transport's back.
pub struct WitnessFactory {
    real: ZenohSessionFactory,
    pub opened: Arc<Opened>,
}

impl WitnessFactory {
    pub fn new() -> Arc<Self> {
        Arc::new(Self {
            real: ZenohSessionFactory::default(),
            opened: Arc::new(Opened::default()),
        })
    }

    /// The real session the owner installed at `index`, counting the first
    /// open as zero.
    pub fn real(&self, index: usize) -> Arc<dyn Session> {
        Arc::clone(&self.opened.real.lock().unwrap()[index])
    }
}

impl SessionFactory for WitnessFactory {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let real = self.real.open(config)?;
        self.opened.opens.fetch_add(1, Ordering::Relaxed);
        self.opened.real.lock().unwrap().push(Arc::clone(&real));
        Ok(real)
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }

    fn close_for_rebuild(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<Option<TransportError>> {
        self.real.close_for_rebuild(session, deadline, force_native)
    }

    fn close_candidate(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        self.real.close_candidate(session, deadline)
    }

    fn share_drops(&self, drops: Arc<CallbackDrops>) {
        self.real.share_drops(drops);
    }

    fn share_diagnostics(&self, diagnostics: Arc<DiagnosticHub>) {
        self.real.share_diagnostics(diagnostics);
    }
}

/// The subscriber callbacks of the four channels a pair uses.
struct Sinks {
    to_transport: Arc<ChannelSink>,
    to_peer: Arc<ChannelSink>,
    seen_by_transport: Arc<ChannelSink>,
    seen_by_peer: Arc<ChannelSink>,
}

#[derive(Default)]
struct Hooks {
    before: AtomicUsize,
    after: AtomicUsize,
}

impl Hooks {
    fn counts(&self) -> (usize, usize) {
        (
            self.before.load(Ordering::Relaxed),
            self.after.load(Ordering::Relaxed),
        )
    }
}

/// The transport under test, which dials, and a peer that listens, with
/// every kind of declaration made on both. The transport's rebuild hooks
/// are counted.
pub struct Pair {
    pub transport: Transport,
    pub peer: Transport,
    pub factory: Arc<WitnessFactory>,
    hooks: Arc<Hooks>,
    peer_to_transport: Received,
    transport_to_peer: Received,
    peer_sees_tokens: Received,
    transport_sees_tokens: Received,
    registrations: Vec<Registration>,
}

impl Pair {
    /// The transport connects to `dial`; the peer listens on `target`, so
    /// `dial` is where the peer can be reached, directly or through a relay.
    pub fn open(target: u16, dial: &str) -> Self {
        let peer = Transport::new(TransportConfig {
            listen: vec![endpoint(target)],
            ..short_lease_config()
        });
        let factory = WitnessFactory::new();
        let transport = Transport::with_factory(
            TransportConfig {
                connect: vec![dial.to_owned()],
                ..short_lease_config()
            },
            factory.clone(),
        )
        .unwrap();
        let hooks = Arc::new(Hooks::default());
        let (to_transport, peer_to_transport) = channel();
        let (to_peer, transport_to_peer) = channel();
        let (seen_by_peer, peer_sees_tokens) = channel();
        let (seen_by_transport, transport_sees_tokens) = channel();
        let mut pair = Self {
            transport,
            peer,
            factory,
            hooks,
            peer_to_transport,
            transport_to_peer,
            peer_sees_tokens,
            transport_sees_tokens,
            registrations: Vec::new(),
        };
        pair.declare(Sinks {
            to_transport,
            to_peer,
            seen_by_transport,
            seen_by_peer,
        });
        pair
    }

    /// A pair whose transport dials the peer directly.
    pub fn direct() -> Self {
        let target = free_port();
        Self::open(target, &endpoint(target))
    }

    /// Every declaration of the pair, in a fixed order.
    ///
    /// An observer that does not ask for history hears only tokens declared
    /// after it is in place on the session that declares them, and it is in
    /// place there only once the link has carried it. So each token is
    /// declared only after the observer on the other side has been proved
    /// installed, by a probe token that it sees and that is then dropped.
    fn declare(&mut self, sinks: Sinks) {
        let Sinks {
            to_transport,
            to_peer,
            seen_by_transport,
            seen_by_peer,
        } = sinks;
        let transport = &self.transport;
        let peer = &self.peer;
        let counted = Arc::clone(&self.hooks);
        let before_hook = transport.on_rebuild(Arc::new(move || {
            counted.before.fetch_add(1, Ordering::Relaxed);
        }));
        let counted = Arc::clone(&self.hooks);
        let after_hook = transport.on_rebuild_complete(Arc::new(move || {
            counted.after.fetch_add(1, Ordering::Relaxed);
        }));
        let mut registrations = vec![
            transport
                .subscribe(INBOX_ALL, to_transport, GEN)
                .expect("subscription on the open session"),
            transport
                .declare_queryable(RECEIPT, Box::new(|_| Ok(Some(b"receipt".to_vec()))), GEN)
                .expect("queryable on the open session"),
            transport
                .declare_query_handler(
                    FEED,
                    Box::new(|key, _| Ok(vec![(key.to_owned(), b"feed".to_vec())])),
                    GEN,
                )
                .expect("query handler on the open session"),
            transport
                .observe_liveliness(TOKENS, seen_by_transport, false, GEN)
                .expect("liveliness observer on the open session"),
            peer.subscribe(INBOX_ALL, to_peer, GEN)
                .expect("subscription on the peer"),
            peer.observe_liveliness(TOKENS, seen_by_peer, false, GEN)
                .expect("liveliness observer on the peer"),
        ];
        let mut probe = transport
            .declare_liveliness(PROBE_TRANSPORT, GEN)
            .expect("probe token on the transport");
        assert!(
            self.proof(
                "setup: the peer's observer is installed (it saw a probe token of the transport)",
                |pair| pair
                    .peer_sees_tokens
                    .put(PROBE_TRANSPORT, ANSWER_WAIT)
                    .is_some(),
            ),
            "the peer's observer never saw a token; the pair cannot be set up"
        );
        probe.close();
        let mut probe = peer
            .declare_liveliness(PROBE_PEER, GEN)
            .expect("probe token on the peer");
        assert!(
            self.proof(
                "setup: the transport's observer is installed (it saw a probe token of the peer)",
                |pair| pair
                    .transport_sees_tokens
                    .put(PROBE_PEER, ANSWER_WAIT)
                    .is_some(),
            ),
            "the transport's observer never saw a token; the pair cannot be set up"
        );
        probe.close();
        registrations.extend([
            transport
                .declare_liveliness(TOKEN, GEN)
                .expect("liveliness token on the transport"),
            peer.declare_liveliness(PEER_TOKEN, GEN)
                .expect("liveliness token on the peer"),
            before_hook,
            after_hook,
        ]);
        self.registrations = registrations;
    }

    pub fn generation(&self) -> u64 {
        self.transport.session_health().generation
    }

    pub fn state(&self) -> SessionState {
        self.transport.session_health().state
    }

    pub fn reopened(&self) -> usize {
        self.transport.event_count(TransportEvent::SessionReopened)
    }

    pub fn opens(&self) -> u64 {
        self.factory.opened.opens.load(Ordering::Relaxed)
    }

    pub fn hook_counts(&self) -> (usize, usize) {
        self.hooks.counts()
    }

    /// Print what the transport says about its session: the numbers that
    /// tell a reopen (generation up by one, one SessionReopened, each
    /// rebuild hook once) from a link that zenoh healed itself (all
    /// unchanged).
    pub fn report(&self, what: &str) {
        let health = self.transport.session_health();
        println!(
            "  {what}: generation={} state={:?} reopened={} before_hook={} after_hook={} opens={} zenoh_link_delete={}",
            health.generation,
            health.state,
            self.reopened(),
            self.hooks.counts().0,
            self.hooks.counts().1,
            self.opens(),
            health.counters.zenoh_link_delete,
        );
    }

    /// Poll one proof until it holds or `READY` passes. Prints how long it
    /// took, so the output shows that each declaration was used again.
    pub fn proof(&self, label: &str, holds: impl Fn(&Pair) -> bool) -> bool {
        wait_until(label, READY, || holds(self))
    }

    /// Whether nothing with this payload reached the transport's
    /// subscription within `wait`.
    pub fn missed_transport(&self, payload: &[u8], wait: Duration) -> bool {
        self.peer_to_transport.payload(payload, wait).is_none()
    }

    /// `missed_transport` for the peer's subscription.
    pub fn missed_peer(&self, payload: &[u8], wait: Duration) -> bool {
        self.transport_to_peer.payload(payload, wait).is_none()
    }

    /// Whether a message with this payload has arrived at the peer's
    /// subscription; waits up to `ANSWER_WAIT` for it.
    pub fn reached_peer(&self, payload: &[u8]) -> bool {
        self.transport_to_peer
            .payload(payload, ANSWER_WAIT)
            .is_some()
    }

    /// A new message each way, through subscriptions that already exist.
    pub fn messages_both_ways(&self, stage: &str) -> [bool; 2] {
        let payload = unique(&format!("{stage}-peer-to-transport"));
        let label = format!("{stage}: the subscription on the transport receives a new message");
        let first = self.proof(&label, |pair| {
            pair.peer.put(INBOX, &payload).is_ok()
                && pair
                    .peer_to_transport
                    .payload(&payload, ANSWER_WAIT)
                    .is_some()
        });
        let payload = unique(&format!("{stage}-transport-to-peer"));
        let label = format!("{stage}: the subscription on the peer receives a new message");
        let second = self.proof(&label, |pair| {
            pair.transport.put(INBOX, &payload).is_ok()
                && pair
                    .transport_to_peer
                    .payload(&payload, ANSWER_WAIT)
                    .is_some()
        });
        [first, second]
    }

    /// The queryable and the query handler the transport declared answer a
    /// query from the peer.
    pub fn queries(&self, stage: &str) -> [bool; 2] {
        let label = format!("{stage}: the queryable on the transport answers the peer");
        let queryable = self.proof(&label, |pair| {
            pair.peer
                .get(RECEIPT, ANSWER_WAIT, None, false)
                .is_ok_and(|samples| samples.len() == 1 && samples[0].payload == b"receipt")
        });
        let label = format!("{stage}: the query handler on the transport answers the peer");
        let handler = self.proof(&label, |pair| {
            pair.peer
                .query(FEED, b"ask", ANSWER_WAIT, None, false)
                .is_ok_and(|samples| samples.len() == 1 && samples[0].payload == b"feed")
        });
        [queryable, handler]
    }

    /// The peer finds the token the transport declared with a liveliness
    /// query.
    pub fn transport_token_is_queried(&self, stage: &str) -> bool {
        let label = format!("{stage}: the liveliness token on the transport is seen by the peer");
        self.proof(&label, |pair| {
            pair.peer
                .get_liveliness(TOKEN, ANSWER_WAIT)
                .is_ok_and(|samples| samples.len() == 1 && samples[0].key == TOKEN)
        })
    }

    /// The peer declares another token, and the observer the transport
    /// declared sees it. A replayed observer is a new declaration and is
    /// not told about tokens that are already live (it does not ask for
    /// history), so after a reopen this is the proof for it.
    pub fn transport_observer_sees_new_peer_token(&self, stage: &str) -> bool {
        let label = format!(
            "{stage}: the liveliness observer on the transport sees a token the peer declares now"
        );
        let key = unique_token_key("peer");
        let mut token = self
            .peer
            .declare_liveliness(&key, GEN)
            .expect("the peer declares another token");
        let held = self.proof(&label, |pair| {
            pair.transport_sees_tokens.put(&key, ANSWER_WAIT).is_some()
        });
        token.close();
        held
    }

    /// The transport declares another token, and the observer the peer
    /// declared sees it. The event of the transport's first token is
    /// reserved for `transport_token_is_live`, so this is the proof for the
    /// peer's observer in `every_proof`.
    pub fn peer_observer_sees_new_transport_token(&self, stage: &str) -> bool {
        let label = format!(
            "{stage}: the liveliness observer on the peer sees a token the transport declares now"
        );
        let key = unique_token_key("transport");
        let mut token = self
            .transport
            .declare_liveliness(&key, GEN)
            .expect("the transport declares another token");
        let held = self.proof(&label, |pair| {
            pair.peer_sees_tokens.put(&key, ANSWER_WAIT).is_some()
        });
        token.close();
        held
    }

    /// Every declaration proved, each with something that crosses the link
    /// now: two subscriptions, the queryable, the query handler, the token
    /// the transport declared (found by the peer with a query) and both
    /// observers (each sees a token the other side declares now). An
    /// observer that does not ask for history hears only tokens declared
    /// after it is in place on the session that declares them, so a new
    /// token is the proof for it whether or not its session was replaced.
    pub fn every_proof(&self, stage: &str) -> bool {
        let mut held = Vec::new();
        held.extend(self.messages_both_ways(stage));
        held.extend(self.queries(stage));
        held.push(self.transport_token_is_queried(stage));
        held.push(self.transport_observer_sees_new_peer_token(stage));
        held.push(self.peer_observer_sees_new_transport_token(stage));
        held.iter().all(|one| *one)
    }

    /// Close the real session behind the transport, then print what zenoh
    /// returns from it. Returns the text and whether the session says it is
    /// closed.
    pub fn close_real_session(&self) -> (String, bool) {
        let real = self.factory.real(0);
        real.close(None).expect("the real session closes");
        let error = real
            .put(INBOX, b"after the close")
            .expect_err("a closed session refuses a put");
        let closed = real.is_closed();
        println!("  zenoh 1.9.0 returned from a put on the closed session: {error:?}");
        println!("  the closed session reports is_closed: {closed}");
        (error.to_string(), closed)
    }

    /// What a single reopen looks like from outside.
    pub fn assert_reopened_once(&self, generation_before: u64, stage: &str) {
        assert_eq!(
            self.state(),
            SessionState::Open,
            "{stage}: the transport is not open"
        );
        assert_eq!(
            self.generation(),
            generation_before + 1,
            "{stage}: generation plus one"
        );
        assert_eq!(self.reopened(), 1, "{stage}: one reopening");
        let hooks_ran = wait_until(
            &format!("{stage}: each rebuild hook ran once"),
            READY,
            || self.hook_counts() == (1, 1),
        );
        assert!(
            hooks_ran,
            "{stage}: the rebuild hooks did not both run: {:?}",
            self.hook_counts(),
        );
        assert_eq!(self.opens(), 2, "{stage}: the first open and one reopen");
    }
}

impl Drop for Pair {
    fn drop(&mut self) {
        for registration in &mut self.registrations {
            registration.close();
        }
        let _ = self.transport.close(Some(Duration::from_secs(10)));
        let _ = self.peer.close(Some(Duration::from_secs(10)));
    }
}
