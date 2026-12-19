//! Main-frame and new-window decisions for the shell's single webview.
//!
//! Decisions (shell-6.md §B.3 step 6, §D.3 6b-3):
//! - The main frame may show the record's origin (scheme `http`, the same host
//!   literal and port, no userinfo) and the bundled status page. The status page
//!   is matched by scheme, host, port and path; its fragment carries the state
//!   (`#starting`, `#error=…`) and is ignored, a query is refused.
//! - Before the record is known only the status page is allowed.
//! - A new-window request for an `http(s)` URL of another origin goes to the
//!   system browser; everything else is denied.
//! - The status page's error text is form-encoded into the fragment, capped,
//!   and any `grant=` value in it is replaced, so a grant can never reach it.
//! - Page-to-shell requests (#1301) travel as a main-frame navigation to the
//!   reserved host `http://mobe-shell.invalid/` that `on_navigation` always
//!   refuses: `/open?url=` hands a clicked external link to the system browser
//!   and `/authorize?id=&url=` opens the login authorization page. An `http`
//!   navigation reaches the navigation policy on WKWebView, WebView2 and
//!   WebKitGTK alike, so one channel serves every desktop platform without a
//!   Tauri IPC command or capability. `.invalid` never resolves (RFC 2606), so a
//!   request that escaped the policy could not load anything.
//! - An authorization target is `https` without userinfo on `hyprial.ai` or
//!   one of its subdomains at the default port, or on the exact origin of the
//!   `https` issuer in the selected home's `profile.json` (the file the daemon
//!   resolves its issuer from; staging and custom issuers). Everything else is
//!   refused before the system browser is asked.
//! - The authorization answer is the page-facing acknowledgement: opened, or a
//!   public code with whether a retry can help. No URL or opener message is in it.

use std::path::Path;
use url::form_urlencoded;
use url::Url;

pub const SHELL_CHANNEL: &str = "http://mobe-shell.invalid/";
const AUTHORIZATION_DOMAIN: &str = "hyprial.ai";
const PROFILE_FILE: &str = "profile.json";
const MAX_REQUEST_ID_DIGITS: usize = 9;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ShellRequest {
    Link(Url),
    Authorize { id: u32, target: Url },
}

const MAX_STATUS_ERROR_CHARS: usize = 1000;

pub fn same_origin(left: &Url, right: &Url) -> bool {
    left.scheme() == right.scheme()
        && left.host_str() == right.host_str()
        && left.port_or_known_default() == right.port_or_known_default()
}

pub fn is_status_page(candidate: &Url, status_page: &Url) -> bool {
    same_origin(candidate, status_page)
        && candidate.path() == status_page.path()
        && candidate.query().is_none()
        && candidate.username().is_empty()
        && candidate.password().is_none()
}

pub fn allowed_main_frame(candidate: &Url, origin: Option<&Url>, status_page: &Url) -> bool {
    if is_status_page(candidate, status_page) {
        return true;
    }
    origin.is_some_and(|origin| {
        candidate.scheme() == "http"
            && same_origin(candidate, origin)
            && candidate.username().is_empty()
            && candidate.password().is_none()
    })
}

pub fn external_target(candidate: &Url, origin: Option<&Url>) -> Option<Url> {
    if !matches!(candidate.scheme(), "http" | "https") {
        return None;
    }
    if origin.is_some_and(|origin| same_origin(candidate, origin)) {
        return None;
    }
    Some(candidate.clone())
}

pub fn shell_request(request: &Url) -> Option<ShellRequest> {
    let channel = Url::parse(SHELL_CHANNEL).expect("static shell channel URL");
    if !same_origin(request, &channel)
        || !request.username().is_empty()
        || request.password().is_some()
        || request.fragment().is_some()
    {
        return None;
    }
    let pairs: Vec<(String, String)> = request.query_pairs().into_owned().collect();
    match (request.path(), pairs.as_slice()) {
        ("/open", [(key, value)]) if key == "url" => Some(ShellRequest::Link(plain_url(value)?)),
        ("/authorize", [(id_key, id), (url_key, value)]) if id_key == "id" && url_key == "url" => {
            if id.is_empty()
                || id.len() > MAX_REQUEST_ID_DIGITS
                || !id.bytes().all(|byte| byte.is_ascii_digit())
            {
                return None;
            }
            Some(ShellRequest::Authorize {
                id: id.parse().ok()?,
                target: plain_url(value)?,
            })
        }
        _ => None,
    }
}

fn plain_url(value: &str) -> Option<Url> {
    let target = Url::parse(value).ok()?;
    (target.username().is_empty() && target.password().is_none()).then_some(target)
}

pub fn authorization_target(candidate: &Url, issuer: Option<&Url>) -> Option<Url> {
    if candidate.scheme() != "https"
        || !candidate.username().is_empty()
        || candidate.password().is_some()
    {
        return None;
    }
    let host = candidate.host_str()?;
    let domain = candidate.port().is_none()
        && (host == AUTHORIZATION_DOMAIN
            || host
                .strip_suffix(AUTHORIZATION_DOMAIN)
                .and_then(|prefix| prefix.strip_suffix('.'))
                .is_some_and(|label| !label.is_empty()));
    let issued = issuer.is_some_and(|issuer| {
        issuer.scheme() == "https"
            && issuer.username().is_empty()
            && issuer.password().is_none()
            && same_origin(candidate, issuer)
    });
    (domain || issued).then(|| candidate.clone())
}

pub fn profile_issuer(home: &Path) -> Option<Url> {
    let text = std::fs::read_to_string(home.join(PROFILE_FILE)).ok()?;
    let value: serde_json::Value = serde_json::from_str(&text).ok()?;
    let issuer = Url::parse(value.get("issuer")?.as_str()?).ok()?;
    (issuer.scheme() == "https" && issuer.username().is_empty() && issuer.password().is_none())
        .then_some(issuer)
}

pub fn authorization_answer(target: Option<&Url>, opened: bool) -> &'static str {
    match (target, opened) {
        (None, _) => {
            r#"{"ok":false,"opened":false,"code":"AUTHORIZATION_URL_REFUSED","retryable":false}"#
        }
        (Some(_), true) => r#"{"ok":true,"opened":true}"#,
        (Some(_), false) => {
            r#"{"ok":false,"opened":false,"code":"SYSTEM_BROWSER_UNAVAILABLE","retryable":true}"#
        }
    }
}

pub fn status_page_url(status_page: &Url, error: Option<&str>) -> Url {
    let mut url = status_page.clone();
    url.set_query(None);
    match error {
        None => url.set_fragment(Some("starting")),
        Some(message) => {
            let fragment = form_urlencoded::Serializer::new(String::new())
                .append_pair("error", &redact(message))
                .finish();
            url.set_fragment(Some(&fragment));
        }
    }
    url
}

fn redact(message: &str) -> String {
    let mut output = String::with_capacity(message.len().min(MAX_STATUS_ERROR_CHARS));
    let mut rest = message;
    while let Some(index) = rest.find("grant=") {
        output.push_str(&rest[..index]);
        output.push_str("grant=<redacted>");
        let tail = &rest[index + "grant=".len()..];
        let end = tail
            .find(|value: char| value.is_whitespace() || value == '"' || value == '\'')
            .unwrap_or(tail.len());
        rest = &tail[end..];
    }
    output.push_str(rest);
    output.chars().take(MAX_STATUS_ERROR_CHARS).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn url(value: &str) -> Url {
        Url::parse(value).unwrap()
    }

    fn status() -> Url {
        url("tauri://localhost/index.html")
    }

    #[test]
    fn status_page_is_allowed_with_any_state_fragment() {
        let origin = url("http://127.0.0.1:41234");
        for value in [
            "tauri://localhost/index.html",
            "tauri://localhost/index.html#starting",
            "tauri://localhost/index.html#error=launcher%20failed",
            "tauri://localhost/index.html#error=x&code=GUI_RUNTIME_BUSY",
        ] {
            assert!(allowed_main_frame(&url(value), None, &status()), "{value}");
            assert!(
                allowed_main_frame(&url(value), Some(&origin), &status()),
                "{value}"
            );
        }
    }

    #[test]
    fn other_bundled_pages_and_status_queries_are_refused() {
        for value in [
            "tauri://localhost/other.html",
            "tauri://localhost/index.html?x=1#starting",
            "tauri://evil/index.html",
            "http://tauri.localhost/index.html",
        ] {
            assert!(!allowed_main_frame(&url(value), None, &status()), "{value}");
        }
    }

    #[test]
    fn record_origin_is_exact() {
        let origin = url("http://127.0.0.1:41234");
        assert!(allowed_main_frame(
            &url("http://127.0.0.1:41234/a?b#c"),
            Some(&origin),
            &status()
        ));
        assert!(allowed_main_frame(
            &url("http://127.0.0.1:41234"),
            Some(&origin),
            &status()
        ));
        for value in [
            "http://127.0.0.1:41235/a",
            "https://127.0.0.1:41234/a",
            "http://localhost:41234/a",
            "http://127.0.0.1@evil.example:41234/",
            "http://127.0.0.1:41234@evil.example/",
            "http://user@127.0.0.1:41234/",
            "http://user:pw@127.0.0.1:41234/",
            "http://[::1]:41234/",
            "http://127.0.0.2:41234/",
            "http://example.com/",
            "file:///etc/passwd",
            "about:blank",
            "data:text/html,x",
            "javascript:alert(1)",
        ] {
            assert!(
                !allowed_main_frame(&url(value), Some(&origin), &status()),
                "{value}"
            );
        }
    }

    #[test]
    fn origin_is_not_allowed_before_the_record() {
        assert!(!allowed_main_frame(
            &url("http://127.0.0.1:41234/"),
            None,
            &status()
        ));
    }

    #[test]
    fn ipv6_record_origin_is_exact() {
        let origin = url("http://[::1]:41234");
        assert!(allowed_main_frame(
            &url("http://[::1]:41234/x"),
            Some(&origin),
            &status()
        ));
        assert!(allowed_main_frame(
            &url("http://[0:0:0:0:0:0:0:1]:41234/x"),
            Some(&origin),
            &status()
        ));
        for value in [
            "http://[::1]:41235/x",
            "http://127.0.0.1:41234/x",
            "http://localhost:41234/x",
            "http://[::2]:41234/x",
        ] {
            assert!(
                !allowed_main_frame(&url(value), Some(&origin), &status()),
                "{value}"
            );
        }
    }

    #[test]
    fn redirect_targets_are_judged_like_any_main_frame_url() {
        let origin = url("http://127.0.0.1:41234");
        assert!(!allowed_main_frame(
            &url("https://login.example/authorize?redirect_uri=http://127.0.0.1:41234/"),
            Some(&origin),
            &status()
        ));
        assert!(allowed_main_frame(
            &url("http://127.0.0.1:41234/after-login"),
            Some(&origin),
            &status()
        ));
    }

    #[test]
    fn external_http_targets_are_returned() {
        let origin = url("http://127.0.0.1:41234");
        assert_eq!(
            external_target(&url("https://example.com/a"), Some(&origin))
                .unwrap()
                .as_str(),
            "https://example.com/a"
        );
        assert!(external_target(&url("http://localhost:41234/a"), Some(&origin)).is_some());
        for value in [
            "about:blank",
            "file:///tmp/a",
            "javascript:alert(1)",
            "data:text/plain,x",
            "tauri://localhost/a",
            "http://127.0.0.1:41234/a",
        ] {
            assert!(
                external_target(&url(value), Some(&origin)).is_none(),
                "{value}"
            );
        }
        assert!(external_target(&url("https://example.com/a"), None).is_some());
    }

    fn channel(path: &str, pairs: &[(&str, &str)]) -> Url {
        let mut request = url(SHELL_CHANNEL).join(path).unwrap();
        for (key, value) in pairs {
            request.query_pairs_mut().append_pair(key, value);
        }
        request
    }

    #[test]
    fn channel_link_request_carries_the_exact_target_and_is_never_a_main_frame() {
        let origin = url("http://127.0.0.1:41234/");
        let target = "https://verify.example/device?code=a%2Bb&next=%2F#confirm";
        let request = channel("open", &[("url", target)]);
        assert_eq!(
            shell_request(&request),
            Some(ShellRequest::Link(url(target)))
        );
        assert!(!allowed_main_frame(&request, Some(&origin), &status()));
        assert!(!allowed_main_frame(&request, None, &status()));
        assert_eq!(shell_request(&url(target)), None);
    }

    #[test]
    fn channel_requests_refuse_ambiguous_or_foreign_shapes() {
        let target = "https://auth.hyprial.ai/device";
        for request in [
            channel(
                "open",
                &[("url", target), ("url", "https://other.example/")],
            ),
            channel("open", &[("href", target)]),
            channel("open", &[("url", "https://user@verify.example/")]),
            channel("other", &[("url", target)]),
            channel("authorize", &[("url", target)]),
            channel("authorize", &[("id", ""), ("url", target)]),
            channel("authorize", &[("id", "-1"), ("url", target)]),
            channel("authorize", &[("id", "1234567890"), ("url", target)]),
            channel("authorize", &[("url", target), ("id", "1")]),
            channel("authorize", &[("id", "1"), ("url", target), ("x", "1")]),
            url("https://mobe-shell.invalid/open?url=https%3A%2F%2Fauth.hyprial.ai%2F"),
            url("http://mobe-shell.invalid:8080/open?url=https%3A%2F%2Fauth.hyprial.ai%2F"),
            url("http://user@mobe-shell.invalid/open?url=https%3A%2F%2Fauth.hyprial.ai%2F"),
            url("http://mobe-shell.invalid/open?url=https%3A%2F%2Fauth.hyprial.ai%2F#x"),
            url("mobe-external://open/?url=https%3A%2F%2Fauth.hyprial.ai%2F"),
        ] {
            assert_eq!(shell_request(&request), None, "{request}");
        }
        assert_eq!(
            shell_request(&channel("authorize", &[("id", "7"), ("url", target)])),
            Some(ShellRequest::Authorize {
                id: 7,
                target: url(target)
            })
        );
    }

    #[test]
    fn authorization_targets_are_https_on_hyprial_ai_or_the_profile_issuer() {
        for value in [
            "https://hyprial.ai/device",
            "https://auth.hyprial.ai/device?user_code=ABCD",
            "https://auth-staging.hyprial.ai/device",
            "https://a.b.hyprial.ai/",
        ] {
            assert_eq!(
                authorization_target(&url(value), None),
                Some(url(value)),
                "{value}"
            );
        }
        for value in [
            "http://auth.hyprial.ai/device",
            "https://auth.hyprial.ai:8443/device",
            "https://user@auth.hyprial.ai/device",
            "https://evilhyprial.ai/device",
            "https://hyprial.ai.evil.example/device",
            "https://verify.example/device",
            "javascript:alert(1)",
            "about:blank",
        ] {
            assert!(authorization_target(&url(value), None).is_none(), "{value}");
        }
        let issuer = url("https://login.test.example:8443/base");
        assert!(authorization_target(
            &url("https://login.test.example:8443/device"),
            Some(&issuer)
        )
        .is_some());
        assert!(
            authorization_target(&url("https://login.test.example/device"), Some(&issuer))
                .is_none()
        );
        let plain = url("http://login.test.example/");
        assert!(
            authorization_target(&url("http://login.test.example/device"), Some(&plain)).is_none()
        );
        assert!(
            authorization_target(&url("https://login.test.example/device"), Some(&plain)).is_none()
        );
    }

    #[test]
    fn profile_issuer_reads_only_an_https_issuer_from_the_home() {
        let home = tempfile::tempdir().unwrap();
        assert_eq!(profile_issuer(home.path()), None);
        let write = |text: &str| std::fs::write(home.path().join("profile.json"), text).unwrap();
        write(
            r#"{"version":2,"org":"mobe","issuer":"https://login.test.example","clientId":"mobe"}"#,
        );
        assert_eq!(
            profile_issuer(home.path()),
            Some(url("https://login.test.example"))
        );
        for text in [
            r#"{"issuer":"http://login.test.example"}"#,
            r#"{"issuer":"https://user@login.test.example"}"#,
            r#"{"issuer":7}"#,
            "not json",
        ] {
            write(text);
            assert_eq!(profile_issuer(home.path()), None, "{text}");
        }
    }

    #[test]
    fn authorization_answers_carry_only_public_codes() {
        let target = url("https://auth.hyprial.ai/device");
        assert_eq!(
            authorization_answer(Some(&target), true),
            r#"{"ok":true,"opened":true}"#
        );
        for (answer, retryable) in [
            (authorization_answer(None, true), false),
            (authorization_answer(Some(&target), false), true),
        ] {
            let value: serde_json::Value = serde_json::from_str(answer).unwrap();
            assert_eq!(value["ok"], false);
            assert_eq!(value["opened"], false);
            assert_eq!(value["retryable"], retryable);
            assert!(value["code"].as_str().unwrap().len() > 3);
            assert!(!answer.contains("hyprial"));
        }
    }

    #[test]
    fn status_page_url_encodes_state_and_never_carries_a_grant() {
        let starting = status_page_url(&status(), None);
        assert_eq!(starting.as_str(), "tauri://localhost/index.html#starting");
        let error = status_page_url(
            &status(),
            Some("launcher failed (X): see http://127.0.0.1:1/#grant=s3cr3t&x and #grant=other"),
        );
        assert!(!error.as_str().contains("s3cr3t"));
        assert!(!error.as_str().contains("other"));
        assert!(allowed_main_frame(&error, None, &status()));
        let fragment = error.fragment().unwrap();
        let decoded: Vec<(String, String)> = form_urlencoded::parse(fragment.as_bytes())
            .into_owned()
            .collect();
        assert_eq!(decoded.len(), 1);
        assert_eq!(decoded[0].0, "error");
        assert!(decoded[0].1.starts_with("launcher failed (X): see"));
        assert!(decoded[0].1.contains("grant=<redacted>"));
        let long = status_page_url(&status(), Some(&"x".repeat(5000)));
        let decoded: Vec<(String, String)> =
            form_urlencoded::parse(long.fragment().unwrap().as_bytes())
                .into_owned()
                .collect();
        assert_eq!(decoded[0].1.chars().count(), 1000);
    }
}
