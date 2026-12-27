use mobe_transport::{TransportConfig, TransportError};

#[test]
fn default_config_matches_python_json5() {
    let expected = concat!(
        "{\"mode\":\"peer\",\"listen\":{\"endpoints\":[]},",
        "\"connect\":{\"endpoints\":[],\"exit_on_failure\":false,",
        "\"retry\":{\"period_init_ms\":500,\"period_max_ms\":8000,",
        "\"period_increase_factor\":2.0}},\"scouting\":{",
        "\"multicast\":{\"enabled\":false},\"gossip\":{\"enabled\":false}},",
        "\"transport\":{\"link\":{\"tx\":{\"lease\":30000,\"keep_alive\":4}},",
        "\"shared_memory\":{\"enabled\":false}}}"
    );
    assert_eq!(TransportConfig::default().to_json5().unwrap(), expected);
}

#[test]
fn default_lease_and_retry_are_the_shared_constants() {
    let config = TransportConfig::default();
    assert_eq!(config.lease_ms, 30_000);
    assert_eq!(config.connect_retry_max_ms, 8_000);
    assert_eq!(config.lease_ms, TransportConfig::DEFAULT_LEASE_MS);
    assert_eq!(
        config.connect_retry_max_ms,
        TransportConfig::DEFAULT_CONNECT_RETRY_MAX_MS
    );

    let json5 = config.to_json5().unwrap();
    assert!(json5.contains(&format!("\"lease\":{}", config.lease_ms)));
    assert!(json5.contains(&format!(
        "\"period_max_ms\":{}",
        config.connect_retry_max_ms
    )));
}

#[test]
fn switched_config_matches_python_json5() {
    let config = TransportConfig {
        listen: vec!["tcp/127.0.0.1:7447".to_owned()],
        connect: vec!["tcp/example.invalid:7448".to_owned()],
        mode: "peer".to_owned(),
        lease_ms: 10_000,
        keep_alive: 2,
        connect_retry_initial_ms: 250,
        connect_retry_max_ms: 4_000,
        connect_retry_multiplier: 1.5,
        multicast_enabled: true,
        gossip_enabled: true,
        shared_memory: true,
        ..TransportConfig::default()
    };
    let expected = concat!(
        "{\"mode\":\"peer\",\"listen\":{\"endpoints\":[\"tcp/127.0.0.1:7447\"]},",
        "\"connect\":{\"endpoints\":[\"tcp/example.invalid:7448\"],",
        "\"exit_on_failure\":false,\"retry\":{\"period_init_ms\":250,",
        "\"period_max_ms\":4000,\"period_increase_factor\":1.5}},",
        "\"scouting\":{\"multicast\":{\"enabled\":true},",
        "\"gossip\":{\"enabled\":true}},\"transport\":{\"link\":{\"tx\":{",
        "\"lease\":10000,\"keep_alive\":2}},\"shared_memory\":{\"enabled\":true}}}"
    );
    assert_eq!(config.to_json5().unwrap(), expected);
}

#[test]
fn endpoint_validation_accepts_only_supported_locators() {
    assert!(mobe_transport::config::validate_endpoints(["tcp/127.0.0.1:7447"]).is_ok());
    assert!(mobe_transport::config::validate_endpoints(["tcp/[::1]:7447"]).is_ok());
    #[cfg(unix)]
    assert!(mobe_transport::config::validate_endpoints(["unixsock-stream//tmp/mobe.sock"]).is_ok());

    for endpoint in [
        "quic/127.0.0.1:7447",
        "udp/127.0.0.1:7447",
        "ws/127.0.0.1:7447",
        "tls/127.0.0.1:7447",
        "tcp/127.0.0.1:7447?foo=bar",
        "tcp/127.0.0.1:7447#fragment",
        "tcp/127.0.0.1",
        "tcp/:7447",
        "tcp/127.0.0.1:bad",
        "unixsock-stream/tmp/mobe.sock",
    ] {
        assert!(
            matches!(
                mobe_transport::config::validate_endpoints([endpoint]),
                Err(TransportError::ConfigInvalid(_))
            ),
            "endpoint should be rejected: {endpoint}"
        );
    }
}

#[test]
fn invalid_config_is_rejected_before_factory_use() {
    let config = TransportConfig {
        connect: vec!["udp/127.0.0.1:7447".to_owned()],
        ..TransportConfig::default()
    };
    let result =
        mobe_transport::Transport::with_factory(config, std::sync::Arc::new(UnusedFactory));
    assert!(matches!(result, Err(TransportError::ConfigInvalid(_))));
}

struct UnusedFactory;

impl mobe_transport::SessionFactory for UnusedFactory {
    fn open(
        &self,
        _config: &TransportConfig,
    ) -> Result<std::sync::Arc<dyn mobe_transport::Session>, TransportError> {
        panic!("factory must not be used for invalid config");
    }

    fn close(
        &self,
        _session: std::sync::Arc<dyn mobe_transport::Session>,
        _deadline: Option<std::time::Duration>,
    ) -> Result<(), TransportError> {
        panic!("factory must not be used for invalid config");
    }
}

struct CountedOpens(std::sync::atomic::AtomicUsize);

struct IdleSession;

impl mobe_transport::Session for IdleSession {
    fn close(&self, _deadline: Option<std::time::Duration>) -> Result<(), TransportError> {
        Ok(())
    }
}

impl mobe_transport::SessionFactory for CountedOpens {
    fn open(
        &self,
        _config: &TransportConfig,
    ) -> Result<std::sync::Arc<dyn mobe_transport::Session>, TransportError> {
        self.0.fetch_add(1, std::sync::atomic::Ordering::AcqRel);
        Ok(std::sync::Arc::new(IdleSession))
    }

    fn close(
        &self,
        session: std::sync::Arc<dyn mobe_transport::Session>,
        deadline: Option<std::time::Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

#[test]
fn validating_a_connect_set_changes_nothing() {
    let opens = std::sync::Arc::new(CountedOpens(Default::default()));
    let config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:7447".to_owned()],
        ..TransportConfig::default()
    };
    let transport = mobe_transport::Transport::with_factory(config.clone(), opens.clone()).unwrap();

    transport
        .validate_endpoints(vec!["tcp/127.0.0.1:7448".to_owned()])
        .unwrap();
    transport.validate_endpoints(Vec::new()).unwrap();
    let refused = transport.validate_endpoints(vec![
        "tcp/127.0.0.1:7448".to_owned(),
        "tcp/127.0.0.1".to_owned(),
    ]);
    assert_eq!(
        refused,
        Err(TransportError::ConfigInvalid(
            "not a zenoh endpoint: \"tcp/127.0.0.1\"".to_owned()
        ))
    );
    assert_eq!(transport.config(), config);
    assert_eq!(transport.health().generation, 0);
    assert_eq!(opens.0.load(std::sync::atomic::Ordering::Acquire), 1);

    transport.close(None).unwrap();
    transport.validate_endpoints(Vec::new()).unwrap();
}
