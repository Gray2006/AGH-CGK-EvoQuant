import pytest

from evoquant.cgk_compat import bind_frozen_version, require_supported
from evoquant.report import encoded


def test_frozen_version_can_change_runtime_not_identity():
    frozen = {"cgk_version": "1.2.0", "config": {"cost": "1"}, "scope": "immutable"}
    active = {**frozen, "cgk_version": "1.3.0"}
    raw = encoded(frozen).decode()
    assert bind_frozen_version(active, raw, error="bound") == frozen
    assert bind_frozen_version(frozen, encoded(active).decode(), error="bound") == active
    with pytest.raises(ValueError, match="bound"):
        bind_frozen_version({**active, "config": {"cost": "2"}}, raw, error="bound")
    with pytest.raises(ValueError, match="bound"):
        bind_frozen_version(active, encoded({**frozen, "cgk_version": "9.9.9"}).decode(), error="bound")
    with pytest.raises(ValueError):
        require_supported("1.3.0-dev")


def test_formal_140_compatible_not_future_or_prerelease():
    assert require_supported("1.4.0") == "1.4.0"
    with pytest.raises(ValueError):
        require_supported("1.4.1")
    with pytest.raises(ValueError):
        require_supported("1.4.0-rc.1")
