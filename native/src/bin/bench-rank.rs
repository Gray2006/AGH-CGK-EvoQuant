#![forbid(unsafe_code)]
// Local research benchmark only, never called by adapter.
use evoquant_percentiles::{RankBatch, MAX_REQUEST};
use std::{hint::black_box, io::{self,Read}, time::Instant};
fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut request = Vec::new();
    io::stdin().take((MAX_REQUEST+1) as u64).read_to_end(&mut request)?;
    let input = RankBatch::decode(&request)?;
    for i in 0..34 {
        let t = Instant::now();
        let output = black_box(input.execute()?);
        let ns = t.elapsed().as_nanos();
        black_box(output);
        if i >= 4 { println!("{ns}"); }
    }
    Ok(())
}
fn main() {
    if let Err(e)=run() { eprintln!("{e}"); std::process::exit(2); }
}
