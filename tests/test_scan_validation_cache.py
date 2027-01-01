from unittest.mock import patch

import pytest
from test_market_scan import fixture, raw, rows

from evoquant import market_scan as s


def test_validation_is_scoped_to_one_load():
    config, roster, prices = fixture()
    with patch.object(s, "_stamp", wraps=s._stamp) as stamp, patch.object(s, "_symbol", wraps=s._symbol) as sym:
        s._load(config, roster, prices)
        assert sym.call_count == 20
        assert stamp.call_count <= 6 * len(config["sessions"])
        first = stamp.call_count
        s._load(config, roster, prices)
        assert sym.call_count == 40 and stamp.call_count == 2 * first


@pytest.mark.parametrize("column", [2, 6, 7])
def test_missing_upper_does_not_authorize_missing_required_numbers(column):
    cfg, roster, prices = fixture()
    bars = rows(prices)
    bars[0][8] = ""
    bars[1][column] = ""
    with pytest.raises(ValueError, match="bounded decimal"):
        s._load(cfg, roster, raw(s.BARS, bars))


def test_late_payload_remains_unparsed_even_after_visible_duplicate_values():
    cfg, roster, prices = fixture()
    bars = rows(prices)
    bars[-1][2] = "unavailable"
    bars[-1][-1] = bars[-1][0] + "T10:00:01Z"
    _, _, data, late = s._load(cfg, roster, raw(s.BARS, bars))
    assert bars[-1][1] not in data[bars[-1][0]]
    assert late[bars[-1][0]] == 1
    bars[-1][-1] = bars[-1][0] + "T10:00:00Z"
    with pytest.raises(ValueError, match="bounded decimal"):
        s._load(cfg, roster, raw(s.BARS, bars))
