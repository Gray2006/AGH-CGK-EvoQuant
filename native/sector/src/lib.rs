#![forbid(unsafe_code)]
// The host supplies totals in its original summation order.
pub type Market = (usize, f64, usize);
pub type Sector = (usize, f64, usize, usize, usize);
pub type Member = (f64, bool, bool, usize, Sector);
pub type Factors = (f64, f64, f64, f64, f64, f64);

pub fn factors(
    (size, sum, rising): Market,
    (ret, known, touch, expected, (n, total, up, limits, hits)): Member,
    (minimum, coverage): (usize, f64),
) -> Result<Option<Factors>, &'static str> {
    let positive = usize::from(ret > 0.);
    let own = usize::from(known);
    let hit = usize::from(touch);
    if n == 0
        || n > expected
        || n > size
        || up > n
        || rising > size
        || up > rising
        || rising - up > size - n
        || up < positive
        || up - positive >= n
        || limits > n
        || hits > limits
        || limits < own
        || hits < hit
        || hit > own
        || limits - own >= n
        || hits - hit > limits - own
        || ![sum, total, ret].iter().all(|v| v.is_finite())
        || minimum == 0
        || !(0.0..=1.0).contains(&coverage)
    {
        return Err("invalid sector aggregates");
    }
    let peers = n - 1;
    let available = limits - own;
    if size < 4
        || peers < minimum
        || available < minimum
        || peers as f64 / ((expected - 1) as f64) < coverage
        || available as f64 / (peers as f64) < coverage
    {
        return Ok(None);
    }
    let peer = (total - ret) / peers as f64;
    let excess = peer - (sum - ret) / (size - 1) as f64;
    if ![peer, excess, ret - peer].iter().all(|v| v.is_finite()) {
        return Err("sector overflow");
    }
    Ok(Some((
        peer,
        (up - positive) as f64 / peers as f64,
        (hits - hit) as f64 / available as f64,
        excess,
        ret - peer,
        (rising - positive) as f64 / (size - 1) as f64,
    )))
}

#[test]
fn exclude_self_before_coverage() {
    let evaluate = |known, hits| {
        factors(
            (6, 3., 3),
            (1., known, false, 6, (6, 3., 3, 4, hits)),
            (3, 0.8),
        )
    };
    assert_eq!(evaluate(true, 1), Ok(None));
    assert_eq!(evaluate(false, 1), Ok(Some((0.4, 0.4, 0.25, 0., 0.6, 0.4))));
    assert!(evaluate(false, 5).is_err());
}
