//! When the shell starts `mobe gui` again without being asked (#1683).
//!
//! Decisions (coordinator ruling, 2026-12-21; `d-shell-relaunch`):
//! - A host that exits while the app is open is relaunched once automatically.
//!   A second exit within `AUTOMATIC_INTERVAL` of that relaunch is not, so a
//!   host that keeps crashing ends on the status page and never loops.
//! - A click is always honoured. It is not recorded here, so it neither opens
//!   nor extends the interval: an exit soon after a click also ends on the page.
//! - A code shown to the user is the launcher's own when it has the public form;
//!   anything else is replaced, so launcher text never reaches the page.

use std::time::{Duration, Instant};

pub const AUTOMATIC_INTERVAL: Duration = Duration::from_secs(5 * 60);
const MAX_CODE_CHARS: usize = 64;

#[derive(Default)]
pub struct AutomaticRelaunch {
    last: Option<Instant>,
}

impl AutomaticRelaunch {
    pub fn take(&mut self, now: Instant) -> bool {
        let allowed = self
            .last
            .is_none_or(|last| now.saturating_duration_since(last) >= AUTOMATIC_INTERVAL);
        if allowed {
            self.last = Some(now);
        }
        allowed
    }
}

pub fn public_code(code: Option<&str>, fallback: &str) -> String {
    code.filter(|code| {
        code.len() <= MAX_CODE_CHARS
            && code.starts_with(|first: char| first.is_ascii_uppercase())
            && code
                .bytes()
                .all(|byte| byte.is_ascii_uppercase() || byte.is_ascii_digit() || byte == b'_')
    })
    .unwrap_or(fallback)
    .to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_automatic_relaunch_per_interval() {
        let start = Instant::now();
        let mut relaunch = AutomaticRelaunch::default();
        assert!(relaunch.take(start));
        assert!(!relaunch.take(start));
        assert!(!relaunch.take(start + AUTOMATIC_INTERVAL - Duration::from_millis(1)));
        assert!(relaunch.take(start + AUTOMATIC_INTERVAL));
        assert!(!relaunch.take(start + AUTOMATIC_INTERVAL + Duration::from_secs(1)));
    }

    #[test]
    fn only_codes_in_the_public_form_are_shown() {
        assert_eq!(
            public_code(Some("DAEMON_UNAVAILABLE"), "X"),
            "DAEMON_UNAVAILABLE"
        );
        for private in [
            "",
            "private",
            "A B",
            "_A",
            "9A",
            "GRANT=abc",
            &"A".repeat(65),
        ] {
            assert_eq!(
                public_code(Some(private), "GUI_SESSION_ENDED"),
                "GUI_SESSION_ENDED"
            );
        }
        assert_eq!(
            public_code(None, "GUI_SESSION_FAILED"),
            "GUI_SESSION_FAILED"
        );
    }
}
