# Kinet for AI coding agents

Use Kinet when you run **two or more shell commands in sequence** (install, build, test, deploy) and a
failure part-way through would otherwise mean running everything again.

**Run** the sequence with `--json`. Quote it; only `&&` splits steps. For `||`, `;` or pipes-with-logic, give
each step with `-s`:

    kinet run --json 'npm install && npm run build && npm test'
    kinet run --json -s 'make || true' -s 'make test'

stdout is exactly one JSON object; the steps' own output goes to stderr and to log files.

**Read the result.** `ok: true` means every step finished. Otherwise `failed_step` is the step number,
`workflow.steps[n-1]` has `exit`, `stderr_tail` (last 40 lines) and `log` (full output), and `next` lists
ready-to-run commands (`argv`). The exit code is the failed step's own exit code; 6 means it stalled or timed
out (often a hidden prompt: add a flag like `--yes`), 4 means a confirmation is needed, 7 means a run-once
step was refused, 8 means only the user can approve what happened (see below). `kinet explain --json` gives a compact summary of the failure.

**Repair, then it continues automatically** from the failed step (earlier steps are not rerun):

    kinet replace 2 'npm run build:prod' --json     # change the failed step's command
    kinet insert --before 2 'npm ci' --json         # add a step
    kinet skip 2 --json                             # skip it
    kinet retry --json                              # run it again unchanged

Add `--no-run` to change without running. **Resume** after fixing files yourself: `kinet continue --json`.

**Run-once refused (exit 7, `run_once_refused`).** The step already started once and its real outcome is
unknown to Kinet: it may have succeeded remotely even though it exited non-zero, or Kinet stopped mid-step
(`note: "outcome unknown"`). Never force it blindly. First check the real state (for example
`npm view <pkg> version`, `git ls-remote`, the registry or deploy status), then:

    kinet skip N --json                         # it took effect: move on
    kinet rerun N --force-once --yes --json     # it did not: allows exactly one more start
    kinet continue --json                       # then run it

If you cannot tell, stop and ask the user. Over MCP there is no `rerun` tool: use `skip`, or ask the user.

**Checks and protected files (exit 8).** Mark test, lint and typecheck steps with `-c` and protect the tests
and their config with `--protect` (`'tests/**'`, `'*.test.ts'`, `package.json`, `pytest.ini`, ...):

    kinet run --json -s 'npm ci' -c 'npm test' --protect 'tests/**' --protect package.json

Fix the code, not the check. Skipping or replacing a check step, or changing a protected file, returns exit
8 with `error.code` `check_step_protected` or `protected_files_changed` (the files are listed) and a `next`
action `ask_user`. Only a person at an interactive terminal can approve it; `--yes`, `--json` and MCP cannot,
so do not retry with other flags or work around it (inserting a `cd`/`export` step before a check, abandoning
the workflow, or starting a new one without the checks are also refused or recorded). Stop, tell the user
what you changed and why, and let them run the command shown. `kinet explain --json` shows a stop caused by
protected files (`stopped_for`, `protected_changes`); the error's `diff` shows what changed.
`guard.summary` in every result says whether any check was weakened.

**Rules.** Never prompt: if a result has `error.code == "needs_confirmation"`, read `warnings` (for example
`side_effect_risk` before re-running `git push`) and only re-run with `--yes` when repeating it is safe.
Add `-o` for steps that must never run twice (`-o 'npm publish'`). Steps get no stdin. `--events` streams
one JSON line per event instead. An MCP server with the same tools is available as `kinet mcp`.
