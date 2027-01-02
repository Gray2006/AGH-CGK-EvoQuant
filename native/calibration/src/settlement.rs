// Whole lots and integer minor units only. No broker or persistent side effect.
pub fn settle(
    cash: u128,
    held: u128,
    buy: bool,
    lots: u128,
    price: u128,
    fee: u128,
) -> Option<(u128, u128)> {
    if lots == 0 || price == 0 {
        return None;
    }
    let gross = lots.checked_mul(price)?;
    if buy {
        Some((
            cash.checked_sub(gross.checked_add(fee)?)?,
            held.checked_add(lots)?,
        ))
    } else {
        Some((
            cash.checked_add(gross.checked_sub(fee)?)?,
            held.checked_sub(lots)?,
        ))
    }
}
#[test]
fn limits_and_fees() {
    assert_eq!(settle(13, 1, true, 2, 6, 1), Some((0, 3)));
    assert_eq!(settle(0, 3, false, 2, 6, 1), Some((11, 1)));
    assert_eq!(settle(0, 1, false, 2, 6, 1), None);
    assert_eq!(settle(13, 1, true, u128::MAX, 6, 1), None);
}
