"""Pure-function tests. Importing app.py doesn't connect to anything, so no stack is needed."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("shortlink", Path(__file__).parents[1] / "app" / "app.py")
shortlink = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shortlink)


def test_codes_round_trip_and_stay_short():
    for n in (0, 1, 61, 62, 999_999, 2**40, 2**63 - 1):
        assert shortlink.from_code(shortlink.to_code(n)) == n
    assert len(shortlink.to_code(1_000_000)) == 4
    assert len(shortlink.to_code(2**63 - 1)) == 11


def test_digit_order():
    assert [shortlink.to_code(n) for n in (0, 9, 10, 36, 61, 62)] == ["0", "9", "a", "A", "Z", "10"]


def test_which_codes_are_worth_a_lookup():
    assert shortlink.looks_like_code("1") and shortlink.looks_like_code("aZ9")
    assert not shortlink.looks_like_code("0")            # ids start at 1
    assert not shortlink.looks_like_code("ZZZZZZZZZZZ")  # past BIGINT
    assert not shortlink.looks_like_code("has-dash")
    assert not shortlink.looks_like_code("")


def test_only_web_addresses_are_shortened():
    assert shortlink.acceptable_target("https://example.org/a?b=c")
    assert shortlink.acceptable_target("http://localhost:8080")
    for bad in ("javascript:alert(1)", "ftp://files", "example.org", "https://", None, 42, "https://x/" + "a" * 3000):
        assert not shortlink.acceptable_target(bad)
