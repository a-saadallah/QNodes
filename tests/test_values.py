import math

import pytest

from qnodes.core.sockets import SocketDef, SocketType
from qnodes.core.values import coerce, drag_step, format_value, parse_number

NUM = SocketDef("d", SocketType.NUMBER, meta={"min": 0, "max": 100})
INT = SocketDef("n", SocketType.INTEGER)
ENUM = SocketDef("e", SocketType.INTEGER, meta={"choices": ["Round", "Flat", "Square"]})


def test_parse_number_expressions():
    assert parse_number("2*5") == 10
    assert parse_number(" -1.5 ") == -1.5
    assert parse_number("1,5") == 1.5  # decimal comma
    assert parse_number("sqrt(16) + pi") == pytest.approx(4 + math.pi)
    assert parse_number("2**3") == 8


@pytest.mark.parametrize("bad", ["__import__('os')", "open('x')", "a", "1 +", "9**9**9", "[1]"])
def test_parse_number_rejects_anything_else(bad):
    with pytest.raises(ValueError):
        parse_number(bad)


def test_coerce_clamps_and_rounds():
    assert coerce(NUM, "250") == 100
    assert coerce(NUM, "-3") == 0
    assert coerce(INT, "2.6") == 3


def test_format_value():
    assert format_value(NUM, 1) == "1.000"
    assert format_value(INT, 4.0) == "4"
    assert format_value(ENUM, 1) == "Flat"
    assert format_value(NUM, None) == "—"
    assert format_value(NUM, 0.0001) == "0.0001"


def test_drag_step_scales():
    assert drag_step(NUM, 0) == 0.01
    assert drag_step(NUM, 5) == pytest.approx(0.1)
    assert drag_step(NUM, 250) == pytest.approx(10)
    assert drag_step(INT, 1000) == 1
