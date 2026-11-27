# AGENTS.md

Instructions for AI coding agents (Codex, Cursor, Copilot, Claude Code, ...)
working in this repository. Claude Code users: `CLAUDE.md` has the same
content in more detail; this file is the portable short form.

**Project:** stdio MCP server that drives a local SynthEyes Pro (camera/object
tracking) through its SyPy3 Python API. Windows, Python 3.11, `mcp>=1.12,<2`.
Repo: https://github.com/phantomvfx/SynthEyesMCP

## Setup and test

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# SyPy3 ships with SynthEyes; copy it into the venv:
Copy-Item "<SynthEyes install>\SyPy3\*.py" ".\.venv\Lib\site-packages\SyPy3\" -Force   # create the folder first
$env:SYNTHEYES_EXE = "<SynthEyes install>\SynthEyes64.exe"

.\.venv\Scripts\python.exe tests\test_e2e.py
.\.venv\Scripts\python.exe tests\test_lifecycle.py
```

Tests need a licensed SynthEyes Pro, launch real instances, and force-kill
them. **Do not run them while a user has SynthEyes open.** Use copies of
footage (SynthEyes writes `.ifl` files beside image sequences).

## Rules

- Never write to stdout in server code (it is the MCP JSON-RPC channel).
- All SyPy access goes through `bridge.call(...)` (single lock, single socket).
- Scene edits go inside `Bridge.undo(...)`; never put UI calls inside one.
- Use `...AndContinue` calls plus popup tools; never block on a dialog.
- Keep SynthEyes alive when the server exits (WMI launch + session file).
  Do not "simplify" this to `subprocess.Popen`: it dies with the server.
- Destructive tools must keep refusing by default (unsaved changes, overwrite).
- Windows: do not call `os.kill(pid, 0)` (it terminates the process).
- Add a test for every new tool or behaviour; keep both suites green.
- Stay within the SyPy license: interactive, same machine, user-directed; no
  unattended bulk processing, license sharing, or third-party services.

## Where things are

`server.py` tools + client-facing `INSTRUCTIONS` · `bridge.py` connection,
lifecycle, serialization · `tests/` suites · `.claude/skills/syntheyes-vfx/`
skill for using the MCP in VFX production · `README.md` user docs.

Unknown SynthEyes attribute names return `null` instead of raising: verify names
against `SizzleManual.pdf` in the SynthEyes `Documentation` folder.
