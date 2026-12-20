use crate::{TransportError, TransportResult};

const FAMILY_FIXTURE: &str = include_str!("../tests/fixtures/key-families.fixture.json");

#[derive(Clone, Copy)]
pub(crate) enum Operation {
    Put,
    Get,
    Query,
    Subscribe,
    Queryable,
    QueryHandler,
    DeclareLiveliness,
    ObserveLiveliness,
    GetLiveliness,
}

impl Operation {
    fn as_str(self) -> &'static str {
        match self {
            Self::Put => "put",
            Self::Get => "get",
            Self::Query => "query",
            Self::Subscribe => "subscribe",
            Self::Queryable => "queryable",
            Self::QueryHandler => "query_handler",
            Self::DeclareLiveliness => "declare_liveliness",
            Self::ObserveLiveliness => "observe_liveliness",
            Self::GetLiveliness => "get_liveliness",
        }
    }

    fn accepts_selector_parameters(self) -> bool {
        matches!(self, Self::Get | Self::Query)
    }
}

pub(crate) fn validate_key(key_expr: &str, operation: Operation) -> TransportResult<()> {
    let key_expr = if operation.accepts_selector_parameters() {
        key_expr
            .split_once(['?', '#'])
            .map_or(key_expr, |(key_expr, _)| key_expr)
    } else {
        key_expr
    };
    let key_expr =
        zenoh::key_expr::KeyExpr::new(key_expr).map_err(|_| TransportError::KeyRejected)?;
    let families: serde_json::Value =
        serde_json::from_str(FAMILY_FIXTURE).map_err(|_| TransportError::KeyRejected)?;
    let accepted = families.as_array().is_some_and(|families| {
        families.iter().any(|family| {
            let Some(pattern) = family.get("pattern").and_then(serde_json::Value::as_str) else {
                return false;
            };
            let Some(operations) = family
                .get("operations")
                .and_then(serde_json::Value::as_array)
            else {
                return false;
            };
            if !operations
                .iter()
                .any(|item| item.as_str() == Some(operation.as_str()))
            {
                return false;
            }
            zenoh::key_expr::KeyExpr::new(pattern)
                .map(|pattern| pattern.includes(&key_expr))
                .unwrap_or(false)
        })
    });
    if accepted {
        Ok(())
    } else {
        Err(TransportError::KeyRejected)
    }
}
