"""
utils/minify.py
=================
The one and only place the final token stream gets turned back into
Lua source text. Every other pass in this project works at the token
level and never renders text itself, specifically so this module can be
the single place that guards against *token gluing*: naively
concatenating two tokens' text with nothing between them can silently
change what they mean (`return` + `x` -> `returnx`; two `-` tokens next
to each other -> `--`, a comment; `.` + `.` -> `..`, string concat; `[`
+ `[` -> `[[`, a long-string open; a NUMBER `5` + `..` -> `5..`, which Lua
re-lexes as the malformed number `5.` followed by `.`; and so on for every
multi-character Lua/Luau operator).

render() inserts a single space wherever that risk exists, and nowhere
else -- so the output stays compact but is always re-tokenizable back to
exactly the intended token sequence.
"""

from typing import List, Optional

from .lexer import Token

# Every two-character boundary that Lua/Luau's lexer would greedily glue
# into a single (longer) token if the two characters were emitted with
# nothing between them. A single space on such a boundary is always both
# necessary and sufficient to keep the original two-token reading.
#
# This is deliberately a *superset* of the operators this pipeline can
# actually emit adjacently (e.g. the `+=`-family and `//` are Luau-only
# compound operators that are normally single tokens already): an extra
# space on a boundary that could never really occur is harmless to both
# correctness and (negligibly) size, whereas a *missing* one is a
# silent miscompile. See `_needs_space` for the two non-pair rules
# (word+word, and NUMBER-then-dot) that a flat pair table can't express.
_RISKY_PAIRS = {
    "--", "..", "::", "==", "~=", "<=", ">=", "[[",
    "//", "/=", "+=", "-=", "*=", "%=", "^=",
}

# Same reasoning as blocks.py's _CONTINUATION_OPS/_CONTINUATION_KEYWORDS:
# none of these can ever legally be the first token of a new Lua
# statement, so a NEWLINE immediately followed by one of them was never a
# statement boundary to begin with -- just an expression continuing onto
# the next physical line (`x = a\n    or b()`). In one_line mode that
# newline must not become a `;` (which WOULD be a statement separator,
# splitting one statement into two broken fragments); it's dropped
# exactly like insignificant whitespace instead, same as a newline inside
# an open bracket already is.
_RENDER_CONTINUATION_OPS = {
    "+", "-", "*", "/", "//", "%", "^", "..",
    "==", "~=", "<=", ">=", "<", ">", ".", ":",
}
_RENDER_CONTINUATION_KEYWORDS = {"and", "or"}

# Mirror image, same reasoning as blocks.py's _TRAILING_CONTINUATION_*:
# a statement can also break across lines with the operator at the END
# of the first line instead (`x.Field =\n  cond\n  and a\n  or b`). The
# token after such a NEWLINE (`cond`, a NAME) looks like an ordinary
# statement start and isn't caught by the leading-token check above, but
# the token immediately BEFORE the NEWLINE (`=`) can never legally END a
# statement either, so it's just as reliable a signal on its own.
# `return` is deliberately excluded -- Lua treats a NEWLINE right after
# `return` as ending a bare return, not a continuation.
_RENDER_TRAILING_CONTINUATION_VALUES = {
    "+", "-", "*", "/", "//", "%", "^", "..",
    "==", "~=", "<=", ">=", "<", ">", ".", ":",
    "=", ",",
}
_RENDER_TRAILING_CONTINUATION_KEYWORDS = {"and", "or", "not"}

_OPENERS = {"(", "[", "{"}
_CLOSERS = {")", "]", "}"}
# Tokens that, at the start of a physical line, visually belong one
# indent level shallower than the block they close/continue.
_DEDENT_KEYWORDS = {"end", "until", "else", "elseif"}


def _next_significant_token(tokens: List[Token], start: int) -> Optional[Token]:
    for i in range(start, len(tokens)):
        if tokens[i].type not in ("SPACE", "NEWLINE"):
            return tokens[i]
    return None


def _prev_significant_token(tokens: List[Token], start: int) -> Optional[Token]:
    for i in range(start, -1, -1):
        if tokens[i].type not in ("SPACE", "NEWLINE"):
            return tokens[i]
    return None


def _is_word_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def _needs_space(prev: Optional[Token], cur: Token) -> bool:
    """Would emitting `prev` and `cur` back-to-back with nothing between
    them re-lex as something other than those two tokens? If so a single
    separating space is required.

    Takes whole Tokens (not just their text) so the NUMBER-then-dot rule
    can distinguish a numeric literal (`5` + `.` -> the malformed number
    `5.`) from an identifier that merely ends in a digit (`part1` + `.x`,
    which must stay glued -- Roblox code is full of `Vector3`, `part1`,
    `CFrame`, ... and spacing every `.field` on one would wreck both
    compactness and readability for no correctness gain)."""
    if prev is None:
        return False
    prev_text, text = prev.value, cur.value
    if not prev_text or not text:
        return False
    last, first = prev_text[-1], text[0]
    if _is_word_char(last) and _is_word_char(first):
        return True
    # A numeric literal immediately followed by a '.' (`5.`, `5..`,
    # `0xFF..`, `3.5..`): Lua's number lexer would try to extend the
    # literal, producing a malformed number. A RAW token whose text
    # happens to end in a digit (an injected integer constant) is guarded
    # the same way, defensively.
    if first == "." and (prev.type == "NUMBER" or
                         (prev.type == "RAW" and last.isdigit())):
        return True
    return (last + first) in _RISKY_PAIRS


class _Frame:
    """One function-literal frame's structural state (see render())."""
    __slots__ = ("bracket_depth", "blocks", "pending_do", "is_function")

    def __init__(self, is_function: bool):
        self.bracket_depth = 0
        self.blocks: List[str] = []   # open keyword blocks inside this frame
        self.pending_do = 0           # for/while headers awaiting their `do`
        self.is_function = is_function


def render(tokens: List[Token], collapse_blank_lines: bool = True,
           one_line: bool = False, indent: bool = False) -> str:
    """`one_line=True` flattens the whole file to a single physical
    line: every NEWLINE token becomes a `;` statement separator instead
    of a real newline (consecutive separators collapse to one, and none
    is ever emitted before the first real statement). `;` is always an
    unambiguous statement terminator in Lua, so -- unlike simply
    stripping newlines and relying on whitespace -- this can never
    trigger Lua's "ambiguous syntax" footgun (a line starting with `(`
    being parsed as continuing the previous statement).

    `indent=True` (ignored when one_line is set) re-indents the output by
    structural nesting depth: this is whitespace-only and can never change
    which tokens are emitted, so it is always behaviour-preserving. It is
    what `--no-minify` uses to produce a readable, properly-indented file
    rather than every statement flush against the left margin (the
    original source's own indentation is long gone by render time -- every
    earlier pass renames, scatters and restructures statements -- so the
    only sane indentation left to apply is one freshly derived from the
    final block structure).

    A RAW token's own text (the banner comment, a generated junk/dead-
    code/control-flow statement, ...) is rendered verbatim either way. The
    caller is responsible for making sure none of those contain a
    *literal* embedded newline when one_line is requested -- pipeline.py
    strips the header RAW tokens' trailing "\\n" and forces string
    encryption on (which removes the one real source of embedded newlines:
    long-bracket string literals) before calling this with one_line=True.

    Block structure is tracked per *function-literal frame*, not as one
    running count for the whole file. A `function() ... end` literal is
    routinely passed as a call argument or table value
    (`createButton("x", 1, function() ... end)`), so its whole body sits
    textually inside the outer call's still-open `(`. A single flat
    bracket counter would see that outer `(` as never closing for the
    whole function body, so every statement-separating NEWLINE inside the
    function (its own, unrelated statement sequence) would be mistaken for
    "inside a multi-line call/table literal" and silently dropped in
    one_line mode, merging arbitrary statements. So each `function`
    keyword pushes a fresh frame; a frame's own blocks stack reaching
    empty at an `end` is what identifies *that function's* matching `end`
    (and pops the frame) -- which is robust even when a `do`-block or
    another function literal sits inside the `for`/`while` header before
    the loop's own mandatory `do` (the frame model keeps each frame's
    `pending_do` strictly local, so a nested function's `do` can never
    consume an enclosing loop's pending `do`, and vice-versa)."""
    parts: List[str] = []
    prev: Optional[Token] = None   # previous emitted significant token
    prev_text = ""
    at_line_start = True
    blank_run = 0
    wrote_anything = False

    frames: List[_Frame] = [_Frame(is_function=False)]  # frame[0] = file level

    def total_depth() -> int:
        # Every non-base frame is itself one open `function` block; add
        # each frame's own open keyword-blocks and open brackets.
        d = len(frames) - 1
        for f in frames:
            d += len(f.blocks) + f.bracket_depth
        return d

    def apply_structure(t: Token) -> None:
        f = frames[-1]
        if t.type == "OP":
            if t.value in _OPENERS:
                f.bracket_depth += 1
            elif t.value in _CLOSERS and f.bracket_depth > 0:
                f.bracket_depth -= 1
            return
        if t.type != "KEYWORD":
            return
        v = t.value
        if v in ("for", "while"):
            f.blocks.append("other")
            f.pending_do += 1
        elif v == "do":
            if f.pending_do > 0:
                f.pending_do -= 1
            else:
                f.blocks.append("other")
        elif v in ("if", "repeat"):
            f.blocks.append("other")
        elif v == "function":
            frames.append(_Frame(is_function=True))
        elif v in ("end", "until"):
            cur = frames[-1]
            if cur.blocks:
                cur.blocks.pop()
            elif cur.is_function and len(frames) > 1:
                frames.pop()
            # else: a stray end/until against the base frame -- malformed
            # input; ignore rather than desync the (never-negative) depth.

    for idx, t in enumerate(tokens):
        if t.type in ("NEWLINE", "SPACE"):
            if t.type == "SPACE":
                if not at_line_start:
                    parts.append(" ")
                    prev_text = " "
                    prev = Token("SPACE", " ")
                continue
            if one_line:
                # A NEWLINE that fell inside a still-open (), [] or {} in
                # the CURRENT function frame was never a statement boundary
                # -- it's just leftover formatting from a multi-line table
                # constructor, call, or index expression. Converting it to
                # ';' would insert an invalid empty field/argument. So drop
                # it, exactly as if it were ordinary insignificant
                # whitespace -- _needs_space still guards the next token.
                if frames[-1].bracket_depth > 0:
                    continue
                # Likewise, a NEWLINE immediately followed by a token that
                # can only ever be an expression *continuation* (a binary
                # operator, `and`/`or`, or a suffix marker `.`/`:`) was
                # never a statement boundary either.
                nxt = _next_significant_token(tokens, idx + 1)
                if nxt is not None and (
                    nxt.value in _RENDER_CONTINUATION_OPS
                    or (nxt.type == "KEYWORD" and nxt.value in _RENDER_CONTINUATION_KEYWORDS)
                ):
                    continue
                # And the mirror case: the token immediately before this
                # NEWLINE (e.g. a trailing `=`) can never legally end a
                # statement either, regardless of what follows.
                prv = _prev_significant_token(tokens, idx - 1)
                if prv is not None and (
                    prv.value in _RENDER_TRAILING_CONTINUATION_VALUES
                    or (prv.type == "KEYWORD" and prv.value in _RENDER_TRAILING_CONTINUATION_KEYWORDS)
                ):
                    continue
                if wrote_anything and prev_text not in ("", ";"):
                    parts.append(";")
                    prev_text = ";"
                    prev = Token("OP", ";")
                continue
            if at_line_start:
                blank_run += 1
                if collapse_blank_lines and blank_run > 1:
                    continue
            else:
                blank_run = 0
            parts.append("\n")
            prev_text = "\n"
            prev = None
            at_line_start = True
            continue

        text = t.value
        if text == "":
            continue

        # Indentation (whitespace only; never changes token content).
        if indent and not one_line and at_line_start:
            level = total_depth()
            if (t.type == "KEYWORD" and t.value in _DEDENT_KEYWORDS) or \
               (t.type == "OP" and t.value in _CLOSERS):
                level = max(0, level - 1)
            if level:
                pad = "    " * level
                parts.append(pad)
                # Count the pad as "already spaced" so _needs_space below
                # doesn't also try to separate from the previous newline.
                prev_text = " "

        if _needs_space(prev, t):
            parts.append(" ")
        parts.append(text)
        prev = t
        prev_text = text
        at_line_start = False
        wrote_anything = True

        apply_structure(t)

    return "".join(parts)
