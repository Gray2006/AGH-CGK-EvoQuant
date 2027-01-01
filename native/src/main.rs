#![forbid(unsafe_code)]
use evoquant_percentiles::{RankBatch, MAX_REQUEST};
use std::io::{self, Read, Write};

fn stream<R: Read, W: Write>(input: &mut R, output: &mut W) -> Result<(), Box<dyn std::error::Error>> {
    loop {
        let mut len = [0u8; 4];
        // A clean EOF is only allowed between frames; partial header is an error.
        if input.read(&mut len[..1])? == 0 {
            return Ok(());
        }
        input.read_exact(&mut len[1..])?;
        let n = u32::from_le_bytes(len) as usize;
        if !(16..=MAX_REQUEST).contains(&n) {
            return Err("invalid stream frame length".into());
        }
        let mut request = vec![0; n];
        input.read_exact(&mut request)?;
        let bytes = RankBatch::decode(&request)?.execute()?.encode_result();
        output.write_all(&(bytes.len() as u32).to_le_bytes())?;
        output.write_all(&bytes)?;
        output.flush()?;
    }
}
fn run() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    match args.as_slice() {
        [] => {
            let mut request = Vec::new();
            io::stdin().take((MAX_REQUEST + 1) as u64).read_to_end(&mut request)?;
            let output = RankBatch::decode(&request)?.execute()?.encode_result();
            io::stdout().write_all(&output)?;
            Ok(())
        }
        [arg] if arg == "--stream" => {
            stream(&mut io::stdin().lock(), &mut io::stdout().lock())
        }
        _ => Err("only --stream is supported".into()),
    }
}
fn main() {
    if let Err(err) = run() {
        eprintln!("{err}");
        std::process::exit(2);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;
    fn request() -> Vec<u8> {
        let mut b = b"EQRANK1\0".to_vec();
        b.extend(1u32.to_le_bytes());
        b.extend(1u32.to_le_bytes());
        b.extend(1.5f64.to_le_bytes());
        b
    }
    fn frame(bytes: &[u8]) -> Vec<u8> {
        let mut b = (bytes.len() as u32).to_le_bytes().to_vec();
        b.extend(bytes);
        b
    }
    #[test]
    fn multi_frame_order_and_clean_shutdown() {
        let a = request();
        let mut b = a.clone();
        b[16..].copy_from_slice(&3.0f64.to_le_bytes());
        let input = [frame(&a), frame(&b)].concat();
        let mut out = vec![];
        stream(&mut Cursor::new(input), &mut out).unwrap();
        let want = frame(&RankBatch::decode(&a).unwrap().execute().unwrap().encode_result());
        assert_eq!(out, [want.clone(), want].concat());
    }
    #[test]
    fn truncated_oversized_bad_payload_fail_without_response() {
        let a = frame(&request());
        for data in [vec![1], a[..a.len()-1].to_vec(), (MAX_REQUEST as u32+1).to_le_bytes().to_vec(),
                     frame(b"EQRANK1\0garbage!"), frame(&[])] {
            let mut out = vec![];
            assert!(stream(&mut Cursor::new(data), &mut out).is_err());
            assert!(out.is_empty());
        }
    }
    #[test]
    fn valid_then_invalid_does_not_emit_partial_second_frame() {
        let request = request();
        let input = [frame(&request), vec![1,2]].concat();
        let mut out = vec![];
        assert!(stream(&mut Cursor::new(input), &mut out).is_err());
        assert_eq!(out, frame(&RankBatch::decode(&request).unwrap().execute().unwrap().encode_result()));
    }
}
