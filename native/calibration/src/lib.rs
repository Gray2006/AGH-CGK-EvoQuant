#![forbid(unsafe_code)]
pub mod holdout;
pub mod settlement;
pub type ContractResult<T> = Result<T, &'static str>;
const LIMIT: usize = 1 << 20;
pub type Calibration = (Vec<Option<f64>>, Vec<usize>, Vec<usize>);
pub fn calibrate(rows: &[(usize, f64, u8)]) -> ContractResult<Calibration> {
    use std::collections::HashSet;
    if rows.len() > LIMIT {
        return Err("calibration size");
    }
    let mut counts = vec![0usize; 5];
    let mut hits = [0usize; 5];
    let mut dates = vec![0usize; 5];
    let mut seen = HashSet::new();
    for &(day, probability, label) in rows {
        if !(0.0..=1.0).contains(&probability) || label > 1 {
            return Err("invalid calibration sample");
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

#[test]
fn boundary_contract() {
    for n in 0..50 {
        let rows: Vec<_> = (0..n).map(|i| (i % 5, 1., 1)).collect();
        let (rates, counts, days) = calibrate(&rows).unwrap();
        assert_eq!((counts[4], days[4]), (n, n.min(5)));
        assert_eq!(rates[4].is_some(), n >= 20);
    }
    assert!(calibrate(&[(0, f64::NAN, 0)]).is_err());
}
