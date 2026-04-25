from __future__ import annotations

import pytest

from benchd_service.mcp_server import _loads_dict, _loads_list


def test_loads_dict_defaults_and_validation() -> None:
    assert _loads_dict(None) == {}
    assert _loads_dict("{}") == {}
    assert _loads_dict('{"a": 1}') == {"a": 1}
    with pytest.raises(ValueError):
        _loads_dict("[]")


def test_loads_list_defaults_and_validation() -> None:
    assert _loads_list(None) is None
    assert _loads_list("") is None
    assert _loads_list("[]") == []
    assert _loads_list('["esp32", "ppk2"]') == ["esp32", "ppk2"]
    with pytest.raises(ValueError):
        _loads_list("{}")
