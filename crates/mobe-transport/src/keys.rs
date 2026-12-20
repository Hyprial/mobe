use crate::{TransportError, TransportResult};

const FAMILIES: &str = include_str!("keys/families.json");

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
            Self::Queryable => "declare_queryable",
            Self::QueryHandler => "declare_query_handler",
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
        serde_json::from_str(FAMILIES).map_err(|_| TransportError::KeyRejected)?;
    let accepted = families
        .get("families")
        .and_then(serde_json::Value::as_array)
        .is_some_and(|families| {
            families.iter().any(|family| {
                let Some(operations) = family
                    .get("operations")
                    .and_then(serde_json::Value::as_object)
                    .and_then(|operations| operations.get(operation.as_str()))
                    .and_then(serde_json::Value::as_array)
                else {
                    return false;
                };
                operations.iter().any(|pattern| {
                    pattern
                        .as_str()
                        .and_then(|pattern| zenoh::key_expr::KeyExpr::new(pattern).ok())
                        .is_some_and(|pattern| pattern.includes(&key_expr))
                })
            })
        });
    if accepted {
        Ok(())
    } else {
        Err(TransportError::KeyRejected)
    }
}
