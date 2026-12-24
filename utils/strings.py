"""
utils/strings.py
==================
String-literal obfuscation: every quoted string (`"..."`/`'...'`) and
every long-bracket string (`[[ ... ]]`, `[==[ ... ]==]`, ...) in the token
stream is rewritten to an ordinary quoted string spelling the exact same
bytes as `\\ddd` decimal escapes (see constants.encode_literal), so no
printable string content survives a static read of the obfuscated
output.

This is a plain re-encoding, not encryption -- no decoder function is
involved or needed, and anyone who reads the raw escape sequence can
convert it back to text by hand. It only raises the bar against a quick
visual skim of the file; see constants.encode_literal's docstring for
the full reasoning. Use constants.encode_call instead (keeping a shared
runtime decoder) if real resistance to deliberate, automated recovery
matters more than dropping the decoder dependency.

Long-bracket strings get the same treatment as quoted ones *only* when
the caller intends to flatten the file to fewer/no embedded newlines
(one_line passes elsewhere) or simply wants every string rewritten
uniformly -- their content can include literal embedded newlines, which
survive fine either way since we only ever re-emit them inside an escaped
Lua string literal (`\\NNN` sequences), never as raw bytes.
"""

from typing import List

from .lexer import Token, _LONG_OPEN_RE
from .constants import lua_unescape, lua_unescape_long, encode_literal


def encrypt_strings(tokens: List[Token]) -> int:
    """Mutates STRING/LONGSTRING tokens in place, turning each into a
    STRING token spelling the same bytes as `\\ddd` decimal escapes.
    Returns the number of literals rewritten. Does not touch comments
    (callers strip those earlier)."""
    count = 0
    for t in tokens:
        if t.type == "STRING":
            raw = lua_unescape(t.value)
            t.value = encode_literal(raw)
            count += 1
        elif t.type == "LONGSTRING":
            raw = lua_unescape_long(t.value, _LONG_OPEN_RE)
            t.value = encode_literal(raw)
            t.type = "STRING"
            count += 1
    return count
