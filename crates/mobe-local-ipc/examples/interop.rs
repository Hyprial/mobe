//! Sends one line longer than a pipe buffer to the endpoint in the first
//! argument and requires the same line back. `interop.py` is the other side.

use mobe_local_ipc::Connection;
use std::path::Path;
use std::time::Duration;

fn main() {
    let endpoint = std::env::args_os().nth(1).expect("usage: interop ENDPOINT");
    let timeout = Duration::from_secs(20);
    let line = format!(r#"{{"id":"interop","padding":"{}"}}"#, "x".repeat(200_000));
    let client = Connection::connect(Path::new(&endpoint), timeout).expect("connect");
    client.write_line(line.as_bytes(), timeout).expect("write");
    let reply = client.read_line(timeout).expect("read");
    assert_eq!(reply, line.as_bytes(), "the echoed line differs");
}
