# Aethyrion Shield — fixes & additions

All changes preserve the existing obfuscation architecture. A new regression
suite (`tests/run_tests.py`) proves behaviour is preserved by running every
sample through many option combinations in a real Lua VM and comparing results
(3400+ checks pass; see below).

## Correctness bugs fixed (these could break a game's source)

1. **Junk / dead-code inserted after a terminal statement** (`blocks.py`)
   A filler statement could be spliced in right after a top-level `return`
   (also `break` / `continue`), which Lua forbids → `'end' expected` syntax
   error. Fixed: insertion points right after a chunk containing a depth-0
   `return`/`break`/`continue` are skipped. Handles terse one-line bodies like
   `local x = 1 return x` too.

2. **Token-gluing: a number glued to `..`** (`minify.py`)
   `5 .. x`, `0xFF .. x`, `3.5 .. x` rendered as `5..x` / `0xFF..x` / `3.5..x`,
   which Lua re-lexes as a malformed number. Fixed: `_needs_space` is now
   token-type aware (a NUMBER/RAW-number before a `.` gets a space) and the
   risky-pair table was widened to every operator the lexer can greedily glue.
   Identifiers ending in a digit (`part1.X`, `Vector3`) are unaffected.

3. **One-line (`--one-line`) block tracking** (`minify.py`)
   The single global `_pending_do` counter could be consumed by a `do` inside a
   nested function literal, desyncing frame tracking and dropping statement
   separators (merging statements). Rewritten to a per-function-frame model: a
   frame's own block stack reaching empty identifies that function's matching
   `end`, so a nested function's `do`/`end` can never consume an enclosing
   loop's pending `do`.

4. **`\u{XXXX}` unicode escapes corrupted** (`constants.py`, `luau_syntax.py`,
   `lexer.py`) — `"caf\u{e9}"` became `caf u{e9}`, and inside a backtick string
   `\u{48}` was mis-parsed as an interpolation hole `{48}`. Fixed: `\u{...}` is
   decoded to UTF-8 bytes, and a shared `skip_escape` keeps the lexer/splitter
   from mistaking the escape's `{` for a hole.

5. **Terse `... end <statement>` on one line** (`blocks.py`)
   `split_top_level_statements` only broke on newlines/`;`, so
   `if c then return 1 end return x` stayed one chunk and control-flow
   flattening then appended a state transition after the inner `return`
   (syntax error). Fixed: it now also splits after a depth-0 block `end` when a
   new statement follows — but never where `end` closes a function *value* used
   in a larger expression (`a and function() end or b`, IIFEs).

6. **`//` floor division** (`lexer.py`) — now recognised in stock-Lua mode too
   (was Luau-only), so 5.3+/Roblox-adjacent code isn't mis-lexed into `/ /`.

7. **Luau `for` loop-variable type annotations** (`luau_syntax.py`) —
   `for i: number = 1, n` / `for k: K, v: V in t` now have their annotations
   stripped (previously only `local` and function-parameter annotations were).

8. **Control-flow flattening safety** (`control_flow.py`) — refuses to flatten
   a body with duplicate hoisted names (only possible with `--no-rename-vars`),
   which would otherwise merge two shadowed locals into one binding.

9. **`tables.py` docstring** now a raw string (removes the `\d` SyntaxWarning).

## New: Roblox place/model support (`utils/roblox.py`)

- `python main.py Game.rbxlx` obfuscates **every embedded** Script /
  LocalScript / ModuleScript `Source` in a Roblox **XML** place/model
  (`.rbxlx` / `.rbxmx`), leaving all other structure byte-for-byte intact.
  Luau mode is forced on for embedded scripts.
- Binary `.rbxl` / `.rbxm` are detected and refused with instructions to
  re-save as XML (safe — the binary format isn't guessed at).

## New: regression test suite (`tests/`)

Run with `python tests/run_tests.py` (install `lupa` for the in-VM behavioural
checks; structural + regression checks run without it). Covers 19 plain-Lua and
6 Luau "game-shaped" scripts across the full option matrix, plus a targeted
regression test for every bug above and the Roblox pipeline.

## Note
`github_config.json` is intentionally **excluded** from this package (it held a
real token). Keep real tokens out of any shared archive; see `.gitignore`.

## New: GitHub version / update check

For publishing the tool publicly: on launch, `starter.bat` checks your public
GitHub repo and tells whoever's running it whether they're on the latest
version.

- **Single source of truth:** a plain-text `VERSION` file at the project root
  (now `2.0.0`). The obfuscation banner, the launcher's title/header, and the
  update check all read it — bump that one file to cut a release.
- **`check_version.py`** reads the local `VERSION` and fetches the latest from
  your repo's raw `VERSION` file
  (`https://raw.githubusercontent.com/OWNER/REPO/BRANCH/VERSION`). Read-only,
  public, **no token**. It prints one of: up to date / update available (with
  the releases link) / ahead (dev build) / not configured / couldn't reach
  GitHub — and **never blocks the launcher**: offline, repo not set up, GitHub
  down, or a missing/garbage VERSION file all just print a note and continue.
- **New settings** (in `aethyrion_settings.bat`, menu, defaults, and save):
  `UPDATE_CHECK` (on/off), `UPDATE_REPO` (owner/repo of your public repo),
  `UPDATE_BRANCH` (default `main`), `UPDATE_VERSION_PATH` (default `VERSION`).
  Menu adds **19** (toggle auto-check), **20** (set the repo), and **U** (check
  now). The version is shown in the window title and the settings header.

### To turn it on for your public repo
1. Put a `VERSION` file in the repo (it's already in this package).
2. In the launcher press **20** and enter your repo as `owner/repo` (e.g.
   `Fedxrxl/Aethyrion-Shield`), or set `UPDATE_REPO` in `aethyrion_settings.bat`.
3. Each release: bump the `VERSION` file and commit it. Older copies will see
   "UPDATE AVAILABLE" on next launch.
