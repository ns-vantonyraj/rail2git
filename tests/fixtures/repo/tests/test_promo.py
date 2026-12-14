import pytest
from pytest_robin.plugin import pyrobin


@pytest.mark.testrail("C4001")
def test_rejects_expired_code():
    assert True


@pytest.mark.testrail("C4001")
def test_duplicate_binding():
    pass


@pyrobin.case("C4002")
class TestLegacy:
    def test_one(self):
        pass

    def not_a_test(self):
        pass


@pytest.mark.parametrize("value", [
    pytest.param(1, marks=[pyrobin.case("C4003")]),
])
def test_parametrized(value):
    pass


# TestRail: C4004
def test_comment_only():
    pass


def helper():
    pass
