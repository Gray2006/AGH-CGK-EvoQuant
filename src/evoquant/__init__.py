"""Offline quantitative research, not a brokerage integration."""

__version__ = "0.10.0"

# The published app version is separate from the persisted replay/learning protocol.
# 0.1.1 adds UI, rule schema v2 and transfer study without altering the v1 run
# algorithm or frozen training identity. Keep the existing contract epoch.
ENGINE_CONTRACT_VERSION = "0.1.0"
