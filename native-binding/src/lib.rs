#![forbid(unsafe_code)]
//! Isolated optional CPython binding to the exact Phase 1/2 rank routine.
//! No data services, trading, financial state, or runtime default changes.
use evoquant_percentiles::{percentiles, MAX_COLUMNS, MAX_ROWS};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PyList};

fn error(message: &str) -> PyErr {
    PyValueError::new_err(message.to_owned())
}

#[pyfunction]
fn rank_columns(py: Python<'_>, columns: &Bound<'_, PyList>) -> PyResult<Vec<Vec<f64>>> {
    let count = columns.len();
    if !(1..=MAX_COLUMNS).contains(&count) {
        return Err(error("invalid rank column count"));
    }
    let mut values = Vec::with_capacity(count);
    let first = columns.get_item(0)?;
    let rows = first.downcast_exact::<PyList>().map_err(|_| error("exact column list required"))?.len();
    if rows > MAX_ROWS {
        return Err(error("invalid rank shape"));
    }
    for c in columns.iter() {
        let c = c.downcast_exact::<PyList>().map_err(|_| error("exact column list required"))?;
        if c.len() != rows {
            return Err(error("invalid rank shape"));
        }
        let mut col = Vec::with_capacity(rows);
        for v in c.iter() {
            let x = if v.is_exact_instance_of::<PyFloat>() {
                v.extract::<f64>()?
            } else if v.is_exact_instance_of::<PyInt>() {
                let i = v.extract::<i64>().map_err(|_| error("nonexact rank integer"))?;
                if i.unsigned_abs() > (1u64 << 53) {
                    return Err(error("nonexact rank integer"));
                }
                i as f64
            } else {
                return Err(error("unsupported rank observation type"));
            };
            if !x.is_finite() {
                return Err(error("invalid rank observation"));
            }
            col.push(x);
        }
        values.push(col);
    }
    // Release GIL only after fully converting bounded owning data.
    py.allow_threads(|| values.iter().map(|c| percentiles(c)).collect::<Result<Vec<_>, _>>())
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pymodule]
fn _evo_rank_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("SCHEMA_VERSION", 1)?;
    module.add_function(wrap_pyfunction!(rank_columns, module)?)?;
    Ok(())
}
