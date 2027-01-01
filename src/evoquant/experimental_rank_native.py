"""Explicit opt-in installed native rank binding; no default imports."""

import importlib


class InstalledRankBackend:
    """Trusted optional CPython extension, not a separate process.

    Small rows stay on the original Python rank method. Missing or invalid
    native modules reject rather than silently misrepresent the selected
    mode; report bytes and upstream gates remain unchanged.
    """

    def __init__(self, python_rank, *, min_rows=256):
        if type(min_rows) is not int or not 0 <= min_rows <= 6500:
            raise ValueError("invalid experimental native rank threshold")
        try:
            module = importlib.import_module("_evo_rank_native")
        except (ImportError, OSError) as exc:
            raise ValueError("experimental native rank extension is not installed or incompatible") from exc
        if getattr(module, "SCHEMA_VERSION", None) != 1 or not callable(getattr(module, "rank_columns", None)):
            raise ValueError("experimental native rank extension has an incompatible protocol")
        self.module = module
        self.python_rank = python_rank
        self.min_rows = min_rows
        self.native_batches = 0
        self.native_columns = 0
        self.python_batches = 0

    def rank(self, columns):
        # Only the existing full scanner constructs the already validated
        # finite cross-sectional feature lists for this explicit callback.
        if len(columns[0]) < self.min_rows:
            self.python_batches += 1
            return [self.python_rank(column) for column in columns]
        result = self.module.rank_columns(columns)
        self.native_batches += 1
        self.native_columns += len(columns)
        return result
