---
name: kinet
description: Run multi-step shell command sequences (install, build, test, deploy) with Kinet (`kinet`) so a failure can be repaired and resumed from the failed step instead of rerunning everything. Use when running two or more dependent shell commands, when a long build or test sequence fails part-way, or when the user mentions kinet or Kinet.
---

# Kinet (`kinet`)

Kinet runs shell commands in order, saves progress after every step, and lets you repair a failed step
and continue from it. Earlier successful steps are never rerun. Always pass `--json` and read the result.

## Run

```sh
kinet run --json 'npm install && npm run build && npm test'
kinet run --json -s 'make || true' -s 'make test'   # one step per -s; no splitting
kinet run --json -s 'npm ci' -o 'npm publish'       # -o: run-once, never started twice
```

Quote the sequence. Only `&&` separates steps; `||`, `;`, `&`, `$( )`, backticks, heredocs and subshells
at the top level are refused with `unsupported_syntax` and a suggested `-s` form. stdout is exactly one
JSON object; step output goes to stderr and to log files. Steps get no stdin, so hidden prompts fail fast.

## Read the result

- `ok: true` and exit code 0: every step finished.
- `failed_step`: the step number that failed. `workflow.steps[n-1]` has `exit`, `stderr_tail`, `log`.
- `next`: commands you can run next, as `argv` arrays.
- Exit codes: the failed step's own code; 2 usage/unsupported syntax; 3 no workflow; 4 needs confirmation;
  5 locked by another process; 6 stalled or timed out; 7 run-once step refused; 8 only the user can approve
  (a check step weakened or protected files changed).
- `kinet explain --json`: failed step, command, exit, last error lines, git changes, done and remaining steps.

## Repair and continue

Each of these changes the workflow and then continues from the failed step automatically
(add `--no-run` to only make the change):

```sh
kinet replace 2 'npm run build:prod' --json   # new command for step 2
kinet insert --before 2 'npm ci' --json       # add a step
kinet skip 2 --json                           # skip step 2
kinet retry --json                            # run the failed step again
kinet continue --json                         # resume after fixing files yourself
kinet undo --json                             # reverse the last repair
```

## Rules

- Never assume a prompt will be answered. If `error.code` is `needs_confirmation`, read `warnings`
  (`side_effect_risk` means the step looks like it changes something remote, such as `git push` or
  `npm publish`). Re-run with `--yes` only if repeating that step is safe.
- A run-once step that is refused (exit 7, `run_once_refused`) already started once, and Kinet cannot know
  whether it took effect: it may have succeeded remotely despite a non-zero exit, or Kinet stopped mid-step
  (`note: "outcome unknown"`). Never force it blindly. Check the real state first (e.g.
  `npm view <pkg> version`, `git ls-remote`), then `kinet skip N --json` if it took effect, or
  `kinet rerun N --force-once --yes --json` followed by `kinet continue --json` if it did not (this allows
  exactly one more start). If you cannot tell, ask the user. Over MCP there is no `rerun` tool: use `skip`
  or ask the user.
- Mark test, lint and typecheck steps with `-c`, and protect tests and their config with `--protect`
  (`kinet run --json -s 'npm ci' -c 'npm test' --protect 'tests/**' --protect package.json`). Fix the code,
  never the check. Exit 8 (`check_step_protected` or `protected_files_changed`, `next` action `ask_user`)
  means only the user can approve, at their own terminal: `--yes`, `--json` and MCP cannot. Stop, explain what
  changed and why, and do not try to work around it: adding `cd`/`export` steps before a check, abandoning
  the workflow, or starting a new one without its checks are refused or recorded too. `guard.summary` says
  whether any check was weakened.
- A stalled step (exit 6) is usually waiting for input: replace it with a non-interactive form (`--yes`, `-y`,
  `CI=1`).
- Do not rerun completed steps by hand; use `kinet rerun N --json` only when their inputs changed.
- When finished, `kinet export --sh` prints the repaired sequence as a script.
