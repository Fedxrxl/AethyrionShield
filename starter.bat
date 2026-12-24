@echo off
REM ======================================================================
REM starter.bat - Aethyrion Shield launcher
REM
REM Drop this file in the SAME folder as main.py. Double-click it (or run
REM it from a terminal). It will:
REM   1. Make sure Python (3.8+) is actually installed and on PATH
REM   2. Install/upgrade anything in requirements.txt, if that file exists
REM   3. Load your last-used settings from aethyrion_settings.bat, if one
REM      exists next to this script (first run just uses the defaults).
REM      This is a plain settings file, not JSON -- it's just a short
REM      list of "set VAR=value" lines that this script loads by running
REM      them directly, which is far more reliable in plain batch than
REM      hand-parsing a JSON file back in would be.
REM   4. Show a menu where you can toggle every obfuscation setting on/off
REM   5. Ask for your input file -- ANY drive works, not just the one this
REM      script lives on: a plain filename, a relative path, a full path
REM      like D:\Thing\Thing\File.luau, a USB/external drive letter like
REM      G:\DIR\File.luau, quoted or not, double-quoted or not, all work
REM   6. Run main.py with exactly the flags your menu choices map to, and
REM      save your settings (and the file path you used) back to
REM      aethyrion_settings.bat so next time starts where you left off
REM ======================================================================

setlocal EnableDelayedExpansion
pushd "%~dp0"

REM --- current version: single source of truth is the VERSION file next
REM     to main.py (the same file the obfuscation banner and the update
REM     check both read), so there's only ever one place to bump. ---
set "LOCAL_VERSION=unknown"
if exist "%~dp0VERSION" set /p LOCAL_VERSION=<"%~dp0VERSION"
title Aethyrion Shield v%LOCAL_VERSION%

REM ---------------------------------------------------------------------
REM STEP 1: find a working Python
REM ---------------------------------------------------------------------
cls
echo ================================================================
echo   Aethyrion Shield - checking your setup
echo ================================================================
echo.

set "PYTHON_CMD="

where py >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_CMD=py"
    goto :found_python
)

where python >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_CMD=python"
    goto :found_python
)

where python3 >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_CMD=python3"
    goto :found_python
)

echo [ERROR] Python was not found on this system.
echo.
echo Install Python 3.8 or newer from:
echo     https://www.python.org/downloads/
echo.
echo IMPORTANT: on the first install screen, check the box that says
echo "Add python.exe to PATH" -- otherwise Windows won't be able to find it.
echo.
pause
popd
exit /b 1

:found_python
echo [OK] Found Python via "%PYTHON_CMD%"
for /f "delims=" %%v in ('%PYTHON_CMD% --version 2^>^&1') do echo       %%v
echo.

REM --- version check (need 3.8+) ---
for /f "tokens=2 delims= " %%v in ('%PYTHON_CMD% --version 2^>^&1') do set "PYVER=%%v"
for /f "tokens=1,2 delims=." %%a in ("%PYVER%") do (
    set "PYMAJOR=%%a"
    set "PYMINOR=%%b"
)

set "PYTHON_OK=1"
if %PYMAJOR% LSS 3 set "PYTHON_OK=0"
if %PYMAJOR% EQU 3 if %PYMINOR% LSS 8 set "PYTHON_OK=0"

if "%PYTHON_OK%"=="0" (
    echo [ERROR] Python 3.8 or newer is required -- found %PYVER%.
    echo Please update Python and run this again.
    pause
    popd
    exit /b 1
)
echo [OK] Python version %PYVER% is sufficient ^(3.8+ required^)
echo.

REM --- confirm main.py is actually here ---
if not exist "%~dp0main.py" (
    echo [ERROR] main.py was not found in this folder:
    echo     %~dp0
    echo Put starter.bat in the same folder as main.py and try again.
    pause
    popd
    exit /b 1
)
echo [OK] Found main.py next to this script
echo.

REM --- pip + requirements.txt (project itself needs nothing beyond the
REM     standard library, but this keeps things future-proof) ---
%PYTHON_CMD% -m pip --version >nul 2>nul
if errorlevel 1 (
    echo [WARN] pip isn't available yet -- bootstrapping it...
    %PYTHON_CMD% -m ensurepip --upgrade
)

if exist "%~dp0requirements.txt" (
    echo Checking requirements.txt...
    %PYTHON_CMD% -m pip install --upgrade pip >nul 2>nul
    %PYTHON_CMD% -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install one or more requirements. See above.
        pause
        popd
        exit /b 1
    )
    echo [OK] requirements.txt satisfied
) else (
    echo [OK] No requirements.txt here -- this project only needs the
    echo      Python standard library, nothing to install.
)

echo.
echo ================================================================
echo   All checks passed
echo ================================================================
pause

REM ---------------------------------------------------------------------
REM STEP 2: settings (defaults match main.py's own defaults; overridden
REM below by aethyrion_settings.bat if one exists from a previous run)
REM ---------------------------------------------------------------------
set "SETTINGS_FILE=%~dp0aethyrion_settings.bat"

set "RENAME_VARS=ON"
set "RENAME_FUNCS=ON"
set "STR_OBF=ON"
set "NUM_OBF=ON"
set "TABLE_OBF=ON"
set "RENAME_KEYS=OFF"
set "FLATTEN=ON"
set "CLOSURES=ON"
set "MINIFY=ON"
set "BANNER=ON"
set "ONE_LINE=OFF"
set "LUAU=OFF"
set "QUIET=OFF"
set "JUNK=4"
set "DEADCODE=2"
set "SEEDVAL="
set "OUTPUTPATH="
set "GITHUB_PUSH=OFF"
set "GITHUB_REPO="
set "GITHUB_FILEPATH="
set "GITHUB_CONFIG=github_config.json"
set "GITHUB_DRYRUN=OFF"
set "GITHUB_NOTE="
set "LAST_INPUT_FILE="
REM Update check: point this at the PUBLIC repo you host Aethyrion Shield in
REM (owner/repo). Leave UPDATE_REPO blank and the check just says "not set
REM up" and does nothing. It only ever READS a public file -- no token.
set "UPDATE_CHECK=ON"
set "UPDATE_REPO=Fedxrxl/AethyrionShield"
set "UPDATE_BRANCH=main"
set "UPDATE_VERSION_PATH=VERSION"

REM aethyrion_settings.bat is just a short list of plain "set VAR=value"
REM lines -- the exact same syntax used for the defaults right above --
REM so loading it is nothing more than running it. No parsing, no
REM delimiters, no quote stripping: the whole loader is one "call".
if exist "%SETTINGS_FILE%" (
    call "%SETTINGS_FILE%"
    echo [OK] Loaded your settings from a previous run
)

REM ---------------------------------------------------------------------
REM STEP 2b: update check -- compare THIS copy against the latest version
REM published in your public GitHub repo. Completely non-blocking: offline,
REM repo not configured, GitHub down, no VERSION file -- every case just
REM prints a short note and carries on (all handled in check_version.py).
REM ---------------------------------------------------------------------
if /i "%UPDATE_CHECK%"=="ON" if exist "%~dp0check_version.py" (
    echo.
    %PYTHON_CMD% "%~dp0check_version.py" "%UPDATE_REPO%" "%UPDATE_BRANCH%" "%UPDATE_VERSION_PATH%"
)
echo.
pause

:menu
cls
echo ================================================================
echo   Aethyrion Shield v%LOCAL_VERSION% - Settings
echo ================================================================
echo.
echo    1.  Variable renaming ............ [%RENAME_VARS%]
echo    2.  Function renaming ............ [%RENAME_FUNCS%]
echo    3.  String obfuscation ........... [%STR_OBF%]
echo    4.  Number obfuscation ........... [%NUM_OBF%]
echo    5.  Table/field obfuscation ...... [%TABLE_OBF%]
echo    6.  Table KEY renaming ........... [%RENAME_KEYS%]   (advanced, opt-in)
echo    7.  Control-flow flattening ...... [%FLATTEN%]
echo    8.  Closure dispatch table ....... [%CLOSURES%]
echo    9.  Minify output ................ [%MINIFY%]
echo   10.  Protection banner comment .... [%BANNER%]
echo   11.  One-line output .............. [%ONE_LINE%]
echo   12.  Luau (Roblox) syntax ......... [%LUAU%]
echo   13.  Quiet mode (less console text) [%QUIET%]
echo   14.  Junk statements per block .... [%JUNK%]
echo   15.  Dead-code blocks per block ... [%DEADCODE%]
echo   16.  RNG seed (blank = random) .... [%SEEDVAL%]
echo   17.  Custom output path (blank=def) [%OUTPUTPATH%]
echo   18.  Push result to GitHub ........ [%GITHUB_PUSH%]
echo   19.  Auto-check for updates ....... [%UPDATE_CHECK%]
echo   20.  Update source repo .......... [%UPDATE_REPO%]
echo.
echo    U.  Check for updates now
echo    R.  Reset everything to defaults
echo    S.  Save these settings now (they're also auto-saved before each run)
echo    C.  Continue -^> choose your file and run
echo    Q.  Quit without running anything
echo.
set "CHOICE="
set /p CHOICE=Select an option:

if /i "%CHOICE%"=="1"  (call :toggle RENAME_VARS   & goto menu)
if /i "%CHOICE%"=="2"  (call :toggle RENAME_FUNCS  & goto menu)
if /i "%CHOICE%"=="3"  (call :toggle STR_OBF       & goto menu)
if /i "%CHOICE%"=="4"  (call :toggle NUM_OBF       & goto menu)
if /i "%CHOICE%"=="5"  (call :toggle TABLE_OBF     & goto menu)
if /i "%CHOICE%"=="6"  (call :toggle RENAME_KEYS   & goto menu)
if /i "%CHOICE%"=="7"  (call :toggle FLATTEN       & goto menu)
if /i "%CHOICE%"=="8"  (call :toggle CLOSURES      & goto menu)
if /i "%CHOICE%"=="9"  (call :toggle MINIFY        & goto menu)
if /i "%CHOICE%"=="10" (call :toggle BANNER        & goto menu)
if /i "%CHOICE%"=="11" (call :toggle ONE_LINE      & goto menu)
if /i "%CHOICE%"=="12" (call :toggle LUAU          & goto menu)
if /i "%CHOICE%"=="13" (call :toggle QUIET         & goto menu)
if /i "%CHOICE%"=="14" (call :ask_number "Junk statements per block" JUNK & goto menu)
if /i "%CHOICE%"=="15" (call :ask_number "Dead-code blocks per block" DEADCODE & goto menu)
if /i "%CHOICE%"=="16" (
    set /p SEEDVAL=Enter an RNG seed, or leave blank for random [current: !SEEDVAL!]:
    goto menu
)
if /i "%CHOICE%"=="17" (
    set /p OUTPUTPATH=Enter a custom output path, or leave blank for default [current: !OUTPUTPATH!]:
    goto menu
)
if /i "%CHOICE%"=="18" (call :toggle GITHUB_PUSH   & goto menu)
if /i "%CHOICE%"=="19" (call :toggle UPDATE_CHECK  & goto menu)
if /i "%CHOICE%"=="20" (
    set /p UPDATE_REPO=Public repo hosting Aethyrion Shield, as owner/repo [current: !UPDATE_REPO!]:
    if defined UPDATE_REPO set "UPDATE_REPO=!UPDATE_REPO:"=!"
    goto menu
)
if /i "%CHOICE%"=="U"  (
    cls
    echo ================================================================
    echo   Checking for updates...
    echo ================================================================
    echo.
    if exist "%~dp0check_version.py" (
        %PYTHON_CMD% "%~dp0check_version.py" "!UPDATE_REPO!" "!UPDATE_BRANCH!" "!UPDATE_VERSION_PATH!"
    ) else (
        echo [version] check_version.py is missing from this folder -- can't check.
    )
    echo.
    pause
    goto menu
)
if /i "%CHOICE%"=="R"  (goto reset_defaults)
if /i "%CHOICE%"=="S"  (call :save_settings & echo. & echo Saved to aethyrion_settings.bat & pause & goto menu)
if /i "%CHOICE%"=="C"  (goto file_select)
if /i "%CHOICE%"=="Q"  (popd & exit /b 0)

echo.
echo Not a valid option -- pick one from the list.
pause
goto menu

:toggle
REM Flips the ON/OFF value of the variable named by %1 (e.g. "RENAME_VARS")
set "VARNAME=%~1"
if /i "!%VARNAME%!"=="ON" (set "%VARNAME%=OFF") else (set "%VARNAME%=ON")
exit /b 0

:ask_number
REM %1 = human label for the prompt, %2 = name of the variable to set
REM Loops until the user enters a non-negative whole number.
set "ASKLABEL=%~1"
set "ASKVAR=%~2"
:ask_number_retry
set "ASKVAL="
set /p ASKVAL=Enter a value for "%ASKLABEL%" [current: !%ASKVAR%!]:
echo(!ASKVAL!| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 (
    echo That's not a whole number ^(0, 1, 2, ...^) -- try again.
    goto ask_number_retry
)
set "%ASKVAR%=%ASKVAL%"
exit /b 0

:save_settings
REM Writes aethyrion_settings.bat fresh each time -- overwrites, doesn't
REM merge -- that's deliberate, it always reflects exactly the current
REM in-memory settings, so it can never drift out of sync with them.
REM The file is just a list of "set VAR=value" lines, so saving is
REM nothing more than echoing each one; loading it back (above) is
REM nothing more than running it. No quotes-in-JSON, no delimiters, no
REM escaping of backslashes needed for a Windows path -- this just
REM isn't a format where backslashes mean anything special.
REM
REM LAST_INPUT_FILE is the one field that needs a small guard: if this
REM is reached from the "S" menu option before any file has been picked
REM yet this run, INPUTFILE is blank -- don't let that wipe out whatever
REM file was remembered from last time.
set "SAVE_LAST_FILE=%LAST_INPUT_FILE%"
if defined INPUTFILE set "SAVE_LAST_FILE=%INPUTFILE%"
> "%SETTINGS_FILE%" (
    echo set "RENAME_VARS=%RENAME_VARS%"
    echo set "RENAME_FUNCS=%RENAME_FUNCS%"
    echo set "STR_OBF=%STR_OBF%"
    echo set "NUM_OBF=%NUM_OBF%"
    echo set "TABLE_OBF=%TABLE_OBF%"
    echo set "RENAME_KEYS=%RENAME_KEYS%"
    echo set "FLATTEN=%FLATTEN%"
    echo set "CLOSURES=%CLOSURES%"
    echo set "MINIFY=%MINIFY%"
    echo set "BANNER=%BANNER%"
    echo set "ONE_LINE=%ONE_LINE%"
    echo set "LUAU=%LUAU%"
    echo set "QUIET=%QUIET%"
    echo set "JUNK=%JUNK%"
    echo set "DEADCODE=%DEADCODE%"
    echo set "SEEDVAL=%SEEDVAL%"
    echo set "OUTPUTPATH=%OUTPUTPATH%"
    echo set "GITHUB_PUSH=%GITHUB_PUSH%"
    echo set "GITHUB_REPO=%GITHUB_REPO%"
    echo set "GITHUB_FILEPATH=%GITHUB_FILEPATH%"
    echo set "GITHUB_CONFIG=%GITHUB_CONFIG%"
    echo set "GITHUB_DRYRUN=%GITHUB_DRYRUN%"
    echo set "GITHUB_NOTE=%GITHUB_NOTE%"
    echo set "UPDATE_CHECK=%UPDATE_CHECK%"
    echo set "UPDATE_REPO=%UPDATE_REPO%"
    echo set "UPDATE_BRANCH=%UPDATE_BRANCH%"
    echo set "UPDATE_VERSION_PATH=%UPDATE_VERSION_PATH%"
    echo set "LAST_INPUT_FILE=%SAVE_LAST_FILE%"
)
exit /b 0

:reset_defaults
set "RENAME_VARS=ON"
set "RENAME_FUNCS=ON"
set "STR_OBF=ON"
set "NUM_OBF=ON"
set "TABLE_OBF=ON"
set "RENAME_KEYS=OFF"
set "FLATTEN=ON"
set "CLOSURES=ON"
set "MINIFY=ON"
set "BANNER=ON"
set "ONE_LINE=OFF"
set "LUAU=OFF"
set "QUIET=OFF"
set "JUNK=4"
set "DEADCODE=2"
set "SEEDVAL="
set "OUTPUTPATH="
set "GITHUB_PUSH=OFF"
set "GITHUB_REPO="
set "GITHUB_FILEPATH="
set "GITHUB_CONFIG=github_config.json"
set "GITHUB_DRYRUN=OFF"
set "GITHUB_NOTE="
set "UPDATE_CHECK=ON"
set "UPDATE_REPO=Fedxrxl/AethyrionShield"
set "UPDATE_BRANCH=main"
set "UPDATE_VERSION_PATH=VERSION"
goto menu

REM ---------------------------------------------------------------------
REM STEP 3: pick the file, and (optionally) GitHub push details
REM ---------------------------------------------------------------------
:file_select
cls
echo ================================================================
echo   Select your Lua / Luau file
echo ================================================================
echo.
echo Any drive works here, not just the one this script is on -- a full
echo path like D:\Projects\MyGame\scripts\Main.luau is fine, and so is a
echo USB/external drive letter like G:\DIR\File.luau. A relative path
echo (just a filename, if it's in this same folder) also works, quotes
echo or double-quotes around the path are both fine ^(stripped either
echo way^), and so is dragging the file onto this window.
echo.
if not "%LAST_INPUT_FILE%"=="" (
    echo Last time you used: %LAST_INPUT_FILE%
    echo Press ENTER with nothing typed to reuse it.
    echo.
)
set "INPUTFILE="
set /p INPUTFILE=File path:

REM strip ALL quote characters, however many -- handles '"path"',
REM '""path""', or anything dragged-and-dropped in, cleanly either way.
REM Guarded with "if defined": if the user just pressed ENTER with
REM nothing typed, INPUTFILE is undefined (not merely empty) at this
REM point, and running a substring-replace directly on an undefined
REM variable doesn't resolve to empty text -- it leaves the raw
REM "%INPUTFILE:...%" text behind as a literal, which would wreck the
REM "reuse last file" blank-input case right below this.
if defined INPUTFILE set INPUTFILE=%INPUTFILE:"=%
REM trim stray leading/trailing spaces some terminals leave on paste
if defined INPUTFILE for /f "tokens=* delims= " %%a in ("%INPUTFILE%") do set "INPUTFILE=%%a"

if "%INPUTFILE%"=="" if not "%LAST_INPUT_FILE%"=="" set "INPUTFILE=%LAST_INPUT_FILE%"

if "%INPUTFILE%"=="" (
    echo.
    echo You didn't enter anything, and there's no previous file to reuse.
    pause
    goto file_select
)
if not exist "%INPUTFILE%" (
    echo.
    echo [ERROR] No file found at: %INPUTFILE%
    echo If that's a USB/external drive, make sure it's still plugged in
    echo and check the drive letter hasn't changed. Otherwise check the
    echo path and try again ^(or drag the file onto this window^).
    pause
    goto file_select
)
echo [OK] Found: %INPUTFILE%
echo.

REM Deliberately NOT resetting GITHUB_REPO/GITHUB_FILEPATH/GITHUB_CONFIG/
REM GITHUB_DRYRUN/GITHUB_NOTE to blank here. "set /p" below only changes
REM a variable when you actually type something and press Enter -- a
REM bare Enter leaves it exactly as it was -- so whatever got loaded
REM from aethyrion_settings.bat (or carried over from earlier this run)
REM survives untouched unless you type something new. Resetting them
REM here first would silently throw that away every single time, which
REM was the actual bug behind "my saved GitHub settings don't stick."

if /i "%GITHUB_PUSH%"=="ON" (
    echo ------------------------------------------------------------
    echo   GitHub push settings
    echo ------------------------------------------------------------
    echo This requires a github_config.json already set up next to
    echo main.py -- see github_config.example.json if you haven't
    echo made one yet. The repo you enter below must already be
    echo listed in that file's allowed_repos, or the push refuses.
    echo.
    set /p GITHUB_CONFIG=Path to your config file [blank = keep: !GITHUB_CONFIG!]:
    if "!GITHUB_CONFIG!"=="" set "GITHUB_CONFIG=github_config.json"

    REM --- Best-effort: read allowed_repos out of that config file and
    REM     show them as a pickable numbered list, so there's something
    REM     to choose instead of typing owner/repo from memory. This is
    REM     entirely optional -- if the file doesn't exist yet, isn't
    REM     valid JSON, or PowerShell can't run for some reason, it just
    REM     falls straight through to the plain manual prompt below with
    REM     nothing broken. A small temp .ps1 helper does the reading and
    REM     writes its answer to a plain temp text file, which is then
    REM     read back one line at a time -- the simplest, least fragile
    REM     way to get PowerShell's output into a batch variable.
    set "REPO_COUNT=0"
    if exist "%~dp0!GITHUB_CONFIG!" (
        set "PS_HELPER=%TEMP%\aethyrion_list_repos.ps1"
        set "PS_RESULT=%TEMP%\aethyrion_repo_list.txt"
        > "!PS_HELPER!" (
            echo $ErrorActionPreference = 'SilentlyContinue'
            echo $cfg = Get-Content -Raw '%~dp0!GITHUB_CONFIG!' ^| ConvertFrom-Json
            echo Set-Content -Path '!PS_RESULT!' -Value $cfg.allowed_repos
        )
        powershell -NoProfile -ExecutionPolicy Bypass -File "!PS_HELPER!" >nul 2>nul
        if exist "!PS_RESULT!" (
            for /f "usebackq delims=" %%r in ("!PS_RESULT!") do set /a REPO_COUNT+=1 & set "REPO!REPO_COUNT!=%%r"
        )
        del "!PS_HELPER!" >nul 2>nul
        del "!PS_RESULT!" >nul 2>nul
    )

    if !REPO_COUNT! GTR 0 (
        echo.
        echo Repos already approved in !GITHUB_CONFIG!'s allowed_repos:
        for /l %%i in (1,1,!REPO_COUNT!) do echo   %%i. !REPO%%i!
        echo.
        echo Type a number from that list above, or type any owner/repo by hand.
    ) else (
        echo.
        echo No existing !GITHUB_CONFIG! found yet, or it has no repos listed --
        echo you'll need to add this repo to its allowed_repos list before a
        echo push will actually succeed. See github_config.example.json.
    )
    set /p GITHUB_REPO=GitHub repo as owner/repo, or a number from the list above [blank = keep: !GITHUB_REPO!]:
    set "REPO_IS_NUM="
    echo(!GITHUB_REPO!| findstr /r "^[0-9][0-9]*$" >nul
    if not errorlevel 1 set "REPO_IS_NUM=1"
    if defined REPO_IS_NUM if !REPO_COUNT! GTR 0 if !GITHUB_REPO! LEQ !REPO_COUNT! if !GITHUB_REPO! GEQ 1 for %%x in (!GITHUB_REPO!) do set "GITHUB_REPO=!REPO%%x!"

    set /p GITHUB_FILEPATH=Destination path *inside* that repo [blank = keep: !GITHUB_FILEPATH!]:

    REM This becomes the commit message, shown on GitHub and, if your repo
    REM has a webhook set up, posted into Discord by that webhook -- so
    REM this is what tells you, at a glance, what each push actually was.
    REM A bare Enter here keeps whatever note you used last time (set
    REM /p only changes a variable when you actually type something) --
    REM it is NOT reset to blank first the way it used to be, since that
    REM silently threw away the last note every single run.
    set /p GITHUB_NOTE=Note for this push, shown as "Aethyrion Shield: your note" [blank = keep: !GITHUB_NOTE!]:
    REM Strip quote characters so a stray " in the note can't break the
    REM quoted --github-message string this gets embedded in later, or
    REM the quoted line this gets saved as in aethyrion_settings.bat.
    REM Delayed expansion is required here, not plain percent expansion --
    REM this whole section is still inside the one big if-GITHUB_PUSH
    REM block opened above, so plain percent expansion would see this
    REM variable's value from before that block started, not what was
    REM just typed.
    if defined GITHUB_NOTE set "GITHUB_NOTE=!GITHUB_NOTE:"=!"

    REM A blank answer here keeps whatever GITHUB_DRYRUN already was
    REM -- loaded from last time, or ON/OFF from earlier this run --
    REM instead of silently forcing it back to OFF every single time.
    set "DRYCHOICE="
    set /p DRYCHOICE=Dry run only - don't actually push? ^(y/N, blank = keep: !GITHUB_DRYRUN!^):
    if /i "!DRYCHOICE!"=="y" set "GITHUB_DRYRUN=ON"
    if /i "!DRYCHOICE!"=="n" set "GITHUB_DRYRUN=OFF"
    echo.
)

REM ---------------------------------------------------------------------
REM STEP 4: build the command line from the menu choices
REM ---------------------------------------------------------------------
set "FLAGS="
if /i "%RENAME_VARS%"=="OFF"  set "FLAGS=%FLAGS% --no-rename-vars"
if /i "%RENAME_FUNCS%"=="OFF" set "FLAGS=%FLAGS% --no-rename-functions"
if /i "%STR_OBF%"=="OFF"      set "FLAGS=%FLAGS% --no-strings"
if /i "%NUM_OBF%"=="OFF"      set "FLAGS=%FLAGS% --no-numbers"
if /i "%TABLE_OBF%"=="OFF"    set "FLAGS=%FLAGS% --no-tables"
if /i "%RENAME_KEYS%"=="ON"   set "FLAGS=%FLAGS% --rename-keys"
if /i "%FLATTEN%"=="OFF"      set "FLAGS=%FLAGS% --no-flatten"
if /i "%CLOSURES%"=="OFF"     set "FLAGS=%FLAGS% --no-closures"
if /i "%MINIFY%"=="OFF"       set "FLAGS=%FLAGS% --no-minify"
if /i "%BANNER%"=="OFF"       set "FLAGS=%FLAGS% --no-banner"
if /i "%ONE_LINE%"=="ON"      set "FLAGS=%FLAGS% --one-line"
if /i "%LUAU%"=="ON"          set "FLAGS=%FLAGS% --luau"
if /i "%QUIET%"=="ON"         set "FLAGS=%FLAGS% --quiet"
set "FLAGS=%FLAGS% --junk %JUNK% --dead-code %DEADCODE%"
if not "%SEEDVAL%"=="" set "FLAGS=%FLAGS% --seed %SEEDVAL%"
REM These two append literal quote characters around path-like values, so
REM they deliberately do NOT use the quoted "set "VAR=..."" form (that
REM would just confuse the quote parsing) -- plain "set VAR=..." is what
REM actually produces an embedded "quoted path" inside FLAGS.
if not "%OUTPUTPATH%"=="" set FLAGS=%FLAGS% -o "%OUTPUTPATH%"
REM Inside a parenthesized block, plain %FLAGS% would only ever see
REM whatever value FLAGS had when the block itself started -- a classic
REM batch quirk -- so every update to it inside the block below uses
REM delayed expansion instead. No parentheses in this comment on
REM purpose, same reasoning as the earlier settings-loader comment.
if /i "%GITHUB_PUSH%"=="ON" (
    set FLAGS=!FLAGS! --github "%GITHUB_REPO%" --file "%GITHUB_FILEPATH%" --github-config "%GITHUB_CONFIG%"
    if /i "%GITHUB_DRYRUN%"=="ON" set "FLAGS=!FLAGS! --github-dry-run"
    if not "%GITHUB_NOTE%"=="" set FLAGS=!FLAGS! --github-message "Aethyrion Shield: %GITHUB_NOTE%"
)

cls
echo ================================================================
echo   Ready to run
echo ================================================================
echo.
echo About to run:
echo     %PYTHON_CMD% main.py "%INPUTFILE%" %FLAGS%
echo.
set "CONFIRM="
set /p CONFIRM=Press ENTER to run, or type N to go back to settings:
if /i "%CONFIRM%"=="N" goto menu

set "LAST_INPUT_FILE=%INPUTFILE%"
call :save_settings

echo.
%PYTHON_CMD% "%~dp0main.py" "%INPUTFILE%" %FLAGS%
echo.
echo ================================================================
pause

set "AGAIN="
set /p AGAIN=Obfuscate another file with these same settings? ^(y/N^):
if /i "%AGAIN%"=="y" goto file_select

popd
exit /b 0
