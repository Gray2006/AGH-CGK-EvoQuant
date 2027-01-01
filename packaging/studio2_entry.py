"""Studio 2 executable; original desktop entry stays intact."""

from evoquant.studio2 import main

if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "--offline-market-scan":
        from evoquant.frozen_scan import main as offline_scan

        raise SystemExit(offline_scan(sys.argv[2:]))
    raise SystemExit(main())
