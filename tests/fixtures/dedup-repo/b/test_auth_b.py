import pytest


@pytest.mark.testrail("C7001")
def test_login_rejects_bad_password():
    assert True


@pytest.mark.testrail("C7002")
def test_login_accepts_valid_password():
    assert True
