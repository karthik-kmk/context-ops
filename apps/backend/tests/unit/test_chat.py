from uuid import uuid4

import pytest

from contextops.modules.agent.cursor import Cursor
from contextops.modules.agent.domain import checked_text


def test_cursor_bound_to_owner_and_filters():
    tenant, user = uuid4(), uuid4()
    codec = Cursor(b"test", tenant, user, "list", "q")
    token = codec.encode("42")
    assert codec.decode(token) == "42"
    for other in (
        Cursor(b"test", uuid4(), user, "list", "q"),
        Cursor(b"test", tenant, uuid4(), "list", "q"),
        Cursor(b"test", tenant, user, "list", "other"),
    ):
        with pytest.raises(ValueError):
            other.decode(token)
    for bad in ("", token + "x", "!" * 257):
        with pytest.raises(ValueError):
            codec.decode(bad)


@pytest.mark.parametrize("maximum", [200, 8000])
def test_text_bounds(maximum):
    assert checked_text("a" * maximum, maximum) == "a" * maximum
    for bad in ("  ", "a" * (maximum + 1)):
        with pytest.raises(ValueError):
            checked_text(bad, maximum)
