//! Hosted-runner probe of the real launch-time update. It is compiled only in
//! test builds and ignored by default, so none of it is ever part of an
//! application binary. Every step goes to the real macOS tools through
//! `System`: metadata, the process check, `ditto`, `codesign --verify --deep
//! --strict`, the exchange and `open`. Only the signing identity decision
//! (Team ID and Gatekeeper) is a stand-in. The stand-in accepts one bundle
//! only: a copy beside the target whose three version keys equal the accepted
//! build exactly. Every other bundle goes through the real identity check and
//! is refused, because an ad hoc signature carries no Team ID. The real
//! identity check also runs on the accepted copy, only to measure how long
//! Gatekeeper takes to refuse it; its outcome changes nothing there.
//! Reading the bundle's version before the identity decision is the one
//! ordering difference from the product path, which reads it afterwards.
//! All inputs arrive through U3_PROBE_* variables, so a mistaken run has no
//! path to act on. A U3_PROBE_PAUSE_* variable parks the driver at a named
//! point, so the runner script can kill it there with SIGKILL and observe
//! what the update left. COPY parks before `ditto` starts, VERIFY after the
//! copy is accepted, BEFORE_SWAP after the record is written and after the
//! last process check, AFTER_SWAP with the bundles exchanged and before
//! `open`.

use super::{apply, state, system::System, Operations, Outcome, Paths, Reason};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

struct Probe {
    real: System,
    accepted: super::Build,
}

impl Probe {
    fn pause(&self, name: &'static str) {
        if std::env::var_os(format!("U3_PROBE_PAUSE_{name}")).is_some() {
            println!("U3_PROBE_PAUSED {name}");
            loop {
                std::thread::sleep(Duration::from_millis(200));
            }
        }
    }

    fn touches_target(&self, path: &Path) -> bool {
        Some(path) == self_target().as_deref()
    }

    fn is_probe_copy(&self, copy: &Path, build: &super::Build) -> bool {
        let beside_target = copy.parent()
            == self_target().as_deref().and_then(|path| path.parent())
            && copy
                .file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.starts_with(".mobe.app.new."));
        beside_target && *build == self.accepted
    }
}

fn self_target() -> Option<PathBuf> {
    std::env::var_os("U3_PROBE_TARGET")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
}

fn timed<T>(label: &str, run: impl FnOnce() -> T) -> T {
    let started = Instant::now();
    let value = run();
    println!(
        "U3_PROBE_SECONDS {label} {:.2}",
        started.elapsed().as_secs_f64()
    );
    value
}

impl Operations for Probe {
    fn metadata(&self, app: &Path, deadline: Instant) -> Result<super::Build, Reason> {
        self.real.metadata(app, deadline)
    }

    fn other_running(&self, target: &Path, deadline: Instant) -> Result<bool, Reason> {
        self.real.other_running(target, deadline)
    }

    fn copy(&self, source: &Path, dest: &Path, deadline: Instant) -> Result<(), Reason> {
        self.pause("COPY");
        timed("copy", || self.real.copy(source, dest, deadline))
    }

    fn verified_build(&self, copy: &Path, deadline: Instant) -> Result<super::Build, Reason> {
        timed("codesign", || self.real.signature_valid(copy, deadline))?;
        let build = self.real.metadata(copy, deadline)?;
        if self.is_probe_copy(copy, &build) {
            let refusal = timed("gatekeeper", || self.real.identity_accepted(copy, deadline));
            println!(
                "U3_PROBE_IDENTITY real-check {refusal:?}; stand-in accepted the probe bundle"
            );
        } else {
            self.real.identity_accepted(copy, deadline)?;
        }
        self.pause("VERIFY");
        Ok(build)
    }

    fn exchange(&self, a: &Path, b: &Path) -> std::io::Result<bool> {
        if self.touches_target(a) || self.touches_target(b) {
            self.pause("BEFORE_SWAP");
        }
        let result = self.real.exchange(a, b);
        if self.touches_target(a) || self.touches_target(b) {
            self.pause("AFTER_SWAP");
        }
        result
    }

    fn move_to(&self, from: &Path, to: &Path) -> std::io::Result<()> {
        self.real.move_to(from, to)
    }

    fn open(&self, target: &Path, deadline: Instant) -> Result<(), Reason> {
        timed("open", || self.real.open(target, deadline))
    }
}

#[test]
#[ignore]
fn hosted_runner_swaps_a_real_bundle() {
    let value = |key: &str| {
        std::env::var(key)
            .ok()
            .filter(|value| !value.is_empty())
            .unwrap_or_else(|| panic!("missing {key}"))
    };
    let paths = Paths {
        staging: PathBuf::from(value("U3_PROBE_STAGING")),
        target: PathBuf::from(value("U3_PROBE_TARGET")),
        receipt: PathBuf::from(value("U3_PROBE_RECEIPT")),
        log: PathBuf::from(value("U3_PROBE_LOG")),
    };
    let probe = Probe {
        real: System,
        accepted: super::Build {
            version: value("U3_PROBE_VERSION"),
            source_commit: value("U3_PROBE_COMMIT"),
            track: value("U3_PROBE_TRACK"),
        },
    };
    let started = Instant::now();
    let outcome = apply(&paths, &probe);
    let name = match outcome {
        Outcome::Continue(None) => "CONTINUE",
        Outcome::Continue(Some(_)) => "CONTINUE_CLEANUP",
        Outcome::Relaunched => "RELAUNCHED",
    };
    println!(
        "U3_PROBE_OUTCOME {name} after {:.2} s",
        started.elapsed().as_secs_f64()
    );
    println!(
        "U3_PROBE_LAST_RESULT {}",
        std::fs::read_to_string(paths.staging.join("last-result.json"))
            .unwrap_or_default()
            .trim()
    );
    let lock = paths.target.with_file_name(".mobe.app.install-lock");
    println!(
        "U3_PROBE_LOCK {}",
        if state::is_dir(&lock) {
            "PRESENT"
        } else {
            "ABSENT"
        }
    );
}
