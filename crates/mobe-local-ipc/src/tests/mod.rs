//! The client against listeners this crate opens itself. Each listener serves
//! one accepted peer; refusals sit beside a connection that succeeds.

mod listener;

use crate::{
    ensure_same_user, platform, Canceller, Connection, ErrorKind, Result, MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
};
use listener::{Listener, Peer};
use std::io::{Read, Write};
use std::path::Path;
use std::thread;
use std::time::{Duration, Instant};

const SHORT: Duration = Duration::from_millis(200);
const LONG: Duration = Duration::from_secs(20);
const PROMPT: Duration = Duration::from_secs(10);

fn pair() -> (Listener, Connection, Peer) {
    let listener = Listener::new();
    let (client, peer) = join(&listener);
    (listener, client, peer)
}

fn join(listener: &Listener) -> (Connection, Peer) {
    thread::scope(|scope| {
        let peer = scope.spawn(|| listener.accept());
        let client = Connection::connect(listener.endpoint(), LONG).unwrap();
        (client, peer.join().unwrap())
    })
}

fn kind<T>(result: Result<T>) -> ErrorKind {
    result.err().expect("the call must fail").kind
}

fn receive_line(peer: &mut Peer) -> Vec<u8> {
    let mut line = Vec::new();
    let mut byte = [0];
    loop {
        peer.read_exact(&mut byte).unwrap();
        if byte[0] == b'\n' {
            return line;
        }
        line.push(byte[0]);
    }
}

fn assert_round_trip(client: &Connection, peer: &mut Peer) {
    client.write_line(b"ping", LONG).unwrap();
    assert_eq!(receive_line(peer), b"ping");
    peer.write_all(b"pong\n").unwrap();
    assert_eq!(client.read_line(LONG).unwrap(), b"pong");
}

fn assert_woken(client: &Connection, operation: impl FnOnce() -> ErrorKind) {
    let started = Instant::now();
    thread::scope(|scope| {
        scope.spawn(|| {
            thread::sleep(SHORT);
            client.cancel();
        });
        assert_eq!(operation(), ErrorKind::Cancelled);
    });
    assert!(started.elapsed() < PROMPT);
}

#[test]
fn long_and_split_lines_arrive_whole() {
    let (_listener, client, mut peer) = pair();
    let long = vec![b'x'; 200 * 1024];
    thread::scope(|scope| {
        scope.spawn(|| {
            assert_eq!(receive_line(&mut peer), long);
            peer.write_all(&long).unwrap();
            peer.write_all(b"\nfir").unwrap();
            thread::sleep(SHORT);
            peer.write_all(b"st\nsecond\n").unwrap();
        });
        client.write_line(&long, LONG).unwrap();
        assert_eq!(client.read_line(LONG).unwrap(), long);
        assert_eq!(client.read_line(LONG).unwrap(), b"first");
        assert_eq!(client.read_line(LONG).unwrap(), b"second");
    });
}

#[test]
fn another_user_is_refused_before_any_byte() {
    let mut other = platform::own_identity().unwrap();
    listener::alter(&mut other);
    let listener = Listener::new();
    thread::scope(|scope| {
        let received = scope.spawn(|| {
            let mut bytes = Vec::new();
            listener.accept().read_to_end(&mut bytes).unwrap();
            bytes
        });
        let canceller = Canceller::new().unwrap();
        let refused = Connection::connect_as(listener.endpoint(), LONG, &canceller, &other);
        assert_eq!(kind(refused), ErrorKind::NotSameUser);
        assert!(received.join().unwrap().is_empty());
    });
    let (_listener, client, mut peer) = pair();
    assert_round_trip(&client, &mut peer);
}

#[test]
fn an_unreadable_identity_is_refused() {
    let own = platform::own_identity().unwrap();
    let unreadable = platform::peer_identity(listener::NO_HANDLE);
    let refused = ensure_same_user(unreadable, &own);
    assert_eq!(kind(refused), ErrorKind::IdentityUnreadable);
    let (_listener, client, _peer) = pair();
    ensure_same_user(client.inner.stream.peer_identity(), &own).unwrap();
}

#[cfg(windows)]
#[test]
fn an_administrators_pipe_is_refused_under_its_own_error() {
    let own = platform::own_identity().unwrap();
    let administrators = vec![1, 2, 0, 0, 0, 0, 0, 5, 32, 0, 0, 0, 0x20, 2, 0, 0];
    let refused = ensure_same_user(Ok(administrators), &own);
    assert_eq!(kind(refused), ErrorKind::OwnedByAdministrators);
    let mut other = own.clone();
    listener::alter(&mut other);
    let refused = ensure_same_user(Ok(other), &own);
    assert_eq!(kind(refused), ErrorKind::NotSameUser);
    let (_listener, client, mut peer) = pair();
    assert_round_trip(&client, &mut peer);
}

#[test]
fn a_line_that_is_too_long_to_read_ends_the_connection() {
    let mut line = vec![b'x'; MAX_RESPONSE_BYTES];
    let (_listener, client, mut peer) = pair();
    thread::scope(|scope| {
        let received = scope.spawn(|| client.read_line(LONG).unwrap());
        peer.write_all(&line).unwrap();
        peer.write_all(b"\n").unwrap();
        assert!(received.join().unwrap() == line);
    });
    line.push(b'x');
    thread::scope(|scope| {
        let refused = scope.spawn(|| kind(client.read_line(LONG)));
        peer.write_all(&line).unwrap();
        assert_eq!(refused.join().unwrap(), ErrorKind::InvalidInput);
    });
    assert_eq!(kind(client.read_line(LONG)), ErrorKind::Cancelled);
    assert_eq!(kind(client.write_line(b"next", LONG)), ErrorKind::Cancelled);
}

#[test]
fn a_read_timeout_keeps_the_connection_and_its_bytes() {
    let (_listener, client, mut peer) = pair();
    peer.write_all(b"ha").unwrap();
    assert_eq!(kind(client.read_line(SHORT)), ErrorKind::Timeout);
    peer.write_all(b"lf\n").unwrap();
    assert_eq!(client.read_line(LONG).unwrap(), b"half");
    assert_round_trip(&client, &mut peer);
}

#[test]
fn a_write_timeout_ends_the_connection() {
    let (_listener, client, _peer) = pair();
    let unread = vec![b'x'; MAX_REQUEST_BYTES];
    assert_eq!(kind(client.write_line(&unread, SHORT)), ErrorKind::Timeout);
    assert_eq!(kind(client.write_line(b"next", LONG)), ErrorKind::Cancelled);
}

#[test]
fn another_thread_cancels_a_read_and_a_write() {
    let (_listener, client, _peer) = pair();
    assert_woken(&client, || kind(client.read_line(LONG)));
    let (_listener, client, _peer) = pair();
    let unread = vec![b'x'; MAX_REQUEST_BYTES];
    assert_woken(&client, || kind(client.write_line(&unread, LONG)));
}

#[test]
fn a_full_queue_fails_in_time_and_recovers() {
    let mut listener = Listener::new();
    let mut held = Vec::new();
    let started = Instant::now();
    let refused = loop {
        match Connection::connect(listener.endpoint(), SHORT) {
            Ok(client) => held.push(client),
            Err(error) => break error.kind,
        }
        assert!(held.len() < 16, "the queue never filled");
    };
    assert!(started.elapsed() < PROMPT);
    assert!(!held.is_empty());
    if cfg!(target_os = "macos") {
        assert_eq!(refused, ErrorKind::Unreachable);
    } else {
        assert_eq!(refused, ErrorKind::Busy);
        assert_connect_is_cancellable(listener.endpoint());
    }
    listener.release(held);
    let (client, mut peer) = join(&listener);
    assert_round_trip(&client, &mut peer);
}

fn assert_connect_is_cancellable(full: &Path) {
    let canceller = Canceller::new().unwrap();
    let started = Instant::now();
    thread::scope(|scope| {
        scope.spawn(|| {
            thread::sleep(SHORT);
            canceller.cancel();
        });
        let cancelled = Connection::connect_cancellable(full, LONG, &canceller);
        assert_eq!(kind(cancelled), ErrorKind::Cancelled);
    });
    assert!(started.elapsed() < PROMPT);
}

#[test]
fn a_departed_peer_is_closed_and_an_absent_one_unreachable() {
    let (listener, client, mut peer) = pair();
    peer.write_all(b"half").unwrap();
    drop(peer);
    assert_eq!(kind(client.read_line(LONG)), ErrorKind::Closed);
    assert_eq!(kind(client.write_line(b"late", LONG)), ErrorKind::Closed);
    let absent = listener.endpoint().with_extension("absent");
    let refused = Connection::connect(&absent, LONG);
    assert_eq!(kind(refused), ErrorKind::Unreachable);
}

#[test]
fn an_invalid_line_is_refused_without_sending() {
    let (_listener, client, mut peer) = pair();
    let longest = vec![b'x'; MAX_REQUEST_BYTES];
    for line in [&b"two\nlines"[..], &[&longest[..], b"x"].concat()] {
        let refused = client.write_line(line, LONG);
        assert_eq!(kind(refused), ErrorKind::InvalidInput);
    }
    drop(client);
    let mut received = Vec::new();
    peer.read_to_end(&mut received).unwrap();
    assert!(received.is_empty());

    let (_listener, client, mut peer) = pair();
    thread::scope(|scope| {
        scope.spawn(|| client.write_line(&longest, LONG).unwrap());
        received.resize(MAX_REQUEST_BYTES + 1, 0);
        peer.read_exact(&mut received).unwrap();
    });
    assert_eq!(received.pop(), Some(b'\n'));
    assert!(received == longest);
}

#[cfg(windows)]
#[test]
fn only_the_daemon_endpoint_document_names_a_pipe() {
    let nonce = "0123456789abcdef0123456789abcdef";
    let hint = listener::hint(nonce);
    let name = format!(r"\\.\pipe\mobe-{nonce}");
    assert_eq!(platform::pipe_name(&hint), Some(name));
    for foreign in [
        hint.replace(r"\\\\.\\", r"\\\\server\\"),
        hint.replace("abcdef", "ABCDEF"),
        hint.replace("mobe-0", "mobe-"),
        format!("{hint}\n"),
    ] {
        assert_eq!(platform::pipe_name(&foreign), None, "{foreign}");
    }
}
