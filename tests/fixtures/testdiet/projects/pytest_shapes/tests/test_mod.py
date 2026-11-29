"""A test module that pytest skips at import: the JUnit report has one test for it, and the listing has none."""

import pytest

pytest.skip("sample-module-skip-reason", allow_module_level=True)


def test_never_runs():
    pass
