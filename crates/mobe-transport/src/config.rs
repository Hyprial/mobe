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
        validate_endpoints(self.listen.iter().chain(self.connect.iter()))
    }

    pub fn to_json5(&self) -> TransportResult<String> {
        self.validate()?;
        let mode = quote(&self.mode)?;
        let listen = endpoints(&self.listen)?;
        let connect = endpoints(&self.connect)?;
        let multiplier = format_multiplier(self.connect_retry_multiplier);
        Ok(format!(
            "{{\"mode\":{mode},\"listen\":{{\"endpoints\":[{listen}]}},\"connect\":{{\"endpoints\":[{connect}],\"exit_on_failure\":false,\"retry\":{{\"period_init_ms\":{},\"period_max_ms\":{},\"period_increase_factor\":{multiplier}}}},\"scouting\":{{\"multicast\":{{\"enabled\":{}}},\"gossip\":{{\"enabled\":{}}}}},\"transport\":{{\"link\":{{\"tx\":{{\"lease\":{},\"keep_alive\":{}}}}},\"shared_memory\":{{\"enabled\":{}}}}}}",
            self.connect_retry_initial_ms,
            self.connect_retry_max_ms,
            bool_text(self.multicast_enabled),
            bool_text(self.gossip_enabled),
            self.lease_ms,
            self.keep_alive,
            bool_text(self.shared_memory),
        ))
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
