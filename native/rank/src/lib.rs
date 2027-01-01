#![forbid(unsafe_code)]
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

const LIMIT: usize = 1 << 20;

fn rank(values: &mut [f64], rows: usize) {
    let mut order: Vec<_> = (0..rows).collect();
    for col in values.chunks_exact_mut(rows) {
        order.sort_unstable_by(|&i, &j| col[i].partial_cmp(&col[j]).expect("validated finite"));
        let mut i = 0;
        while i < rows {
            let mut j = i + 1;
            while j < rows && col[order[i]] == col[order[j]] {
                j += 1;
            }
            let p = if rows == 1 {
                0.5
            } else {
                (i + j - 1) as f64 / (2 * (rows - 1)) as f64
            };
            for &k in &order[i..j] {
                col[k] = p;
            }
            i = j;
        }
    }
}

#[pyfunction]
fn percentiles(py: Python<'_>, mut columns: Vec<Vec<f64>>) -> PyResult<Vec<Vec<f64>>> {
    let n = columns.first().map_or(0, Vec::len);
    if columns.len() > 256
        || n.saturating_mul(columns.len()) > LIMIT
        || columns
            .iter()
            .any(|c| c.len() != n || c.iter().any(|v| !v.is_finite()))
    {
        return Err(PyValueError::new_err("invalid ranking matrix"));
    }
    if n > 0 {
        py.detach(|| {
            for col in &mut columns {
                rank(col, n);
            }
        });
    }
    Ok(columns)
}
#[pymodule]
fn evo_rank(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("API_VERSION", 1)?;
    m.add_function(wrap_pyfunction!(calibrate, m)?)?;
    m.add_function(wrap_pyfunction!(predict, m)?)?;
    m.add_function(wrap_pyfunction!(fit, m)?)?;
    m.add_function(wrap_pyfunction!(percentiles, m)?)
}

// Mirror Python 3.12 compensated sum for the prediction dot product.
fn dot(weights: &[f64], features: &[f64], compensated: bool) -> f64 {
    let (mut hi, mut lo) = (0.0_f64, 0.0_f64);
    for (&w, &v) in weights.iter().zip(features) {
        let x = w * (v - 0.5);
        let t = hi + x;
        if compensated {
            lo += if hi.abs() >= x.abs() {
                (hi - t) + x
            } else {
                (x - t) + hi
            };
        }
        hi = t;
    }
    hi + lo
}

// Same frozen mini-dataset, initialization and 60 full-batch steps as market_scan._fit.
#[pyfunction]
fn fit(
    py: Python<'_>,
    rows: Vec<Vec<f64>>,
    labels: Vec<u8>,
    intercept: f64,
    compensated: bool,
) -> PyResult<Vec<f64>> {
    let width = rows.first().map_or(0, Vec::len);
    let n = rows.len();
    if !(1..=256).contains(&width)
        || n.saturating_mul(width) > LIMIT
        || labels.len() != n
        || labels.iter().any(|&x| x > 1)
        || !labels.contains(&0)
        || !labels.contains(&1)
        || !intercept.is_finite()
        || intercept.abs() > 30.
        || rows
            .iter()
            .any(|r| r.len() != width || r.iter().any(|x| !(0.0..=1.0).contains(x)))
    {
        return Err(PyValueError::new_err("invalid training matrix"));
    }
    // The MinGW exp implementation can round differently from CPython's CRT.
    // Keep the host exponential on Windows, with all gradient arithmetic in Rust.
    #[cfg(windows)]
    {
        let exp = py.import("math")?.getattr("exp")?;
        train(&rows, &labels, intercept, compensated, |x| {
            exp.call1((x,))?.extract::<f64>()
        })
    }
    #[cfg(not(windows))]
    py.detach(|| train(&rows, &labels, intercept, compensated, |x| Ok(x.exp())))
}

fn train(
    rows: &[Vec<f64>],
    labels: &[u8],
    intercept: f64,
    compensated: bool,
    exp: impl Fn(f64) -> PyResult<f64>,
) -> PyResult<Vec<f64>> {
    let n = rows.len();
    let width = rows[0].len();
    let mut weights = vec![0.; width + 1];
    weights[0] = intercept;
    let mut grad = vec![0.; width + 1];
    for _ in 0..60 {
        grad.fill(0.);
        for (row, &y) in rows.iter().zip(labels) {
            let z = weights[0] + dot(&weights[1..], row, compensated);
            let err = 1. / (1. + exp(-z.clamp(-30., 30.))?) - f64::from(y);
            grad[0] += err;
            for (g, &x) in grad[1..].iter_mut().zip(row) {
                *g += err * (x - 0.5);
            }
        }
        for k in 0..weights.len() {
            weights[k] -= 0.8 * (grad[k] / n as f64 + if k == 0 { 0. } else { 0.02 * weights[k] });
        }
    }
    Ok(weights)
}

#[pyfunction]
fn predict(
    py: Python<'_>,
    weights: Vec<f64>,
    rows: Vec<Vec<f64>>,
    compensated: bool,
) -> PyResult<Vec<f64>> {
    if !(2..=257).contains(&weights.len())
        || weights.iter().any(|x| !x.is_finite() || x.abs() > 1e6)
        || rows.len().saturating_mul(weights.len() - 1) > LIMIT
        || rows
            .iter()
            .any(|r| r.len() + 1 != weights.len() || r.iter().any(|x| !(0.0..=1.0).contains(x)))
    {
        return Err(PyValueError::new_err("invalid prediction matrix"));
    }
    let logits = py.detach(|| {
        rows.iter()
            .map(|r| -(weights[0] + dot(&weights[1..], r, compensated)).clamp(-30., 30.))
            .collect::<Vec<_>>()
    });
    #[cfg(windows)]
    let exp = py.import("math")?.getattr("exp")?;
    logits
        .into_iter()
        .map(|x| {
            #[cfg(windows)]
            let v = exp.call1((x,))?.extract::<f64>()?;
            #[cfg(not(windows))]
            let v = x.exp();
            Ok(1. / (1. + v))
        })
        .collect()
}

type Calibration = (Vec<Option<f64>>, Vec<usize>, Vec<usize>);

#[pyfunction]
fn calibrate(rows: Vec<(usize, f64, u8)>) -> PyResult<Calibration> {
    use std::collections::HashSet;
    if rows.len() > LIMIT {
        return Err(PyValueError::new_err("calibration size"));
    }
    let mut counts = vec![0usize; 5];
    let mut hits = [0usize; 5];
    let mut dates = vec![0usize; 5];
    let mut seen = HashSet::new();
    for (day, probability, label) in rows {
        if !(0.0..=1.0).contains(&probability) || label > 1 {
            return Err(PyValueError::new_err("invalid calibration sample"));
        }
        let k = ((probability * 5.0) as usize).min(4);
        counts[k] += 1;
        hits[k] += usize::from(label);
        if seen.insert((day, k)) {
            dates[k] += 1;
        }
    }
    let rates = (0..5)
        .map(|k| {
            (counts[k] >= 20 && dates[k] >= 5)
                .then(|| (hits[k] + 1) as f64 / (counts[k] + 2) as f64)
        })
        .collect();
    Ok((rates, counts, dates))
}
