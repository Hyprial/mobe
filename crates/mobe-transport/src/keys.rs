use crate::{TransportError, TransportResult};

mod families;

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
    let accepted = families::patterns(operation).iter().any(|&pattern| {
        zenoh::key_expr::KeyExpr::new(pattern).is_ok_and(|pattern| pattern.includes(&key_expr))
    });
    if accepted {
        Ok(())
    } else {
        Err(TransportError::KeyRejected)
    }
}
