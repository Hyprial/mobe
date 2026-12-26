//! Part 1 of #2271: the connection between two real zenoh sessions is cut
//! for a while and then restored, and nothing is restarted.
//!
//! The dialing transport connects to a relay written in the test, and the
//! relay connects to the listening peer. `Relay::cut` stops the listener and
//! black-holes the connection that is open: it goes on reading from both
//! sockets and drops every byte, so neither session is told that anything
//! happened. The link between the two sessions ends only when the lease runs
//! out. `Relay::restore` listens again on the same port; the connection the
//! cut black-holed stays black-holed, as after a cable is replaced.
//!
//! What the output proves, in this order:
//!
//! 1. Before the cut every declaration works and one connection carries
//!    traffic in both directions, so the relay is in the path.
//! 2. Right after the cut a message published from each side reaches
//!    neither side, each given two seconds.
//! 3. The lease ran out: both sessions closed their side of the connection,
//!    which the relay sees as an end of stream, and the cut then goes on
//!    until it has lasted one lease, one keep-alive interval and a margin.
//! 4. Still during the cut, a second message from each side reaches neither
//!    side, and the relay forwarded nothing and dropped something.
//! 5. After the restore exactly one new connection is made, and every
//!    declaration works again: subscriptions, a queryable, a query handler,
//!    a liveliness token and two liveliness observers.
//!
//! The transport also prints its generation, its reopen count and how often
//! its rebuild hooks ran. Which mechanism healed the link is what those
//! numbers say, and they are observed here, not assumed.

use std::io::{ErrorKind, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::sync::mpsc::sync_channel;
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use super::real_support::{
    unique, wait_until, Pair, Relay, RelaySnapshot, INBOX, LOCALHOST, READY, SHORT_LEASE_MS,
};

/// How long a message published during the cut is given to arrive. On the
/// loopback between two linked sessions a message arrives within
/// milliseconds.
const SILENCE: Duration = Duration::from_secs(2);
/// The cut lasts one lease, one keep-alive interval (a quarter of the
/// lease) and this margin, so that the lease of a session that last heard
/// from the other side just before the cut has run out too.
const CUT_MARGIN_MS: u64 = 2_000;
/// Extra time for the sessions to close their side of the connection.
const CLOSE_MARGIN: Duration = Duration::from_secs(5);

fn cut_duration() -> Duration {
    Duration::from_millis(SHORT_LEASE_MS + SHORT_LEASE_MS / 4 + CUT_MARGIN_MS)
}

fn print_snapshot(stage: &str, snapshot: RelaySnapshot) {
    println!(
        "  the relay {stage}: connections={} open={} to the listening side={} bytes, from it={} bytes, discarded={} bytes",
        snapshot.connections,
        snapshot.open,
        snapshot.bytes_to_listening,
        snapshot.bytes_from_listening,
        snapshot.bytes_discarded,
    );
}

/// One message published from each side during the cut; each is given
/// `SILENCE` to arrive at the other side. Returns whether neither did.
fn both_sides_silent(pair: &Pair, stage: &str) -> [bool; 2] {
    let to_transport = unique(&format!("{stage}-cut-peer-to-transport"));
    pair.peer
        .put(INBOX, &to_transport)
        .expect("the peer's session accepts the message");
    let to_peer = unique(&format!("{stage}-cut-transport-to-peer"));
    pair.transport
        .put(INBOX, &to_peer)
        .expect("the transport's session accepts the message");
    let peer_to_transport = pair.missed_transport(&to_transport, SILENCE);
    let transport_to_peer = pair.missed_peer(&to_peer, SILENCE);
    println!(
        "  {stage}: peer to transport arrived={} transport to peer arrived={}",
        !peer_to_transport, !transport_to_peer
    );
    [peer_to_transport, transport_to_peer]
}

#[test]
fn a_cut_between_two_real_sessions_that_outlasts_the_lease_heals_without_a_restart() {
    let target = super::real_support::free_port();
    let relay = Relay::start(target);
    let pair = Pair::open(target, &relay.endpoint());
    println!(
        "the transport dials the relay on port {} and the relay dials the peer on port {target}",
        relay.port()
    );

    let before = relay.snapshot();
    print_snapshot("before the cut", before);
    assert_eq!(
        before.connections, 1,
        "exactly one connection before the cut"
    );
    assert_eq!(before.open, 1, "that connection is open");
    assert!(
        before.bytes_to_listening > 0 && before.bytes_from_listening > 0,
        "the relay carried traffic in both directions"
    );
    pair.report("before the cut");
    assert!(
        pair.every_proof("before the cut"),
        "the pair does not work before the cut"
    );

    relay.cut();
    let cut_at = relay.cut_at();
    let at_cut = relay.at_cut();
    println!("the relay is cut: it does not listen and drops every byte");
    print_snapshot("at the cut", at_cut);
    assert_eq!(
        at_cut.open, 1,
        "the connection that was black-holed is open"
    );

    let right_after = both_sides_silent(&pair, "right after the cut");
    assert!(
        right_after.iter().all(|silent| *silent),
        "a message passed during the cut, right after it"
    );

    let expired = wait_until(
        "the lease ran out on both sides: both sessions closed their side of the connection",
        cut_duration() + CLOSE_MARGIN,
        || relay.closed_at().is_some(),
    );
    let idle_at_close = relay.idle_at_close();
    println!(
        "  both sessions closed their side of the connection {idle_at_close:?} after the last forwarded byte (the lease is {SHORT_LEASE_MS} ms)"
    );
    assert!(expired, "a session kept its side of the connection open");
    assert!(
        idle_at_close.is_some_and(|idle| idle >= Duration::from_millis(SHORT_LEASE_MS)),
        "the connection closed less than a lease after the last forwarded byte: was the cut silent?"
    );

    let lasted = wait_until(
        "the cut has lasted long enough",
        cut_duration() + CLOSE_MARGIN,
        || cut_at.elapsed() >= cut_duration(),
    );
    assert!(lasted, "the cut did not last long enough");
    let during = relay.snapshot();
    print_snapshot("during the cut", during);
    println!(
        "  the cut has lasted {:?} when it is restored",
        cut_at.elapsed()
    );
    assert_eq!(
        during.connections, at_cut.connections,
        "no new connection during the cut"
    );
    assert_eq!(
        during.forwarded(),
        at_cut.forwarded(),
        "the relay forwarded nothing during the cut"
    );
    assert!(
        during.bytes_discarded > at_cut.bytes_discarded,
        "the relay dropped nothing, so nothing was sent during the cut"
    );

    let still_cut = both_sides_silent(&pair, "after the lease ran out, still cut");
    assert!(
        still_cut.iter().all(|silent| *silent),
        "a message passed during the cut, after the lease ran out"
    );
    pair.report("during the cut");

    relay.restore();
    let restored_at = Instant::now();
    println!(
        "the relay listens again on port {}, {:?} after the cut",
        relay.port(),
        cut_at.elapsed()
    );

    let reconnected = wait_until(
        "the dialing session connects to the relay again",
        READY,
        || relay.snapshot().connections > during.connections,
    );
    assert!(reconnected, "no new connection after the restore");
    println!(
        "  a new connection reached the relay {:?} after the restore",
        restored_at.elapsed()
    );
    let after = relay.snapshot();
    print_snapshot("after the restore", after);
    assert_eq!(
        after.connections,
        at_cut.connections + 1,
        "exactly one new connection"
    );
    assert_eq!(after.open, 1, "one connection is open again");
    let carried = wait_until(
        "the relay carries bytes in both directions again",
        READY,
        || {
            let now = relay.snapshot();
            now.bytes_to_listening > during.bytes_to_listening
                && now.bytes_from_listening > during.bytes_from_listening
        },
    );
    let after = relay.snapshot();
    assert!(
        carried,
        "the new connection carried nothing: {:?} against {:?} during the cut",
        after, during
    );
    assert!(
        after.bytes_discarded == during.bytes_discarded,
        "the black-holed connection came back to life"
    );
    pair.report("after the restore");
    assert!(
        pair.every_proof("after the restore"),
        "a declaration does not work after the restore"
    );
    let end = relay.snapshot();
    print_snapshot("at the end", end);
    assert_eq!(end.open, 1, "one connection is open at the end");
    assert_eq!(end.connections, after.connections, "no second reconnect");
}

const RELAY_DEADLINE: Duration = Duration::from_secs(5);
const TCP_POLL: Duration = Duration::from_millis(10);

fn connect_to_relay(relay: &Relay, target: &TcpListener) -> (TcpStream, TcpStream) {
    let addr = SocketAddr::from((LOCALHOST, relay.port()));
    let sender = TcpStream::connect_timeout(&addr, RELAY_DEADLINE).unwrap();
    let deadline = Instant::now() + RELAY_DEADLINE;
    let receiver = loop {
        assert!(
            Instant::now() < deadline,
            "the relay never dialed its target"
        );
        match target.accept() {
            Ok((stream, _)) => break stream,
            Err(error) if error.kind() == ErrorKind::WouldBlock => thread::sleep(TCP_POLL),
            Err(error) => panic!("accepting the relay's connection: {error}"),
        }
    };
    receiver.set_nonblocking(false).unwrap();
    for stream in [&sender, &receiver] {
        stream.set_read_timeout(Some(RELAY_DEADLINE)).unwrap();
        stream.set_write_timeout(Some(RELAY_DEADLINE)).unwrap();
    }
    (sender, receiver)
}

fn relay_target() -> TcpListener {
    let target = TcpListener::bind((LOCALHOST, 0)).unwrap();
    target.set_nonblocking(true).unwrap();
    target
}

#[test]
fn tcp_relay_can_cut_restore_and_drop_while_a_receiver_is_backed_up() {
    let target = relay_target();
    let relay = Relay::start(target.local_addr().unwrap().port());
    let (mut sender, _unread_receiver) = connect_to_relay(&relay, &target);
    sender.set_nonblocking(true).unwrap();
    let flood = [0_u8; 16 * 1024];
    let deadline = Instant::now() + RELAY_DEADLINE;
    let mut last_progress = Instant::now();
    let mut sent = 0;
    let mut forwarded = 0;
    loop {
        assert!(
            Instant::now() < deadline,
            "the unread TCP path never filled"
        );
        let now = relay.snapshot().bytes_to_listening;
        if now != forwarded {
            forwarded = now;
            last_progress = Instant::now();
        }
        match sender.write(&flood) {
            Ok(n) if n > 0 => {
                sent += n as u64;
                last_progress = Instant::now();
            }
            Err(error) if error.kind() == ErrorKind::Interrupted => continue,
            Err(error) if error.kind() == ErrorKind::WouldBlock => {
                if last_progress.elapsed() >= Duration::from_millis(250)
                    && forwarded > 0
                    && sent > forwarded
                {
                    break;
                }
                thread::sleep(TCP_POLL);
            }
            other => panic!("filling the unread TCP path: {other:?}"),
        }
    }
    let (done, result) = sync_channel(1);
    thread::spawn(move || {
        relay.cut();
        relay.restore();
        drop(relay);
        let _ = done.send(());
    });
    result
        .recv_timeout(RELAY_DEADLINE)
        .expect("cut, restore and drop must finish while the target is still not reading");
}

#[test]
fn tcp_relay_never_forwards_a_delayed_bridge_accepted_before_the_cut() {
    let target = relay_target();
    let (entered, bridge_entered) = sync_channel(1);
    let (resume, resume_bridge) = sync_channel(1);
    let first = Mutex::new(Some((entered, resume_bridge)));
    let relay = Relay::start_with_bridge_hook(target.local_addr().unwrap().port(), move || {
        let first_bridge = first.lock().unwrap().take();
        if let Some((entered, resume_bridge)) = first_bridge {
            entered.send(()).unwrap();
            resume_bridge.recv_timeout(RELAY_DEADLINE).unwrap();
        }
    });
    let (mut old_sender, mut old_receiver) = connect_to_relay(&relay, &target);
    bridge_entered.recv_timeout(RELAY_DEADLINE).unwrap();
    let port = relay.port();
    relay.cut();
    let at_cut = relay.at_cut();
    assert_eq!(at_cut.open, 1);
    relay.restore();
    assert_eq!(relay.port(), port);
    resume.send(()).unwrap();

    old_sender.write_all(b"a").unwrap();
    old_receiver.write_all(b"b").unwrap();
    assert!(wait_until(
        "both old directions are discarded",
        RELAY_DEADLINE,
        || {
            let now = relay.snapshot();
            now.bytes_discarded >= at_cut.bytes_discarded + 2
                || now.forwarded() > at_cut.forwarded()
        }
    ));
    let old = relay.snapshot();
    assert_eq!(
        old.forwarded(),
        at_cut.forwarded(),
        "the old bridge revived"
    );
    assert_eq!(old.bytes_discarded, at_cut.bytes_discarded + 2);
    assert_eq!(old.open, 1);
    for stream in [&mut old_sender, &mut old_receiver] {
        stream
            .set_read_timeout(Some(Duration::from_millis(100)))
            .unwrap();
        let error = stream
            .read(&mut [0])
            .expect_err("the old stream got data or EOF");
        assert!(matches!(
            error.kind(),
            ErrorKind::TimedOut | ErrorKind::WouldBlock
        ));
    }

    let (mut new_sender, mut new_receiver) = connect_to_relay(&relay, &target);
    new_sender.write_all(b"x").unwrap();
    new_receiver.write_all(b"y").unwrap();
    let mut byte = [0];
    new_receiver.read_exact(&mut byte).unwrap();
    assert_eq!(&byte, b"x");
    new_sender.read_exact(&mut byte).unwrap();
    assert_eq!(&byte, b"y");
}
