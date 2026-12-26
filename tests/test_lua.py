import pytest

from thence.lua import LuaDataError, read_lua


def test_parses_a_data_module():
    source = """
    -- leading comment
    return {
        Fruits = {
            ["Blood Orange"] = {
                Pieces = 24,
                Months = 5,
                Colour = "Red",
                Price = 0.5,
                Coldest = -3,
                Peeled = true,
                Missing = nil,
                Shops = { "North", "South", },
                --Sizes = { "" }
            },
        },
    }
    """
    assert read_lua(source) == {
        "Fruits": {
            "Blood Orange": {
                "Pieces": 24,
                "Months": 5,
                "Colour": "Red",
                "Price": 0.5,
                "Coldest": -3,
                "Peeled": True,
                "Missing": None,
                "Shops": ["North", "South"],
            }
        }
    }


@pytest.mark.parametrize(
    ("written", "is_"),
    [
        # Some bytes of a character each, as strings are bytes to Lua.
        (r"'\195\164'", "ä"),
        (r"'Birne \xC3\xA4\x21'", "Birne ä!"),
        (r"'\u{e4}\u{1F350}'", "ä🍐"),
        (r"'\65\0661'", "AB1"),
        ('"it\'s ä\\n\\"so\\""', 'it\'s ä\n"so"'),
        (r"'a\z   b'", "ab"),
    ],
)
def test_escapes_of_a_string_are_read(written, is_):
    assert read_lua(f"return {{ {written} }}") == [is_]


@pytest.mark.parametrize(("written", "told"), [(r"'\228'", "String is not UTF-8"), (r"'\256'", "more than a byte"), ("'a", "Unterminated")])
def test_a_string_that_is_none_is_refused(written, told):
    with pytest.raises(LuaDataError, match=told):
        read_lua(f"return {{ {written}")
