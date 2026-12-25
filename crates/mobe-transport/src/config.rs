use std::fmt::Write as _;
use std::time::{Duration, Instant};

use serde_json::to_string;

use crate::{TransportConfig, TransportError, TransportResult};

pub fn validate_endpoints<I, S>(endpoints: I) -> TransportResult<()>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    for endpoint in endpoints {
        validate_endpoint(endpoint.as_ref())?;
    }
    Ok(())
}

pub fn validate_endpoint(endpoint: &str) -> TransportResult<()> {
    if endpoint.contains('?') || endpoint.contains('#') {
        return invalid_endpoint(endpoint);
    }

    let Some((protocol, address)) = endpoint.split_once('/') else {
        return invalid_endpoint(endpoint);
    };

    match protocol {
        "tcp" => {
            let Some((host, port)) = address.rsplit_once(':') else {
                return invalid_endpoint(endpoint);
            };
            if host.is_empty() || port.is_empty() || !port.bytes().all(|byte| byte.is_ascii_digit())
            {
                return invalid_endpoint(endpoint);
            }
        }
        "unixsock-stream" => {
            #[cfg(unix)]
            if address.starts_with('/') && address.len() > 1 {
                return Ok(());
            }
            return invalid_endpoint(endpoint);
        }
        _ => return invalid_endpoint(endpoint),
    }

    Ok(())
}

impl TransportConfig {
    pub fn validate(&self) -> TransportResult<()> {
        if self.lease_ms == 0 {
            return Err(TransportError::ConfigInvalid(
                "lease_ms must be a positive integer".to_owned(),
            ));
        }
        if self.keep_alive == 0 {
            return Err(TransportError::ConfigInvalid(
                "keep_alive must be a positive integer".to_owned(),
            ));
        }
        if self.connect_retry_initial_ms == 0 {
            return Err(TransportError::ConfigInvalid(
                "connect_retry_initial_ms must be a positive integer".to_owned(),
            ));
        }
        if self.connect_retry_max_ms < self.connect_retry_initial_ms {
            return Err(TransportError::ConfigInvalid(
                "connect_retry_max_ms must be greater than or equal to connect_retry_initial_ms"
                    .to_owned(),
            ));
        }
        if !self.connect_retry_multiplier.is_finite() || self.connect_retry_multiplier < 1.0 {
            return Err(TransportError::ConfigInvalid(
                "connect_retry_multiplier must be a finite number >= 1".to_owned(),
            ));
        }
        self.lock_wait_duration()?;
        if self.query_queue_capacity == 0 {
            return Err(TransportError::ConfigInvalid(
                "query_queue_capacity must be a positive integer".to_owned(),
            ));
        }
        validate_endpoints(self.listen.iter().chain(self.connect.iter()))
    }

    pub(crate) fn lock_wait_duration(&self) -> TransportResult<Duration> {
        Duration::try_from_secs_f64(self.lock_wait_seconds)
            .ok()
            .filter(|duration| Instant::now().checked_add(*duration).is_some())
            .ok_or_else(|| {
                TransportError::ConfigInvalid(
                    "lock_wait_seconds must be a finite, nonnegative timeout".to_owned(),
                )
            })
    }

    pub fn to_json5(&self) -> TransportResult<String> {
        self.validate()?;
        let mode = quote(&self.mode)?;
        let listen = endpoints(&self.listen)?;
        let connect = endpoints(&self.connect)?;
        let multiplier = format_multiplier(self.connect_retry_multiplier);
        let mut json = String::from("{");
        json.push_str("\"mode\":");
        json.push_str(&mode);
        json.push_str(",\"listen\":{\"endpoints\":[");
        json.push_str(&listen);
        json.push_str("]},\"connect\":{\"endpoints\":[");
        json.push_str(&connect);
        json.push_str("],\"exit_on_failure\":false,\"retry\":{\"period_init_ms\":");
        write!(&mut json, "{}", self.connect_retry_initial_ms).unwrap();
        json.push_str(",\"period_max_ms\":");
        write!(&mut json, "{}", self.connect_retry_max_ms).unwrap();
        json.push_str(",\"period_increase_factor\":");
        json.push_str(&multiplier);
        json.push_str("}},\"scouting\":{\"multicast\":{\"enabled\":");
        json.push_str(bool_text(self.multicast_enabled));
        json.push_str("},\"gossip\":{\"enabled\":");
        json.push_str(bool_text(self.gossip_enabled));
        json.push_str("}},\"transport\":{\"link\":{\"tx\":{\"lease\":");
        write!(&mut json, "{}", self.lease_ms).unwrap();
        json.push_str(",\"keep_alive\":");
        write!(&mut json, "{}", self.keep_alive).unwrap();
        json.push_str("}},\"shared_memory\":{\"enabled\":");
        json.push_str(bool_text(self.shared_memory));
        json.push_str("}}}");
        Ok(json)
    }
}

fn invalid_endpoint(endpoint: &str) -> TransportResult<()> {
    Err(TransportError::ConfigInvalid(format!(
        "not a zenoh endpoint: {endpoint:?}"
    )))
}

fn endpoints(endpoints: &[String]) -> TransportResult<String> {
    endpoints
        .iter()
        .map(|endpoint| quote(endpoint))
        .collect::<TransportResult<Vec<_>>>()
        .map(|items| items.join(","))
}

fn quote(value: &str) -> TransportResult<String> {
    to_string(value).map_err(|error| TransportError::Native(error.to_string()))
}

fn bool_text(value: bool) -> &'static str {
    if value {
        "true"
    } else {
        "false"
    }
}

fn format_multiplier(value: f64) -> String {
    let text = format!("{value:?}");
    if text.contains('.') || text.contains('e') || text.contains('E') {
        text
    } else {
        format!("{text}.0")
    }
}
