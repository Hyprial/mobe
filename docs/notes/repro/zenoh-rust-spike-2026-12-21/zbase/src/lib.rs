//! Baseline pyo3 0.30 abi3-py312 cdylib WITHOUT zenoh (for size delta).
use pyo3::prelude::*;

#[pyfunction]
fn hello(name: &str) -> String {
    format!("hello {name}")
}

#[pymodule]
fn zbase(_py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(hello, m)?)?;
    Ok(())
}
