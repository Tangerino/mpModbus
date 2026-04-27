from mpmodbus import VERSION_INFO, __version__, version_string
from tests._framework import assert_equal, assert_true


def test_version_is_non_empty_string():
    assert_true(isinstance(__version__, str))
    assert_true(len(__version__) > 0)


def test_version_string_has_v_prefix():
    assert_true(version_string().startswith("V"))


def test_version_string_matches_version():
    assert_equal(version_string(), "V" + __version__)


def test_version_info_is_three_tuple():
    assert_true(isinstance(VERSION_INFO, tuple))
    assert_equal(len(VERSION_INFO), 3)


def test_version_info_matches_version_string():
    parts = __version__.split(".")
    assert_equal(tuple(int(p) for p in parts), VERSION_INFO)


def test_version_info_components_are_ints():
    for part in VERSION_INFO:
        assert_true(isinstance(part, int))
