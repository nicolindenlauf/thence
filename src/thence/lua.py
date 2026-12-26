"""Strict reader for Lua data modules, as wikis serve them (MediaWiki's `Module:` pages, with `?action=raw`).

Only the subset of Lua that data modules use is accepted: one `return` of a table
literal containing strings, numbers, booleans, nil and nested tables, plus comments.
Anything else (variables, function calls, operators other than a leading minus) raises
LuaDataError instead of being guessed at, so a change in a module's format fails loudly.

Tables become dicts when every field has a key and lists when every field is
positional. Lua allows mixing both in one table; data modules don't, so that is an
error too. A repeated key keeps its last value, as in Lua.
"""

import re

_NUMBER = re.compile(r"0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# An assignment after a name: "=", not "==".
_ASSIGNS = re.compile(r"[ \t]*=(?!=)")
_LONG_BRACKET = re.compile(r"\[(=*)\[")
# What stands for itself in a string.
_PLAIN = re.compile(r"[^\"'\\\n]+|[\"']")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "\\": "\\", '"': '"', "'": "'", "\n": "\n"}
_KEYWORDS = {"true": True, "false": False, "nil": None}
# The only non-literal value data modules use: Lua's infinity constant (e.g. FireRate = math.huge).
_HUGE = "math.huge"


class LuaDataError(ValueError):
    pass


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0

    # -- helpers ---------------------------------------------------------------

    def error(self, message: str) -> LuaDataError:
        line = self.text.count("\n", 0, self.pos) + 1
        return LuaDataError(f"{message} (line {line})")

    def skip_space(self) -> None:
        text = self.text
        while self.pos < len(text):
            char = text[self.pos]
            if char in " \t\r\n":
                self.pos += 1
            elif text.startswith("--", self.pos):
                self.pos += 2
                long = _LONG_BRACKET.match(text, self.pos)
                if long:
                    end = text.find("]" + long.group(1) + "]", long.end())
                    if end == -1:
                        raise self.error("Unterminated block comment")
                    self.pos = end + len(long.group(1)) + 2
                else:
                    end = text.find("\n", self.pos)
                    self.pos = len(text) if end == -1 else end + 1
            else:
                return

    def peek(self) -> str:
        self.skip_space()
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def expect(self, token: str) -> None:
        self.skip_space()
        if not self.text.startswith(token, self.pos):
            raise self.error(f"Expected {token!r}")
        self.pos += len(token)

    # -- grammar ---------------------------------------------------------------

    def parse_module(self):
        self.skip_space()
        name = _NAME.match(self.text, self.pos)
        if not name or name.group() != "return":
            raise self.error("Expected the module to start with 'return'")
        self.pos = name.end()
        value = self.parse_value()
        self.skip_space()
        if self.pos != len(self.text):
            raise self.error("Unexpected content after the returned value")
        return value

    def parse_value(self):
        char = self.peek()
        if char == "{":
            return self.parse_table()
        if char in "\"'":
            return self.parse_string()
        if char == "[" and _LONG_BRACKET.match(self.text, self.pos):
            return self.parse_long_string()
        if char == "-":
            self.pos += 1
            return -self.parse_number()
        if char.isdigit() or char == ".":
            return self.parse_number()
        if self.text.startswith(_HUGE, self.pos):
            self.pos += len(_HUGE)
            return float("inf")
        name = _NAME.match(self.text, self.pos)
        if name and name.group() in _KEYWORDS:
            self.pos = name.end()
            return _KEYWORDS[name.group()]
        raise self.error("Expected a value (table, string, number, true, false or nil)")

    def parse_number(self):
        self.skip_space()
        if self.text.startswith(_HUGE, self.pos):
            self.pos += len(_HUGE)
            return float("inf")
        match = _NUMBER.match(self.text, self.pos)
        if not match:
            raise self.error("Expected a number")
        self.pos = match.end()
        raw = match.group()
        if raw[:2].lower() == "0x":
            return int(raw, 16)
        if any(c in raw for c in ".eE"):
            return float(raw)
        return int(raw)

    def parse_string(self) -> str:
        """A string is bytes to Lua, and its escapes can be some of a character each: "\\195\\164" is an "ä"."""
        quote = self.text[self.pos]
        self.pos += 1
        parts: list[bytes] = []
        text = self.text
        while True:
            if self.pos >= len(text):
                raise self.error("Unterminated string")
            char = text[self.pos]
            if char == quote:
                self.pos += 1
                try:
                    return b"".join(parts).decode()
                except UnicodeDecodeError:
                    raise self.error("String is not UTF-8") from None
            if char == "\n":
                raise self.error("Unescaped line break in string")
            if (plain := _PLAIN.match(text, self.pos)) is not None:
                parts.append(plain.group().encode())
                self.pos = plain.end()
                continue
            self.pos += 1
            esc = text[self.pos] if self.pos < len(text) else ""
            if esc in _ESCAPES:
                parts.append(_ESCAPES[esc].encode())
                self.pos += 1
            elif esc == "x":
                parts.append(bytes.fromhex(text[self.pos + 1 : self.pos + 3]))
                self.pos += 3
            elif esc == "z":
                self.pos += 1
                while self.pos < len(text) and text[self.pos] in " \t\r\n":
                    self.pos += 1
            elif esc == "u":
                end = text.index("}", self.pos)
                parts.append(chr(int(text[self.pos + 2 : end], 16)).encode())
                self.pos = end + 1
            elif esc.isdigit():
                # Decimal escape: up to three digits (\65 is "A"), and no more than a byte.
                end = self.pos
                while end < len(text) and end - self.pos < 3 and text[end].isdigit():
                    end += 1
                if (byte := int(text[self.pos : end])) > 255:
                    raise self.error(f"Escape sequence \\{byte} is more than a byte")
                parts.append(bytes([byte]))
                self.pos = end
            else:
                raise self.error(f"Unknown escape sequence \\{esc}")

    def parse_long_string(self) -> str:
        match = _LONG_BRACKET.match(self.text, self.pos)
        assert match is not None
        closing = "]" + match.group(1) + "]"
        end = self.text.find(closing, match.end())
        if end == -1:
            raise self.error("Unterminated long string")
        value = self.text[match.end() : end]
        self.pos = end + len(closing)
        # Lua drops a line break directly after the opening bracket.
        return value.removeprefix("\n")

    def parse_table(self):
        self.expect("{")
        keyed: dict = {}
        positional: list = []
        while self.peek() != "}":
            char = self.peek()
            if char == "[" and not _LONG_BRACKET.match(self.text, self.pos):
                self.pos += 1
                key = self.parse_value()
                self.expect("]")
                self.expect("=")
                self.store(keyed, key, self.parse_value())
            else:
                name = _NAME.match(self.text, self.pos)
                if name and name.group() not in _KEYWORDS and _ASSIGNS.match(self.text, name.end()):
                    self.pos = name.end()
                    self.expect("=")
                    self.store(keyed, name.group(), self.parse_value())
                else:
                    positional.append(self.parse_value())
            if self.peek() in ",;":
                self.pos += 1
            elif self.peek() != "}":
                raise self.error("Expected ',' or '}' after a table field")
        self.expect("}")
        if keyed and positional:
            raise self.error("Table mixes keyed and positional fields")
        return keyed if keyed else positional

    def store(self, table: dict, key, value) -> None:
        # A repeated key is valid Lua (the last value wins). Wiki modules occasionally
        # contain one by mistake, and the wiki renders them fine, so do the same.
        table[key] = value


def read_lua(text: str):
    """The data of a Lua data module (`return { ... }`), as Python values."""
    return _Parser(text).parse_module()
