"""A production module that holds a plain test function (an in-source test)."""


def add(a, b):
    return a + b


def test_inline():
    assert add(1, 1) == 2
