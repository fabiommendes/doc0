use pyo3::prelude::*;

/// Multiply two integers.
///
/// Returns the product of `a` and `b`.
#[pyfunction]
fn multiply(a: i64, b: i64) -> i64 {
    a * b
}

#[pymodule]
fn _core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(multiply, module)?)
}
