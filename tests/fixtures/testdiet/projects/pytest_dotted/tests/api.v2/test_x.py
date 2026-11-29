"""A test module in a folder whose name holds a dot (R2-19).

pytest gives its tests the JUnit class name ``tests.api.v2.test_x``: each
``/`` of the path becomes a ``.``, so the dot of ``api.v2`` looks like a
folder separator.
"""


def test_one():
    assert 1 + 1 == 2


class TestGroup:
    def test_two(self):
        assert 2 * 2 == 4
