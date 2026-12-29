"""Frozen executable entry; keep ordinary Python and frozen UI behavior identical."""

from evoquant.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
