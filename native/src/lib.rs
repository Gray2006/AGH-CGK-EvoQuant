#![forbid(unsafe_code)]
//! EVO v0.15.0 market_scan.py _percentiles port. Offline research only.
//! No provenance, dates, prices or financial ledger modifications.
use std::{cmp::Ordering, fmt};

pub const MAX_ROWS: usize = 6500;
pub const MAX_COLUMNS: usize = 13;
const IN_MAGIC: &[u8; 8] = b"EQRANK1\0";
const OUT_MAGIC: &[u8; 8] = b"EQRANKO\0";
pub const MAX_REQUEST: usize = 16 + MAX_ROWS * MAX_COLUMNS * 8;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RankError {
    Schema,
    Shape,
    NonFinite,
}
impl fmt::Display for RankError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Schema => "invalid rank protocol",
            Self::Shape => "invalid rank shape or length",
            Self::NonFinite => "rank observation must be finite",
        })
    }
}
impl std::error::Error for RankError {}

/// Midrank percentile, in original input order; ties follow Python numeric equality.
/// Empty => empty, singleton => 0.5. Equal signed zeros are ties.
/// Finite validated market feature domain only; malformed values fail closed.
pub fn percentiles(values: &[f64]) -> Result<Vec<f64>, RankError> {
    if values.len() > MAX_ROWS {
        return Err(RankError::Shape);
    }
    if values.iter().any(|v| !v.is_finite()) {
        return Err(RankError::NonFinite);
    }
    let n = values.len();
    let mut order: Vec<usize> = (0..n).collect();
    // Finite values admit a total numeric order. Equality group assignment is
    // independent of relative order within a tie.
    order.sort_unstable_by(|&a, &b| values[a].partial_cmp(&values[b]).unwrap_or(Ordering::Equal));
    let mut ranks = vec![0.0; n];
    let mut i = 0;
    while i < n {
        let mut j = i + 1;
        while j < n && values[order[i]] == values[order[j]] {
            j += 1;
        }
        let p = if n == 1 { 0.5 } else { (i + j - 1) as f64 / (2 * (n - 1)) as f64 };
        for &k in &order[i..j] {
            ranks[k] = p;
        }
        i = j;
    }
    Ok(ranks)
}

#[derive(Debug)]
pub struct RankBatch {
    rows: usize,
    columns: Vec<Vec<f64>>,
}
impl RankBatch {
    pub fn new(rows: usize, columns: Vec<Vec<f64>>) -> Result<Self, RankError> {
        if rows > MAX_ROWS || columns.is_empty() || columns.len() > MAX_COLUMNS ||
            columns.iter().any(|c| c.len() != rows) {
            return Err(RankError::Shape);
        }
        if columns.iter().flatten().any(|v| !v.is_finite()) {
            return Err(RankError::NonFinite);
        }
        Ok(Self { rows, columns })
    }

    pub fn execute(&self) -> Result<RankedBatch, RankError> {
        let results = self.columns.iter().map(|c| percentiles(c)).collect::<Result<_, _>>()?;
        Ok(RankedBatch { rows: self.rows, columns: results })
    }

    pub fn decode(request: &[u8]) -> Result<Self, RankError> {
        if request.len() < 16 || request.len() > MAX_REQUEST || &request[..8] != IN_MAGIC {
            return Err(RankError::Schema);
        }
        let rows = u32::from_le_bytes(request[8..12].try_into().map_err(|_| RankError::Shape)?) as usize;
        let cols = u32::from_le_bytes(request[12..16].try_into().map_err(|_| RankError::Shape)?) as usize;
        if rows > MAX_ROWS || cols == 0 || cols > MAX_COLUMNS || request.len() != 16 + rows * cols * 8 {
            return Err(RankError::Shape);
        }
        let mut columns = Vec::with_capacity(cols);
        for col in 0..cols {
            let start = 16 + col * rows * 8;
            let end = start + rows * 8;
            let values = request[start..end].chunks_exact(8)
                .map(|b| b.try_into().map(f64::from_le_bytes).map_err(|_| RankError::Shape))
                .collect::<Result<_, _>>()?;
            columns.push(values);
        }
        Self::new(rows, columns)
    }

}

#[derive(Debug)]
pub struct RankedBatch {
    rows: usize,
    columns: Vec<Vec<f64>>,
}
impl RankedBatch {
    /// Only computed ranks can use this output protocol.
    pub fn encode_result(&self) -> Vec<u8> {
        let mut output = Vec::with_capacity(16 + self.rows * self.columns.len() * 8);
        output.extend_from_slice(OUT_MAGIC);
        output.extend_from_slice(&(self.rows as u32).to_le_bytes());
        output.extend_from_slice(&(self.columns.len() as u32).to_le_bytes());
        for &v in self.columns.iter().flatten() {
            output.extend_from_slice(&v.to_le_bytes());
        }
        output
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn request(rows: u32, cols: u32, values: &[f64]) -> Vec<u8> {
        let mut out = IN_MAGIC.to_vec();
        out.extend_from_slice(&rows.to_le_bytes()); out.extend_from_slice(&cols.to_le_bytes());
        for &v in values { out.extend_from_slice(&v.to_le_bytes()); }
        out
    }

    #[test] fn empty_singleton() {
        assert!(percentiles(&[]).unwrap().is_empty());
        assert_eq!(percentiles(&[100.]).unwrap(), vec![0.5]);
    }
    #[test] fn tie_and_order() {
        assert_eq!(percentiles(&[3., 1., 3., 2.]).unwrap(), vec![5./6., 0., 5./6., 1./3.]);
        assert_eq!(percentiles(&[-0., 0., -1., 1.]).unwrap(), vec![0.5, 0.5, 0., 1.]);
    }
    #[test] fn numeric_bounds() {
        assert_eq!(percentiles(&[-f64::MAX, 0., f64::MAX]).unwrap(), vec![0., 0.5, 1.]);
        assert_eq!(percentiles(&[f64::NAN]), Err(RankError::NonFinite));
        assert_eq!(percentiles(&[f64::INFINITY]), Err(RankError::NonFinite));
        assert_eq!(percentiles(&vec![0.; MAX_ROWS+1]), Err(RankError::Shape));
        assert_eq!(percentiles(&vec![0.; MAX_ROWS]).unwrap(), vec![0.5; MAX_ROWS]);
    }
    #[test] fn versioned_roundtrip() {
        let data = request(2, 2, &[3., 1., 2., 2.]);
        let result = RankBatch::decode(&data).unwrap().execute().unwrap().encode_result();
        assert_eq!(&result[..8], OUT_MAGIC);
        assert_eq!(&result[8..16], &data[8..16]);
        let values: Vec<f64> = result[16..].chunks_exact(8).map(|b| f64::from_le_bytes(b.try_into().unwrap())).collect();
        assert_eq!(values, vec![1.,0.,0.5,0.5]);
        assert_eq!(RankBatch::decode(&request(0, 1, &[])).unwrap().execute().unwrap().encode_result().len(), 16);
    }
    #[test] fn reject_bad_protocol() {
        assert!(matches!(RankBatch::decode(b"short"), Err(RankError::Schema)));
        assert!(matches!(RankBatch::decode(&request(2,1,&[1.])), Err(RankError::Shape)));
        assert!(matches!(RankBatch::decode(&request(0,0,&[])), Err(RankError::Shape)));
        assert!(matches!(RankBatch::decode(&request(1,14,&[])), Err(RankError::Shape)));
        assert!(matches!(RankBatch::decode(&request(1,1,&[f64::NAN])), Err(RankError::NonFinite)));
        assert!(matches!(RankBatch::decode(&request(1,1,&[1.,2.])), Err(RankError::Shape)));
    }
}
