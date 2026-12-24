"""
utils/pipeline.py
===================
Wires every obfuscation pass together in a fixed, safe order and builds a
detailed, human-readable report of what happened at each stage -- this is
what main.py prints so a user can actually see what was done to their
file, not just get a changed file back with no explanation.

Pipeline order (why it's this order):
  1. tokenize + strip comments
  2. rename variables AND functions (must run first: every later pass
     that hoists or indirects a declaration relies on post-rename names
     already being unique across the whole file)
  2b. (optional, --rename-keys) rename verifiably-safe local table keys
      -- must run before string encryption (needs to read plain STRING
      token content) and before step 5's dot->bracket rewrite (needs
      plain `.field` syntax still intact)
  3. encrypt strings / obfuscate numbers (simple in-place value swaps)
  4. drop SPACE tokens (no longer needed; simplifies pattern-matching in
     every structural pass from here on)
  5. obfuscate table/field access
  6. insert junk instructions, then dead-code blocks (scattered at file
     level and inside every top-level function body)
  7. flatten control flow of each top-level function body (run after
     junk/dead-code so the extra filler statements get scrambled into
     the state machine too)
  8. closure-obfuscate (route file-level function definitions through a
     shared dispatch table) -- runs last because its header-matching
     patterns are unaffected by anything that came before
  9. render to text (utils/minify.py)
"""

import random
from dataclasses import dataclass, field
from typing import List, Optional

from .lexer import tokenize, Token
from .namegen import NameGenerator
from . import renamer
from . import strings as strings_mod
from . import mathematics
from . import tables as tables_mod
from . import junk as junk_mod
from . import dead_code as dead_code_mod
from . import control_flow
from . import closures as closures_mod
from . import minify
from . import luau_syntax

def _load_version() -> str:
    """Single source of truth for the version string: the plain-text
    `VERSION` file at the project root. This is the exact same file the
    update checker fetches from GitHub to compare against, so bumping that
    one file updates the banner, the `--version`/startup display, AND what
    a published release reports -- they can never drift apart. Falls back
    to a baked-in default if the file is somehow missing."""
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            v = fh.read().strip().splitlines()[0].strip() if fh else ""
        return v or "2.0.0"
    except OSError:
        return "2.0.0"


VERSION = _load_version()
BANNER = f"--[[ v{VERSION} This file is protected by Aethyrion Shield ]]\n"


@dataclass
class ObfuscateOptions:
    rename_vars: bool = True
    rename_functions: bool = True
    encode_strings: bool = True
    obfuscate_numbers: bool = True
    obfuscate_tables: bool = True
    junk_count: int = 4
    dead_code_count: int = 2
    flatten: bool = True
    closures: bool = True
    minify: bool = True
    banner: bool = True
    one_line: bool = False
    luau: bool = False
    rename_table_keys: bool = False
    seed: Optional[int] = None


@dataclass
class ObfuscateReport:
    lines: List[str] = field(default_factory=list)
    variables_renamed: dict = field(default_factory=dict)
    functions_renamed: dict = field(default_factory=dict)
    strings_encrypted: int = 0
    numbers_obfuscated: int = 0
    table_keys_obfuscated: int = 0
    table_keys_renamed: int = 0
    junk_inserted: int = 0
    dead_code_inserted: int = 0
    functions_flattened: int = 0
    functions_flatten_skipped: int = 0
    closures_converted: int = 0
    input_bytes: int = 0
    output_bytes: int = 0

    def add(self, line: str):
        self.lines.append(line)

    def render(self) -> str:
        return "\n".join(self.lines)


def obfuscate(source: str, opts: ObfuscateOptions) -> "tuple[str, ObfuscateReport]":
    report = ObfuscateReport()
    report.input_bytes = len(source.encode("utf-8"))
    rng = random.Random(opts.seed)
    namegen = NameGenerator(rng)

    if opts.one_line and not opts.encode_strings:
        # A long-bracket string literal (`[[ ... ]]`) can contain a real,
        # literal embedded newline as DATA. There is no way to flatten
        # the file to one physical line while such a thing survives
        # un-encrypted, so one_line silently implies string encryption
        # regardless of what was asked for -- this is reported below so
        # it's never a silent surprise.
        opts.encode_strings = True
        report.add("[note] --one-line requires string rewriting (to remove any literal "
                    "embedded newlines inside long-bracket strings) -- enabling it")

    report.add("[1/9] Tokenizing source...")
    raw = tokenize(source, luau=opts.luau)
    report.add(f"      -> {len(raw)} raw tokens")

    raw = [t for t in raw if t.type != "COMMENT"]

    if opts.luau:
        report.add("[1b/9] Desugaring Luau-only syntax...")
        before = len(raw)
        raw = luau_syntax.desugar_luau(raw)
        report.add(f"      -> type annotations/generics/casts/type-alias statements "
                    f"stripped (erased at runtime in Luau anyway); string interpolation "
                    f"and if-expressions rewritten to plain Lua-shaped forms so every "
                    f"later pass sees ordinary syntax ({before} -> {len(raw)} tokens)")

    report.add("[2/9] Renaming variables & functions...")
    sig = [t for t in raw if t.type not in ("SPACE", "NEWLINE")]
    rr = renamer.rename_identifiers(
        sig, rng, namegen,
        rename_vars=opts.rename_vars,
        rename_functions=opts.rename_functions,
    )
    report.variables_renamed = rr.variables_renamed
    report.functions_renamed = rr.functions_renamed
    if opts.rename_vars:
        report.add(f"      -> {len(rr.variables_renamed)} local variable(s)/parameter(s) renamed")
        for old, new in list(rr.variables_renamed.items())[:25]:
            report.add(f"           {old}  ->  {new}")
        if len(rr.variables_renamed) > 25:
            report.add(f"           ... and {len(rr.variables_renamed) - 25} more")
    else:
        report.add("      -> variable renaming disabled")
    if opts.rename_functions:
        report.add(f"      -> {len(rr.functions_renamed)} function(s) defined in this file renamed")
        for old, new in rr.functions_renamed.items():
            report.add(f"           {old}  ->  {new}")
        report.add("      -> functions only referenced, never defined here (print, "
                    "string.format, ...), are left untouched -- they can't be renamed safely")
    else:
        report.add("      -> function renaming disabled")

    tokens = raw  # same Token objects as `sig`; mutations above are already visible here

    if opts.rename_table_keys:
        report.add("[2b/9] Renaming verifiably-safe local table keys...")
        n = tables_mod.rename_safe_keys(tokens, namegen)
        report.table_keys_renamed = n
        report.add(f"      -> {n} key(s) actually renamed (tables that are ever passed "
                    f"elsewhere, iterated, or indexed dynamically -- including any Roblox "
                    f"Instance -- are left completely alone, on purpose)")
    else:
        report.add("[2b/9] Table-key renaming disabled (opt in with --rename-keys)")

    if opts.encode_strings:
        report.add("[3/9] Rewriting string literals as decimal escapes...")
        n = strings_mod.encrypt_strings(tokens)
        report.strings_encrypted = n
        report.add(f"      -> {n} string literal(s) rewritten (no decoder needed)")
    else:
        report.add("[3/9] String encryption disabled")

    if opts.obfuscate_numbers:
        report.add("[4/9] Obfuscating numeric literals...")
        n = mathematics.obfuscate_numbers(tokens, rng)
        report.numbers_obfuscated = n
        report.add(f"      -> {n} integer literal(s) replaced with equivalent expressions")
    else:
        report.add("[4/9] Number obfuscation disabled")

    # From here on we no longer need SPACE tokens; dropping them now
    # simplifies every remaining structural pass's pattern matching.
    tokens = [t for t in tokens if t.type != "SPACE"]

    if opts.obfuscate_tables:
        report.add("[5/9] Obfuscating table/field access...")
        n = tables_mod.obfuscate_tables(tokens, rng)
        report.table_keys_obfuscated = n
        report.add(f"      -> {n} dot-field access(es)/table key(s) rewritten to encrypted bracket form")
    else:
        report.add("[5/9] Table obfuscation disabled")

    report.add("[6/9] Inserting junk instructions & dead code...")
    if opts.junk_count > 0:
        n_junk = junk_mod.insert_junk(tokens, rng, namegen, opts.junk_count)
    else:
        n_junk = 0
    report.junk_inserted = n_junk
    if opts.dead_code_count > 0:
        n_dead = dead_code_mod.insert_dead_code(tokens, rng, namegen, opts.dead_code_count)
    else:
        n_dead = 0
    report.dead_code_inserted = n_dead
    report.add(f"      -> {n_junk} junk statement(s) inserted")
    report.add(f"      -> {n_dead} dead-code block(s) injected")

    if opts.flatten:
        report.add("[7/9] Flattening control flow of top-level function bodies...")
        flat, skip = control_flow.flatten_control_flow(tokens, rng, namegen)
        report.functions_flattened = flat
        report.functions_flatten_skipped = skip
        report.add(f"      -> {flat} function body/bodies flattened into a state machine")
        if skip:
            report.add(f"      -> {skip} skipped (too small, or contain goto/label/break "
                        f"that a synthetic loop could change the meaning of)")
    else:
        report.add("[7/9] Control-flow flattening disabled")

    if opts.closures:
        report.add("[8/9] Routing file-level functions through a closure dispatch table...")
        n = closures_mod.apply_closures(tokens, rng, namegen, rr.global_function_names)
        report.closures_converted = n
        report.add(f"      -> {n} function(s) moved behind one shared dispatch table")
    else:
        report.add("[8/9] Closure obfuscation disabled")

    header_tokens: List[Token] = []
    if opts.banner:
        banner_text = BANNER.rstrip("\n") if opts.one_line else BANNER
        header_tokens.append(Token("RAW", banner_text))
        if opts.one_line:
            header_tokens.append(Token("NEWLINE", "\n"))
    report.add("[9/9] Rendering final output...")
    final_tokens = header_tokens + tokens
    out_text = minify.render(
        final_tokens,
        collapse_blank_lines=opts.minify,
        one_line=opts.one_line,
        # When minification is off, re-indent by structural depth so the
        # output is readable instead of flush-left (the original source's
        # own indentation is long gone by now -- every pass above renames
        # and restructures statements -- so this is derived fresh from the
        # final block structure; it is whitespace-only and never changes
        # behaviour). Ignored when one_line is set.
        indent=not opts.minify,
    )
    report.output_bytes = len(out_text.encode("utf-8"))
    report.add(f"      -> {report.output_bytes} bytes written "
                f"(input was {report.input_bytes} bytes)")

    return out_text, report
