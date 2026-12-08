//! Independently linked real-ABI smoke. Configuration arrives from the isolated
//! Go integration helper; output contains only a fixed marker and typed errors.

use mobe_tailcat_mobile::{Config, Connection, Error, ReadOutcome, Stream};
use std::env;
use std::sync::OnceLock;
use std::time::{Duration, Instant};

fn stage(name: &str) {
    static START: OnceLock<Instant> = OnceLock::new();
    eprintln!(
        "WP5_STAGE {name} elapsed_ms={}",
        START.get_or_init(Instant::now).elapsed().as_millis()
    );
}

fn read_exact(stream: &Stream, expected: &[u8]) -> Result<(), Error> {
    let mut received = vec![0; expected.len()];
    let mut offset = 0;
    while offset < received.len() {
        match stream.read(&mut received[offset..], Duration::from_secs(5))? {
            ReadOutcome::Bytes(0) => return Err(Error::Transport),
            ReadOutcome::Bytes(count) => offset += count,
            ReadOutcome::Eof => return Err(Error::Transport),
        }
    }
    if received == expected {
        Ok(())
    } else {
        Err(Error::Transport)
    }
}

fn exchange(connection: &Connection, port: u16, record_dial: bool) -> Result<(), Error> {
    stage("dial");
    let stream = connection.dial(port, Duration::from_secs(5))?;
    if record_dial {
        connection.diagnostic_record_for_smoke("dial")?;
    }
    stage("write");
    if stream.write(b"w", Duration::from_secs(5))? != 1 {
        return Err(Error::Transport);
    }
    stage("acknowledgement");
    read_exact(&stream, b"a")?;
    stage("close_write");
    stream.close_write()?;
    stage("response");
    read_exact(&stream, b"r")?;
    let mut trailing = [0; 1];
    if stream.read(&mut trailing, Duration::from_secs(5))? != ReadOutcome::Eof {
        return Err(Error::Transport);
    }
    stream.close()?;
    stream.close()
}

fn run() -> Result<(), Error> {
    let address = env::var("WP5_SMOKE_ADDRESS").map_err(|_| Error::InvalidArgument)?;
    let private = env::var("WP5_SMOKE_PRIVATE").map_err(|_| Error::InvalidArgument)?;
    let expected = env::var("WP5_SMOKE_EXPECTED").map_err(|_| Error::InvalidArgument)?;
    let port = env::var("WP5_SMOKE_PORT")
        .map_err(|_| Error::InvalidArgument)?
        .parse::<u16>()
        .map_err(|_| Error::InvalidArgument)?;
    let force_derp = env::var("WP5_SMOKE_FORCE_DERP").map_or(true, |value| value != "0");
    eprintln!("WP5_MODE force_derp={force_derp}");
    let config = Config {
        address: &address,
        client_private: &private,
        expected_server_public: &expected,
        force_derp,
        timeout: Duration::from_secs(10),
    };
    stage("wrong_key");
    let wrong_key = Connection::open(Config {
        expected_server_public: "nodekey:invalid",
        ..config
    });
    if wrong_key.err() != Some(Error::KeyMismatch) {
        return Err(Error::Transport);
    }
    stage("open_first");
    let first = Connection::open(config)?;
    if first.server_public() != expected {
        return Err(Error::KeyMismatch);
    }
    first.verify_huge_capacity_for_smoke()?;
    first.verify_diagnostic_ping_for_smoke()?;
    first.diagnostic_record_for_smoke("open")?;
    stage("exchange_first");
    exchange(&first, port, true)?;
    stage("close_first");
    first.diagnostic_record_for_smoke("close_before")?;
    let (first_close, second_close) = std::thread::scope(|scope| {
        let first_close = scope.spawn(|| first.close());
        let second_close = scope.spawn(|| first.close());
        (first_close.join(), second_close.join())
    });
    for result in [first_close, second_close] {
        if !matches!(result, Ok(Ok(()))) {
            return Err(Error::Transport);
        }
    }
    first.diagnostic_record_for_smoke("close_after")?;
    if first.dial(port, Duration::from_secs(1)).err() != Some(Error::Closed) {
        return Err(Error::Transport);
    }
    drop(first);
    stage("open_second");
    let second = Connection::open(config)?;
    stage("exchange_second");
    exchange(&second, port, false)?;
    stage("stale_stream");
    let stale = second.dial(port, Duration::from_secs(5))?;
    second.close()?;
    let (stale_close, repeated_close) = std::thread::scope(|scope| {
        let stale_close = scope.spawn(|| stale.close());
        let repeated_close = scope.spawn(|| stale.close());
        (stale_close.join(), repeated_close.join())
    });
    for result in [stale_close, repeated_close] {
        if !matches!(result, Ok(Ok(()))) {
            return Err(Error::Transport);
        }
    }
    let mut byte = [0; 1];
    if stale.read(&mut byte, Duration::from_secs(1)) != Err(Error::Closed) {
        return Err(Error::Transport);
    }
    println!("WP5_RUST_ABI_PASS");
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("WP5_RUST_ABI_FAIL {error:?}");
        std::process::exit(1);
    }
}
