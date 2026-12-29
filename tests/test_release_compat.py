"""Frozen synthetic artifacts from the actual v0.1.0 wheel and transfer preview."""
from dataclasses import replace

from evoquant import ENGINE_CONTRACT_VERSION
from evoquant.data import synthetic
from evoquant.engine import Config
from evoquant.market import market_report, mechanism_fixtures, parse_market
from evoquant.report import build, digest, encoded
from evoquant.transfer import transfer_fixtures, transfer_study
from evoquant.walkforward import walkforward


def test_v010_artifacts_keep_exact_contract():
    assert ENGINE_CONTRACT_VERSION == "0.1.0"
    files = build(synthetic(), Config(), 20, "synthetic")
    assert {name: digest(raw) for name, raw in files.items()} == {
        "market.csv": "73dafd48cdb4b150a8f640947e0c3aa0348de280e68e47a4023d6ff3a36bee4d",
        "results.json": "e567b43bc00a621702361e6962209ab23892b9390a7bb3bb1eaa46fd98cedf79",
        "report.html": "cb4e112f4435c067f7b73b7d26d31096566ece709169ffa9c56a4196b3747c46",
        "manifest.json": "01d2247ac3cbf3c5d78fedf0c3f58619fb3e6cc66f8e1437064821d95c2fe2ac",
    }
    assert digest(encoded(walkforward(synthetic(), source="synthetic"))) == (
        "ea6a7fd7d0aa47edb72efc5318364fecc78ec75ecc2307c3efc5828f51c5ca8a"
    )


def test_v010_four_market_reports_and_transfer_preview_exact():
    expected = {
        "CN_A": "8b87d0d6aefda850b89d971e1c0c954ac26bfb0bcb2fe6b63563fc11514e5d9d",
        "CRYPTO_SPOT": "d30f21f7bbcb23e5852835f424f252710d5e5f5edfb6dee5e35b95e01dd270bb",
        "HK_EQUITY": "ce240c70e4a9c42fd45eed04647dbe749fbb1c9bacd4c5d7d7787f84cf97b923",
        "US_EQUITY": "f81b68063aa850cc26926602267eacf563283628e0d248015ea81b02744c0620",
    }
    for name, (profile, raw) in mechanism_fixtures(240).items():
        config = replace(Config(), initial_cash="1000000", fee_fixed=profile.fixed_fee, fee_bps="0")
        assert digest(encoded(market_report(parse_market(raw, profile), config))) == expected[name]
    datasets = {name: parse_market(raw, profile) for name, (profile, raw) in transfer_fixtures().items()}
    report = transfer_study(datasets, cutoff="2020-06-15T00:00:00Z")
    assert digest(encoded(report)) == "91390f387b72d47604faef625ff303f97662e5e718377bd3c67aa23eeb8b422e"
