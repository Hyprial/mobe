//! Part 2 of #2271: the real zenoh session is closed while the transport
//! keeps being used, and the next operation reopens it.
//!
//! No stand-in session and no error text of this file's own: the session is
//! the one `ZenohSessionFactory` opened, it is closed through its own
//! `close` (see `Pair::close_real_session`), and the error printed is what
//! zenoh 1.9.0 returned from the closed session. The path that recognises
//! it is `recovery::data::is_session_closed` (a `TransportError::Native`
//! whose text holds "session closed"), reached from `with_session` and
//! `register_declaration`; it calls `reopen_after`, which runs `run_reopen`
//! once: retire the old session, open a new one, replay every declaration,
//! then report `SessionReopened`.
//!
//! After the reopen the test checks what the issue asks for: the generation
//! is up by exactly one, there was one reopening, each rebuild hook ran
//! once, and every declaration made before the close works again, with a
//! new message in each direction. The pair and its proofs are in
//! `real_support.rs`.
//!
//! Three ways of meeting the closed session: one operation, a declaration,
//! and eight operations at once. All three reopen once.

use std::sync::Mutex;
use std::thread;
use std::time::Instant;

use mobe_transport::SessionState;

use super::real_support::{ANSWER_WAIT, GEN, INBOX, Pair, channel, unique};

const OTHER_INBOX: &str = "mobe/v1/inbox/other/message";
const OTHER_INBOX_ALL: &str = "mobe/v1/inbox/other/*";
const CONCURRENT: usize = 8;

/// A pair that works, with every declaration proved, before any fault.
fn a_pair_that_works() -> Pair {
    let pair = Pair::direct();
    assert_eq!(
        pair.generation(),
        0,
        "a fresh transport reports generation zero"
    );
    assert!(
        pair.every_proof("before the close"),
        "the pair did not work before the close; nothing after it can be judged"
    );
    pair.report("before the close");
    pair
}

/// Close the real session behind the transport and check that it is really
/// closed: zenoh refuses an operation on it, and the text is the one the
/// reopen path recognises. Returns the error text.
fn close_and_prove(pair: &Pair) -> String {
    let (text, closed) = pair.close_real_session();
    assert!(closed, "the real session must report itself closed");
    println!("  error text as the transport sees it: {text:?}");
    assert!(
        text.to_ascii_lowercase().contains("session closed"),
        "the reopen path recognises a native error holding \"session closed\"; zenoh returned {text:?}"
    );
    assert_eq!(
        pair.state(),
        SessionState::Closed,
        "while nothing uses it, the transport reports the session closed"
    );
    text
}

#[test]
fn a_real_session_closed_behind_a_used_transport_is_reopened_once_and_every_declaration_works_again()
 {
    let pair = a_pair_that_works();
    let generation_before = pair.generation();
    close_and_prove(&pair);

    let payload = unique("first-put-after-the-close");
    let started = Instant::now();
    pair.transport
        .put(INBOX, &payload)
        .expect("the first operation after the close reopens the session and succeeds");
    println!(
        "  first put after the close returned Ok after {:?}",
        started.elapsed()
    );
    pair.assert_reopened_once(generation_before, "after the reopen");
    assert!(
        pair.reached_peer(&payload),
        "the message put right after the close reached the peer"
    );

    assert!(
        pair.every_proof("after the reopen"),
        "a declaration did not work after the reopen"
    );
    pair.report("after the reopen");
}

#[test]
fn a_declaration_on_the_closed_real_session_also_reopens_once() {
    let pair = a_pair_that_works();
    let generation_before = pair.generation();
    close_and_prove(&pair);

    let (sink, received) = channel();
    let started = Instant::now();
    let mut registration = pair
        .transport
        .subscribe(OTHER_INBOX_ALL, sink, GEN)
        .expect("a declaration on the closed session reopens it and succeeds");
    println!(
        "  a subscribe on the closed session returned its registration after {:?}",
        started.elapsed()
    );
    pair.assert_reopened_once(generation_before, "after the declaration");

    let payload = unique("declared-after-the-close");
    assert!(
        pair.proof(
            "after the declaration: the subscription declared on the closed session receives",
            |_| {
                pair.peer.put(OTHER_INBOX, &payload).is_ok()
                    && received.payload(&payload, ANSWER_WAIT).is_some()
            }
        ),
        "the subscription declared after the close does not receive"
    );

    assert!(
        pair.every_proof("after the declaration"),
        "a declaration did not work after the reopen"
    );
    registration.close();
    pair.report("after the declaration");
}

#[test]
fn eight_threads_meeting_the_closed_real_session_cause_one_reopening() {
    let pair = a_pair_that_works();
    let generation_before = pair.generation();
    close_and_prove(&pair);

    let payloads: Vec<Vec<u8>> = (0..CONCURRENT).map(|_| unique("concurrent")).collect();
    let results: Mutex<Vec<Result<(), String>>> = Mutex::new(Vec::new());
    thread::scope(|scope| {
        for payload in &payloads {
            let results = &results;
            let transport = &pair.transport;
            scope.spawn(move || {
                let outcome = transport
                    .put(INBOX, payload)
                    .map_err(|error| error.to_string());
                results.lock().unwrap().push(outcome);
            });
        }
    });
    let results = results.into_inner().unwrap();
    let failed: Vec<String> = results
        .iter()
        .filter_map(|result| result.clone().err())
        .collect();
    assert!(failed.is_empty(), "some concurrent puts failed: {failed:?}");
    for payload in &payloads {
        assert!(
            pair.reached_peer(payload),
            "a concurrent put did not reach the peer"
        );
    }
    pair.assert_reopened_once(generation_before, "after the concurrent reopen");
    assert!(
        pair.every_proof("after the concurrent reopen"),
        "a declaration did not work after the reopen"
    );
    pair.report("after the concurrent reopen");
}
