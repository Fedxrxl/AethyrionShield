<h1 align="center">Aethyrion Shield</h1>

<p align="center">
  <b>A fast, ready-to-use Lua / Luau (ROBLOX) Script protector.</b><br>
  Aethyrion Shield compiles your game scripts into a working-but-unreadable form —
  renaming, encrypting, scrambling and restructuring them — so your code keeps doing
  exactly what it did, while being far harder for anyone to steal, read, or reuse.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.8%2B-blue" alt="Python 3.8+">
  <img src="https://img.shields.io/badge/dependencies-none%20(stdlib%20only)-brightgreen" alt="No dependencies">
  <img src="https://img.shields.io/badge/target-Lua%205.1%2B%20%2F%20Luau-9cf" alt="Lua 5.1+ / Luau">
</p>

---

## What it does

Aethyrion Shield takes a `.lua` / `.luau` file (or a whole Roblox XML place/model) and
applies a stack of **behaviour-preserving** transformations:

- **Renames** local variables, parameters and file-defined functions to meaningless names.
- **Encrypts / re-encodes** string literals so no readable text is left in the file.
- **Obfuscates numbers** into equivalent arithmetic expressions.
- **Rewrites table/field access** (`obj.Field` → encrypted `obj["…"]`).
- **Injects junk statements and dead-code blocks** that can never run.
- **Flattens control flow** of functions into a state machine.
- **Routes functions through a dispatch table** so names and definitions aren't linked.
- **Minifies** (or one-lines) the result.

Everything is designed so the output **runs identically to the original** — see
[Tests](#tests).

> It targets **Lua 5.1+ and Luau**. For Roblox, use `--luau` (the launcher turns this on
> for you, and it's forced on for scripts inside Roblox files).

---

## Requirements

- **Python 3.8 or newer** — that's it.
- **No packages to install.** The tool uses only the Python standard library.
  (`lupa` is used *only* by the optional test suite, never by the tool itself.)

---

## Quick start (Windows) — `starter.bat`

The easiest way to use it. **Put `starter.bat` in the same folder as `main.py` and
double-click it.** It will:

1. Find a working Python (`py` / `python` / `python3`) and check it's 3.8+.
2. Install anything in `requirements.txt` *if* one exists (there isn't one — nothing to install).
3. Load your settings from `aethyrion_settings.bat` (your last run's choices).
4. **Check your GitHub repo for a newer version** (see [Update check](#update-check)).
5. Show a menu where you can toggle **every** option on/off — no flags to memorize.
6. Ask for your input file — any drive, full path, relative path, quoted, or drag-and-dropped.
7. Run `main.py` with the matching flags, and (optionally) push the result to GitHub.

Your choices are saved back to `aethyrion_settings.bat`, so next time starts where you
left off.

---

## Command-line usage

```bash
# Basic:  obfuscate a file -> ./output/<name>_obf.lua
python main.py input.lua

# Choose the output path yourself:
python main.py input.lua -o output.lua

# Roblox / Luau source:
python main.py input.luau --luau -o protected.luau

# A whole Roblox place or model (every embedded script is protected):
python main.py MyGame.rbxlx -o MyGame_protected.rbxlx
```

> On Windows you may need `py main.py …` or `python main.py …` instead of `python3`.
> Output defaults to `./output/<name>_obf.lua` if you don't pass `-o`.

### Every transformation is ON by default; switch off what you don't want.

| Option | Default | What it does |
|---|---|---|
| `input` | *(required)* | Path to the `.lua` / `.luau` file — or a Roblox `.rbxlx` / `.rbxmx` place/model. |
| `-o`, `--output PATH` | `./output/<name>_obf.lua` | Where to write the result. |
| `--no-rename-vars` | off | Don't rename local variables / parameters. |
| `--no-rename-functions` | off | Don't rename functions defined in this file. |
| `--no-strings` | off | Don't re-encode string literals (keep them readable). |
| `--no-numbers` | off | Don't obfuscate numeric literals. |
| `--no-tables` | off | Don't rewrite table/field access to encrypted bracket form. |
| `--rename-keys` | off *(opt-in)* | Also **rename** table keys — but only for local tables it can *prove* are never passed out, iterated, or indexed dynamically (Roblox Instance properties are always left alone). Safe, just conservative. |
| `--junk N` | `4` | Junk statements inserted per block (`0` disables). |
| `--dead-code N` | `2` | Dead-code blocks injected per block (`0` disables). |
| `--no-flatten` | off | Don't flatten control flow into a state machine. |
| `--no-closures` | off | Don't route file-level functions through a dispatch table. |
| `--no-minify` | off | Keep line breaks and re-indent the output (readable instead of compact). |
| `--no-banner` | off | Don't add the protection banner comment at the top. |
| `--one-line` | off | Flatten the entire output to a single physical line (`;`-separated; implies string encryption). |
| `--luau` | off | Parse **Luau** (Roblox) syntax: `+=` & friends, `continue`, string interpolation `` `…{expr}…` ``, type annotations/generics, `::` casts, `type`/`export type` aliases. Type info is stripped (Luau erases it at runtime); interpolation & if-expressions are rewritten to plain Lua. |
| `--seed N` | random | Fix the RNG seed for reproducible output. |
| `--quiet` | off | Suppress the stage-by-stage report on stdout. |
| `--github OWNER/REPO` | — | After obfuscating, push the result to this repo (needs `--file`; see below). |
| `--file PATH` | — | Destination path **inside** the repo (e.g. `scripts/out.lua`). Must be relative, no `..`. |
| `--github-config PATH` | `github_config.json` | Path to the GitHub config JSON. |
| `--github-message MSG` | auto | Commit message for the push. |
| `--github-dry-run` | off | Validate everything and report what *would* happen, without pushing. |

Example with several flags:

```bash
python main.py Plants.luau --luau --junk 24 --dead-code 8 --seed 42 -o out/Plants.luau
```

---

## Roblox place / model files

Point `main.py` at a Roblox **XML** file and it obfuscates **every** embedded
`Script` / `LocalScript` / `ModuleScript` in place, leaving all other structure
(instances, properties, references) byte-for-byte intact:

```bash
python main.py MyGame.rbxlx -o MyGame_protected.rbxlx
```

- Supported: `.rbxlx` (place) and `.rbxmx` (model) — the human-readable XML formats.
  (Luau mode is forced on for the embedded scripts.)
- **Binary** `.rbxl` / `.rbxm` are detected and **refused with instructions** — re-save
  from Studio as *Roblox XML* (`File → Save to File As → *.rbxlx`), then run the tool on that.

---

## GitHub auto-push *(optional)*

You can have the obfuscated result pushed straight to a file in a GitHub repo.

1. Copy `github_config.example.json` to `github_config.json`, put in a real
   personal access token, and list the repos you allow in `allowed_repos`.
2. `chmod 600 github_config.json` — the tool refuses to read a config that other
   users can read.
3. Run with `--github OWNER/REPO --file path/in/repo.lua` (the repo must be in
   `allowed_repos`, or the push is refused).

> **Never commit `github_config.json`** — it holds a real token. A `.gitignore`
> is included that already excludes it.

---

## Update check

When published to a public repo, the launcher checks whether whoever's running it
is on the latest version:

- The version lives in one file: **`VERSION`** (plain text) at the project root.
  The obfuscation banner, the launcher title and the update check all read it —
  bump that one file to cut a release.
- On launch, `starter.bat` fetches the `VERSION` file from the public repo and
  compares. It's a **read-only, public, token-free** request and it **never blocks**
  the tool: offline / not set up / GitHub down all just print a short note and continue.
- Configure it in the launcher menu (**19** toggle, **20** set repo) or in
  `aethyrion_settings.bat`:

  ```bat
  set "UPDATE_CHECK=ON"
  set "UPDATE_REPO=Fedxrxl/AethyrionShield"
  set "UPDATE_BRANCH=main"
  set "UPDATE_VERSION_PATH=VERSION"
  ```

You can also check from the command line:

```bash
python check_version.py Fedxrxl/AethyrionShield main VERSION
```

---

## Tests

A full regression suite ships in `tests/`:

```bash
python tests/run_tests.py          # full suite
python tests/run_tests.py -q       # summary only
```

It obfuscates a corpus of game-shaped scripts under many option combinations and
**runs the result in a real Lua VM, comparing output to the original** — plus
targeted regression tests and the Roblox pipeline. The behavioural (in-VM) checks
need `pip install lupa`; without it, the structural + regression checks still run.

---

## Notes

- Obfuscation protects against casual reading and copying. It is **not** encryption —
  a determined attacker with enough effort can still reverse engineer any client-side code.
- Don't rely on renaming for anything that must stay externally reachable by name
  (e.g. a `ModuleScript`'s returned table keys are preserved; names referenced via
  `getfenv`/`_G`/strings are not something any renamer can track).
