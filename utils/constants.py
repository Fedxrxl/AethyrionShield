"""
utils/constants.py
====================
Shared runtime-decryption engine used by every pass that needs to hide a
constant value (string literals, long-bracket strings, table/field keys,
and -- indirectly -- the little numeric helper expressions mathematics.py
builds). Centralising this means every encrypted piece of data in the
output is decoded by the exact same injected Lua helper function, using
one shared per-run key, instead of each pass rolling its own scheme.

Decoding scheme: each byte is shifted by a fixed key (mod 256) at encode
time, and shifted back at decode time. Simple, fast, and (crucially)
trivial to verify round-trips for any byte sequence -- which matters more
here than cryptographic strength, since the real goal is to keep a quick
static read of the file from showing the literal string/key text.
"""

from typing import Optional

DECODER_NAME = "__sdec"

_SIMPLE_ESCAPES = {
    "a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11,
    "\\": 92, '"': 34, "'": 39, "\n": 10,
}


def lua_unescape(literal: str) -> bytes:
    """Decode a Lua *quoted* string token (including its surrounding
    quotes) into the raw bytes it represents."""
    body = literal[1:-1]
    out = bytearray()
    i, n = 0, len(body)
    while i < n:
        c = body[i]
        if c != "\\":
            out.extend(c.encode("utf-8"))
            i += 1
            continue
        i += 1
        if i >= n:
            break
        e = body[i]
        if e in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[e])
            i += 1
        elif e == "z":
            i += 1
            while i < n and body[i] in " \t\n\r":
                i += 1
        elif e == "x":
            out.append(int(body[i + 1:i + 3], 16))
            i += 3
        elif e == "u":
            # Lua 5.3+/Luau `\u{XXXX}` unicode codepoint escape. Decode to
            # the codepoint and re-emit as its UTF-8 bytes, so the escape
            # survives string re-encoding instead of being mangled into a
            # literal `u{...}` (which it would be if this fell through to
            # the generic "unknown escape" branch below). Common in Roblox
            # scripts (emoji, accented text).
            j = i + 1
            if j < n and body[j] == "{":
                close = body.find("}", j)
                if close != -1:
                    hexdigits = body[j + 1:close]
                    try:
                        cp = int(hexdigits, 16)
                        out.extend(chr(cp).encode("utf-8"))
                    except (ValueError, OverflowError):
                        out.extend(("u" + body[j:close + 1]).encode("utf-8"))
                    i = close + 1
                else:
                    out.extend("u".encode("utf-8"))
                    i += 1
            else:
                out.extend("u".encode("utf-8"))
                i += 1
        elif e.isdigit():
            j, num = i, ""
            while j < n and body[j].isdigit() and len(num) < 3:
                num += body[j]
                j += 1
            out.append(int(num) % 256)
            i = j
        else:
            out.extend(e.encode("utf-8"))
            i += 1
    return bytes(out)


def lua_unescape_long(literal: str, long_open_re) -> bytes:
    """Decode a Lua *long-bracket* string token (`[[ ... ]]` / `[==[ ... ]==]`)
    into its raw byte content. Long strings have no escape sequences --
    content is verbatim -- but a single leading newline immediately after
    the opening bracket is skipped per the Lua spec."""
    m = long_open_re.match(literal)
    eq = m.group(1)
    open_len = m.end()
    close_pat = "]" + eq + "]"
    body = literal[open_len: len(literal) - len(close_pat)]
    if body.startswith("\n"):
        body = body[1:]
    return body.encode("utf-8")


def decoder_source(key: int, name: str = DECODER_NAME) -> str:
    return (
        f"local function {name}(s) "
        f"local t={{}} "
        f"for i=1,#s do t[i]=string.char((string.byte(s,i)-{key})%256) end "
        f"return table.concat(t) end\n"
    )


def encode_call(raw: bytes, key: int, name: str = DECODER_NAME) -> str:
    """Return the full Lua source text of a call to the decoder that
    reproduces `raw` at runtime -- this is what replaces a plaintext
    string/field-key literal in the token stream."""
    escaped = "".join("\\%03d" % ((b + key) % 256) for b in raw)
    return f'{name}("{escaped}")'


def encode_literal(raw: bytes) -> str:
    """Return a plain Lua string-literal (quotes included) spelling the
    exact same bytes as `raw`, written as `\\ddd` decimal escapes instead
    of printable characters, with no shift and no decoder call.

    This is NOT encryption -- `\\065` is read by Lua's own lexer as the
    literal byte 65 ('A'), the instant the source is parsed, with no
    function involved. Anyone looking at the raw escape sequence can
    convert it back by hand (or with any ASCII table) without running
    anything. Its only purpose is to avoid printable string constants
    sitting in the file as obviously-readable text, and to drop the
    runtime decoder function and its call overhead entirely; it provides
    no real protection against a deliberate attempt to recover the
    string, unlike `encode_call`'s shifted bytes above, which do require
    actually reversing the transform.
    """
    escaped = "".join("\\%03d" % b for b in raw)
    return f'"{escaped}"'
