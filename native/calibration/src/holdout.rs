// Rank only within one held-out session. Index resolves otherwise exact ties.
pub type Record = (f64, String, u8, f64);
pub type Hits = (usize, usize, usize);

pub fn daily(days: &[Vec<Record>]) -> Result<Vec<Hits>, &'static str> {
    if days.len() > 1 << 20 || days.iter().map(Vec::len).sum::<usize>() > 1 << 20 {
        return Err("holdout limit");
    }
    days.iter()
        .map(|records| {
            if records.is_empty()
                || records.iter().any(|(score, id, y, h)| {
                    !score.is_finite() || id.len() > 4096 || *y > 1 || !h.is_finite()
                })
            {
                return Err("invalid holdout row");
            }
            let total = records.iter().map(|r| r.2 as usize).sum();
            if records.len() <= 5 {
                return Ok((total, total, total));
            }
            let mut order: Vec<_> = (0..records.len()).collect();
            let mut hits = |score: fn(&Record) -> f64| {
                order.select_nth_unstable_by(5, |&i, &j| {
                    let a = &records[i];
                    let b = &records[j];
                    score(b)
                        .partial_cmp(&score(a))
                        .expect("finite scores")
                        .then_with(|| a.1.cmp(&b.1))
                        .then_with(|| i.cmp(&j))
                });
                order[..5].iter().map(|&i| records[i].2 as usize).sum()
            };
            Ok((hits(|r| r.0), hits(|r| r.3), total))
        })
        .collect()
}

#[test]
fn symbol_and_stable_tie_breaks() {
    let mut rows = vec![(0.5, "B".to_owned(), 0, 1.); 6];
    rows[5].2 = 1;
    assert_eq!(daily(&[rows.clone()]).unwrap(), [(0, 0, 1)]);
    rows[5].1 = "A".into();
    rows[5].3 = 0.;
    assert_eq!(daily(&[rows]).unwrap(), [(1, 0, 1)]);
    assert!(daily(&[vec![]]).is_err());
}
