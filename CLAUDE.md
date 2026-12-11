# Kinet — Build Handoff

> **Renamed from Superfluid on 2026-12-10 (owner decision).** Another developer tool named Superfluid
> (Base Compute, superfluid.sh) already used the `superfluid` command, the PyPI name `superfluid-cli` and the
> `SUPERFLUID_HOME` variable. Kinet uses a single command, `kinet`.

*Keep moving.*

This file is the complete specification for building Kinet. Read all of it before writing code. Build one milestone at a time, in order, and stop for review at the end of each milestone.

---

## 1. What Kinet is

Kinet is a small, open-source command runner for the terminal. It runs a sequence of shell commands, saves progress after every step, and when a step fails it lets the user (or an AI coding agent) repair the workflow and continue from the failed step instead of starting over.

```
kinet run 'npm install && npm run build && npm test'
# build fails → fix it → 
kinet continue        # resumes at the build step; npm install is not rerun
```

**Product description:** A resilient command runner for humans and AI.
**Positioning:** A recovery layer for the terminal.

### It is not
- An AI coding assistant, IDE or platform
- A CI/CD replacement or enterprise workflow orchestrator
- A conventional task runner with config files
- A session or context preservation tool

### Product principles
- Simplicity over feature count. Reliability over automation.
- Deterministic behavior; AI is never required.
- Zero configuration. Local-first. Transparent execution.
- Every feature must answer yes to: *"Does this help the developer maintain momentum when something interrupts their work?"*

### Hard rules (never break these)
1. A step is `done` only after its process exits with code 0. Nothing else marks it done.
2. State writes are atomic. A crash must never corrupt state.
3. Ctrl+C or a kill never marks a step successful.
4. Run-once steps never start a second time without `--force-once` and a confirmation.
5. Unsupported shell syntax is refused with a clear message, never silently run.
6. Never auto-retry unless the user asked for retries.
7. Never store values of environment variables whose names look secret.
8. Time-saved numbers are always labeled as estimates based on previous run times.
9. In `--json` mode or when input/output is not a terminal, never prompt.
10. Zero runtime dependencies: Python standard library only.
11. A check step is never weakened, and a protected file change is never accepted, without a person's
    approval at an interactive terminal. `--yes`, `--json`, `--events`, detached runs and MCP can never approve
    (owner decision 2026-12-11).

---

## 2. Technical constraints

- **Language:** Python, standard library only. Build-time tools (hatchling or setuptools) are fine; nothing at runtime.
- **Python version:** 3.9 and newer (macOS ships 3.9 at `/usr/bin/python3`).
- **Platforms:** macOS and Linux. On Windows, exit with a clear "not supported yet" message.
- **No** backend, accounts, API keys, network access, or telemetry.
- **License:** MIT (confirmed by the owner on 2026-12-10). Still ask before tagging v1.0.0.

### Names and identifiers

| Thing | Value |
| --- | --- |
| Product | Kinet |
| Command | `kinet` (one entry point; no short alias) |
| PyPI package | `kinet-cli` (the name `kinet` is taken on PyPI by an old lighting-control library) |
| Python module | `kinet_cli` (never `kinet`: that import name is taken by the same library) |
| State folder | `$KINET_HOME`, else `$XDG_STATE_HOME/kinet`, else `~/.local/state/kinet` (macOS too) |
| JSON schema key | `"kinet": 1` |
| Tagline | Keep moving. |

---

## 3. Project layout

```
kinet/
  CLAUDE.md                  ← this file
  README.md
  LICENSE
  pyproject.toml
  assets/logo.png
  docs/agents.md
  skills/kinet/SKILL.md
  src/kinet_cli/
    __init__.py
    __main__.py              ← python -m kinet_cli
    cli.py                   ← argparse, command dispatch, aliases, typo correction
    parser.py                ← splits command strings into steps
    state.py                 ← workflow model, atomic JSON, locks, stats
    context.py               ← cwd, git HEAD, git status hash, boot ID
    runner.py                ← runs one step, signals, pty capture, stall/timeout
    render.py                ← human terminal output
    jsonout.py               ← --json envelopes and --events stream
    menu.py                  ← guided menu, key prompts, line editing
    detach.py                ← background runner
    explain.py
    export.py
    mcp.py                   ← MCP server over stdio
    completions/             ← bash, zsh, fish scripts
  tests/
```

`pyproject.toml` console script:
```
kinet = "kinet_cli.cli:main"
```

---

## 4. Input: how commands become steps

Two ways to give steps:

1. **One string, split on `&&`:** `kinet run 'npm install && npm run build && npm test'`
2. **One step per flag, no splitting:** `kinet run -s 'npm install' -s 'npm test' -o 'npm publish'`
   - `-s` adds a normal step. `-o` adds a **run-once** step. `-c` adds a **check** step (section 6).
   - `--protect GLOB` (repeatable, any input form) names protected files (section 6).
3. **From a file:** `kinet run -f steps.txt` (one step per line, `#` comments, blank lines ignored).
4. **Named:** `kinet run @release` (see `save`).

### Parser rules (`parser.py`)
- Quote-aware tokenizer. Split only on `&&` at the top level (not inside single quotes, double quotes, or after a backslash escape).
- **Refuse at top level** with a clear error (exit 2) and a suggestion to use `-s`: `||`, `;`, single `&`, `|&`, `$( )`, backticks, `<<` heredocs, `( )` subshells, unbalanced quotes.
- Pipes (`|`) and redirects (`>`, `<`, `2>&1`) **inside** a step are allowed; the whole step runs in `/bin/sh -c`.
- Empty steps (e.g. `a && && b`) are an error.
- **Built-in steps** (handled by Kinet, not the shell):
  - A step that is exactly `cd <path>` updates the workflow's working directory for later steps.
  - A step that is exactly `export NAME=value` (one or more assignments) sets environment variables for later steps. Values are saved in state **only** if the name does not match `TOKEN|KEY|SECRET|PASSWORD|PASS|AUTH|CREDENTIAL` (case-insensitive). Otherwise the name is saved and a `env_not_saved` warning is given; after a restart the user must export it again.
- `--dry-run` prints the parsed steps and runs nothing.
- Always print the parsed step list in the run header so a quoting mistake is visible.

Write the parser tests **before** the parser.

---

## 5. Commands

Every command acts on the **current workflow** (the newest workflow whose `cwd` equals the current directory and whose state is not `finished` or `abandoned`) unless `--id <id>` is given. Steps are numbered from 1.

| Command | Behavior | Aliases |
| --- | --- | --- |
| `kinet` | Guided menu (terminal only). Otherwise prints status and `next` | |
| `kinet run …` | Start a workflow (see section 4). Options: `--detach`, `--stall`, `--timeout`, `--notify`, `--dry-run` | `start` |
| `kinet continue` | Resume from the first step not `done`/`skipped` | `resume`, `go` |
| `kinet status` | Every step: state, duration, failure, next command | `st` |
| `kinet retry [N] [--times K] [--delay S]` | Rerun failed step (or N), then continue. Retries only if asked | `again` |
| `kinet skip [N]` | Mark skipped, then continue | |
| `kinet replace [N] ['<cmd>']` | Swap a step's command, then continue. With no command: open the old command for editing (prefilled, `readline`) | `fix`, `edit` |
| `kinet insert --before N '<cmd>'` / `--after N` | Add a step, then continue | `add` |
| `kinet rerun N` | Mark step N and later steps `pending` | `invalidate` |
| `kinet undo` | Revert the last `replace`/`insert`/`skip`/`rerun` using the edit log | |
| `kinet pause` | Ask a running workflow (any terminal) to stop after the current step | `stop` |
| `kinet explain [N]` | Compact failure summary (human or `--json`) | `why` |
| `kinet export [--sh\|--md]` | Output the repaired sequence as a shell script or Markdown snippet | |
| `kinet log [N]` | Print a step's saved output | |
| `kinet history [--stats]` | Recent workflows; `--stats` adds totals of time not rerun | `ls` |
| `kinet last` | Turn the last failed command(s) from shell history into a workflow (asks before running) | |
| `kinet save <name>` | Save the current (repaired) step list under a name | |
| `kinet abandon` | Close the current workflow without running more | |
| `kinet clean [--older-than 30d]` | Delete old finished/abandoned state and logs | |
| `kinet doctor` | Check install, state folder, permissions, stale locks, Python version | |
| `kinet mcp` | Start the MCP server on stdin/stdout | |
| `kinet completions <bash\|zsh\|fish>` | Print a completion script | |
| `kinet prompt` | Short status for a shell prompt, e.g. `✗ 2/3`; prints nothing if no workflow waits | |
| `kinet help [command\|all]` | Examples-first help | |

**Repair commands auto-continue** (`retry`, `skip`, `replace`, `insert`) unless `--no-run` is given.

### Shared flags
`--json`, `--yes` (accept warnings/confirmations), `--no-run`, `--dry-run`, `--id <id>`, `--stall <duration>` (default `10m`), `--timeout <duration>` (default none), `--notify`, `--events` (NDJSON stream, see section 9). Durations accept `30s`, `10m`, `1h`.

### Exit codes
| Code | Meaning |
| --- | --- |
| 0 | Workflow finished |
| *step's code* | A step failed; exit with that step's own exit code |
| 130 / 143 | Interrupted by SIGINT / SIGTERM |
| 2 | Usage error or unsupported syntax |
| 3 | No workflow found |
| 4 | Confirmation required but not allowed to prompt (`--json` or non-terminal) |
| 5 | Workflow locked by another process |
| 6 | Step stalled or waiting for input / timed out |
| 7 | Refused to rerun a run-once step |
| 8 | Needs a person at a terminal: a check step would be weakened or protected files changed |

---

## 6. State, checkpointing and recovery (`state.py`, `context.py`)

One JSON file per workflow: `workflows/<id>.json`, lock `workflows/<id>.lock`, logs `logs/<id>/<n>.log`, copies of protected files `copies/<id>/<sha256>` (files up to 1 MiB, to show diffs), plus `stats.json` and `saved/<name>.json` in the state folder. Files are created with mode 600, folders 700. Nothing is ever written into the user's project.

**Workflow ID:** sortable, e.g. `20261210-1432-k7q2` (date-time + 4 random base36 chars).

```json
{
  "kinet": 1,
  "id": "20261210-1432-k7q2",
  "state": "failed",
  "created_at": "2026-12-10T14:32:05Z",
  "updated_at": "2026-12-10T14:33:41Z",
  "cwd": "/Users/me/app",
  "shell": "/bin/sh",
  "source": "npm install && npm run build && npm test",
  "env": {"NODE_ENV": "test"},
  "env_unsaved": ["API_TOKEN"],
  "context": {"git_head": "a1b2c3d", "git_status_hash": "9f8e", "boot_id": "..."},
  "runner": {"pid": null, "detached": false},
  "steps": [
    {"n": 1, "cmd": "npm install", "status": "done", "exit": 0, "started_at": "...", "duration_s": 41.2, "attempts": 1, "once": false, "context": {...}},
    {"n": 2, "cmd": "npm run build", "status": "failed", "exit": 2, "duration_s": 12.8, "attempts": 1, "stderr_tail": "...", "once": false},
    {"n": 3, "cmd": "npm test", "status": "pending", "once": false}
  ],
  "edits": [{"at": "...", "op": "replace", "step": 2, "from": "npm run build", "to": "npm run build:prod"}]
}
```

- **Step states:** `pending`, `running`, `done`, `failed`, `interrupted`, `stalled`, `skipped`. Steps carry `once: true|false`. A once-step that has ever reached `running` records `started_once: true`.
- **Workflow states:** `running`, `detached`, `failed`, `interrupted`, `paused`, `finished`, `abandoned`.
- Record `context` (git HEAD + hash of `git status --porcelain`, skipped quietly outside git) per step when it finishes.

### Write protocol
1. Take an exclusive `fcntl.flock` on `<id>.lock` for the whole run; if held → exit 5 with a clear message.
2. Before launching a step: set `running`, save PID, start time, boot ID; write.
3. After it exits: set `done`/`failed` with exit code and duration; write.
4. Every write: serialize to `<id>.json.tmp`, `flush` + `os.fsync`, copy current file to `.bak`, `os.replace` tmp over real.
5. On load: invalid JSON → fall back to `.bak` and warn `recovered_from_backup`. Unknown schema version → refuse clearly.
6. A step `running` whose PID is dead or whose boot ID differs → `interrupted` with note "outcome unknown".

### Resume rule
`continue` runs from the first step whose status is not `done` or `skipped`. Before running, compare saved per-step context with the current git HEAD/status. If they differ, warn which completed steps finished before the change and suggest `kinet rerun N`, then continue after a 3-second countdown (Ctrl+C to stop). In `--json` mode: no countdown, include warning `stale_context`. **Warn only; never block.**

### Run-once steps
A step with `once: true` and `started_once: true` is never started again by `continue`, `retry` or `rerun`. Refuse with exit 7 and the message from mockup 19. `kinet rerun N --force-once` overrides after a confirmation (`--yes` in non-interactive mode).

### Side-effect warning list (heuristic, documented as such)
Before **retrying**, **rerunning**, or **continuing into** a step that has already been attempted and matches any of these, ask for confirmation (or require `--yes`; an approval given via `retry`/`rerun` covers one start — owner decision 2026-12-10): `git push`, `npm publish`, `pip upload`/`twine upload`, `docker push`, `kubectl apply|delete`, `terraform apply|destroy`, `rm -rf`, `curl -X (POST|PUT|DELETE|PATCH)`, `deploy`, `release`, `migrate`. Warning code: `side_effect_risk`.

### Check steps and protected files (added 2026-12-11, owner decision)
- **Check steps** (`-c`, `check: true`): a test, lint or typecheck. An edit weakens one if it removes it,
  unmarks it, changes its command, skips it, makes it `done` without running it, or changes the built-in
  `cd`/`export` steps before it. This is judged by comparing the steps before and after every edit (matched by
  a stable `sid`), so it also covers `undo` and the menus. Retry, rerun and inserting other steps are free.
  Abandoning a workflow whose check steps have not passed also needs approval.
- **Protected files** (`--protect GLOB`, saved as `protect`): `.gitignore`-like patterns relative to the
  workflow's folder (`*.test.ts` at any depth, `tests/**` anchored). `.git` and `node_modules` are skipped
  unless named; symlinks are not followed; more than 50,000 matches is a usage error. Kinet saves a SHA-256 per
  file (`protected`) at the start and after each step, and copies small files to `copies/<id>/` so changes
  can be shown as a diff. Steps from the original run (`origin` absent) or made by an approved edit may change
  them (the fingerprints are updated), but this is recorded as `changed_during_step` and shown, because a
  concurrent edit looks the same. A step added or edited by a repair that changes them stops the run (exit 8,
  `guard_stop`, explained by `kinet explain`). Before any resume, changes since the last fingerprints need
  approval.
- A new run in a folder whose newest workflow is waiting or abandoned and had more checks or protected
  patterns is allowed, with warning `protection_dropped`, recorded in the new workflow's audit.
- **Approval** is a `[y/N]` question in an interactive terminal only. Otherwise exit 8 with
  `protected_files_changed` (with `files`) or `check_step_protected` (with `weakened`) and a `next` action
  `ask_user`. Approvals are appended to `audit` (never removed; `undo` marks them `undone`).
- Kinet **suggests** `-c` for test-like commands and `--protect` for the config files checks read (even ones
  that don't exist yet); it never applies them. Every JSON result has a `guard` section, and the summary, `status`, `log` and `explain` show
  `Checks weakened: none` or what was weakened and who approved it.
- This is a guard rail and an audit trail, not a security boundary: anything running as the same user can
  edit files and Kinet's state, or fake a terminal. The docs must say so.

### Edit log and undo
Every `replace`, `insert`, `skip`, `rerun` appends to `edits` with enough data to reverse it. `undo` reverses the last edit.

### Lifetime stats
When a workflow finishes, add its time-not-rerun (sum of `duration_s` of steps that were `done` before the latest resume and were not rerun) to `stats.json` with a timestamp. `history --stats` shows this month and all time.

---

## 7. Running steps (`runner.py`, `detach.py`)

- Run each step as `["/bin/sh", "-c", cmd]` with the workflow's `cwd` and `env`, in a **new session** (`start_new_session=True`) so signals can go to its whole process group.
- **Output capture (pseudo-terminal):** when stdout is a terminal, run the child on a pty (`pty`/`os.openpty`, `select` loop) so colors, progress bars and prompts behave normally, while also writing output to `logs/<id>/<n>.log` and keeping the last 40 lines as `stderr_tail`. Forward the user's keystrokes to the child. When not a terminal (or `--json`), use pipes: child output goes to **stderr** of Kinet and to the log, so stdout stays clean for JSON.
- **Signals:** on SIGINT/SIGTERM, forward to the child's process group, wait up to 5 s, then SIGKILL; mark `interrupted`; save; exit 130/143.
- **Stall detection:** track time since the last output byte. Past `--stall` (default 10 minutes), mark `stalled`, stop the step (SIGTERM → SIGKILL), show mockup 18, exit 6. The last printed line is shown because it often reveals a hidden prompt.
- **Non-interactive input:** in `--json` or non-terminal mode, the child's stdin is `/dev/null`, so a hidden "Continue? [y/N]" fails at once instead of hanging an agent.
- **Timeout:** `--timeout` is a hard per-step limit; same handling as stall, exit 6.
- **Pause:** `kinet pause` writes a `pause` request file; the runner checks it between steps and stops with state `paused`.
- **Detach (`--detach`):** double fork + `os.setsid`, redirect stdio to the log, background runner owns the lock and runs steps. The foreground prints mockup 17 and exits 0. `status`, `log`, `pause` work from any terminal. A restart still stops it; on next load the step becomes `interrupted (outcome unknown)`.
- **Notifications (`--notify`):** on finish or failure, use `osascript -e 'display notification …'` on macOS or `notify-send` on Linux if present; silently skip if neither exists.

---

## 8. Human output (`render.py`, `menu.py`)

Restrained and readable. Two colors with meaning: green = done, red = failed; amber for edits/warnings; everything else default or gray. Respect `NO_COLOR`. Use ASCII fallbacks when the terminal encoding isn't UTF-8.

**Symbols:** `✓` done · `✗` failed · `●` running · `○` pending · `◌` stalled · `↷` skipped. ASCII: `ok`, `x`, `*`, `-`, `~`, `>`.

**Every screen ends with a `Next:` line or a key menu naming the exact command.**

### Mockups (layout reference; match closely)

**1. Run in progress**
```
→ kinet  3 steps  ·  ~/app  ·  id 20261210-1432-k7q2

✓ 1/3  npm install                         41.2s
● 2/3  npm run build
  > app@1.0.0 build
  > tsc -p .
```

**2. Failure (terminal shows a key menu; non-terminal shows a Next: line instead)**
```
✗ 2/3  npm run build                exit 2  12.8s
  src/app.ts(14,3): error TS2304: Cannot find name 'config'.
○ 3/3  npm test                            pending

Stopped at step 2. Step 1 is saved and will not rerun.

What next?  [c]ontinue  [r]eplace  [i]nsert  [s]kip  [e]xplain  [q]uit
>
```

**3. Status**
```
workflow 20261210-1432-k7q2  ·  failed  ·  ~/app  ·  14:33

✓ 1  npm install            41.2s
✗ 2  npm run build          exit 2   12.8s
○ 3  npm test

Next: kinet continue
```

**4. Replace and continue**
```
$ kinet replace 2 'npm run build:prod'
↻ step 2  npm run build  →  npm run build:prod

✓ 1/3  npm install                 done earlier · not rerun
✓ 2/3  npm run build:prod                  15.1s
✓ 3/3  npm test                             8.4s
```

**5. Completion summary**
```
✓ Finished 3 steps in 23.5s  (1 repair)
  About 41s saved by not rerunning step 1 (based on its last run time).
```

**6. Staleness warning**
```
! Files changed since steps 1–2 finished (git status differs).
  They will not rerun. If that is wrong:  kinet rerun 1
  Continuing in 3s — press Ctrl+C to stop.
```

**7. Retry with side-effect warning**
```
$ kinet retry 4
! Step 4 looks like it may change something outside this machine:
    git push origin main
  Running it again could repeat that change. Retry anyway? [y/N]
```

**8. Unsupported syntax**
```
✗ Kinet can't split this safely: found '||' at top level.
  Supported between steps: &&
  Or give each step separately:
    kinet run -s 'make || true' -s 'make test'
```

**9. History**
```
ID                   STATE      STEPS  DIR        UPDATED
20261210-1432-k7q2   failed     1/3    ~/app      14:33
20261209-0915-b3x8   finished   5/5    ~/infra    yesterday
20261208-2201-p0m1   paused     2/6    ~/data     2 days ago
```

**10. Guided menu (`kinet`, workflow waiting)**
```
$ kinet
Kinet · ~/app · failed at step 2 of 3

  ✓ 1  npm install
  ✗ 2  npm run build          exit 2
  ○ 3  npm test

  c  Continue from step 2        r  Replace step 2
  i  Insert a step before 2      s  Skip step 2
  e  Explain the failure         x  Export as a script
  h  History                     ?  All commands

Choose:
```

**11. Guided menu (nothing waiting)**
```
$ kinet
No workflow waiting in ~/app.

  Start one:      kinet run 'npm install && npm test'
  Recover last:   kinet last      (last failed command: make deploy)
  Past runs:      kinet history
```

**12. Fix without retyping**
```
$ kinet fix
Edit step 2 (Enter to save and continue, Ctrl+C to cancel):
> npm run build:prod
```

**13. Typo correction**
```
$ kinet contniue
Kinet has no command 'contniue'. Did you mean continue? [Y/n]
```

**14. Help, examples first**
```
$ kinet help
Kinet — Keep moving.

  Run steps and keep progress     kinet run 'npm install && npm run build'
  Pick up after a failure         kinet continue
  Change the step that failed     kinet fix
  See what went wrong             kinet why
  Save the version that worked    kinet export

  Every command: kinet help all   Details: kinet help <command>
```

**15. Explain**
```
$ kinet explain
Step 2 of 3 failed: npm run build   (exit 2, 12.8s)
Directory: ~/app   Git: main @ a1b2c3d, 2 files changed since step 1
Last error lines:
  src/app.ts(14,3): error TS2304: Cannot find name 'config'.
Done: 1 (npm install)   Still to run: 3 (npm test)

For an AI assistant: kinet explain --json
```

**16. Export**
```
$ kinet export --sh > setup.sh
✓ Wrote 3 steps to setup.sh (1 repaired: step 2 is now npm run build:prod)
```
Exported script:
```
#!/bin/sh
# Generated by Kinet from workflow 20261210-1432-k7q2 (finished)
set -e
npm install
npm run build:prod   # replaced 'npm run build' during repair
npm test
```
Skipped steps are written as comments. Built-in `cd`/`export` steps are written as normal shell lines. Secret-looking exports are written as `export API_TOKEN=...  # set this yourself`.

**17. Detached run**
```
$ kinet run --detach 'make data && make train && make report'
→ kinet  3 steps · detached · id 20261210-1610-p4c1
  Safe to close this terminal. Check in with: kinet status

$ kinet status
workflow 20261210-1610-p4c1 · detached · step 2 of 3 · 18m
✓ 1  make data      4m 12s
● 2  make train     13m 50s, still printing
○ 3  make report
```

**18. Stalled step**
```
◌ 2/3  npm run deploy           stalled · no output for 10m
  It may be waiting for input. Last line printed:
    ? Deploy to production? (y/N)
  Stopped the step. Next: kinet fix   (add a non-interactive flag such as --yes)
```

**19. Run-once protection**
```
$ kinet rerun 4
✗ Step 4 is run-once and has already started:
    npm publish
  Running it again could publish twice. To override: kinet rerun 4 --force-once
```

**20. Lifetime stats**
```
$ kinet history --stats
This month:  23 workflows · 41 repairs · about 3.2 hours not rerun
All time:   118 workflows · about 14.6 hours not rerun
```

**21. Shell prompt segment** — `kinet prompt` prints `✗ 2/3` (or nothing), e.g. `~/app ✗ 2/3 $`

### Discoverability rules (`menu.py`, `cli.py`)
- Menus and prompts appear **only** when stdin and stdout are both terminals and `--json` is not set.
- Key menus read a single key (`termios`/`tty` raw mode, restored on exit even after errors).
- Typo correction uses `difflib.get_close_matches` over verbs + aliases (cutoff ~0.75). Ask `[Y/n]`; never run a guess without asking. In non-terminal mode, print the suggestion and exit 2.
- `help` leads with examples; `help <command>` starts with 2–3 examples, then options.

---

## 9. Machine-readable output for agents (`jsonout.py`, `mcp.py`)

`--json` on any command prints **exactly one JSON object** to stdout and nothing else.

```json
{
  "kinet": 1,
  "ok": false,
  "command": "continue",
  "workflow": {
    "id": "20261210-1432-k7q2",
    "state": "failed",
    "cwd": "/Users/me/app",
    "steps": [
      {"n": 1, "cmd": "npm install", "status": "done", "exit": 0, "duration_s": 41.2, "once": false},
      {"n": 2, "cmd": "npm run build", "status": "failed", "exit": 2, "duration_s": 12.8,
       "stderr_tail": "src/app.ts(14,3): error TS2304: Cannot find name 'config'.",
       "log": "/Users/me/.local/state/kinet/logs/20261210-1432-k7q2/2.log", "once": false},
      {"n": 3, "cmd": "npm test", "status": "pending", "once": false}
    ]
  },
  "failed_step": 2,
  "warnings": [{"code": "stale_context", "message": "..."}],
  "next": [
    {"action": "continue", "argv": ["kinet", "continue", "--json"]},
    {"action": "replace", "argv": ["kinet", "replace", "2", "<cmd>", "--json"]},
    {"action": "skip", "argv": ["kinet", "skip", "2", "--json"]}
  ],
  "time_saved_s": 41.2
}
```

- `"kinet": 1` is the schema version. Within version 1, fields may be added, never removed or renamed.
- Warning codes: `stale_context`, `side_effect_risk`, `env_not_saved`, `recovered_from_backup`, `stalled`, `run_once_refused`,
  `protected_files_changed`, `check_step_protected`, `check_suggested`, `protect_suggested`, `protect_no_match`,
  `protection_dropped`.
- Errors: `{"kinet":1,"ok":false,"error":{"code":"...","message":"..."}}` with the matching exit code.
- `kinet explain --json` returns `{failed_step, cmd, exit, stderr_tail, git_changes, cwd, done_steps, remaining_steps}`.
- `--events`: one JSON line per event on stdout: `step_started`, `step_output` (chunk), `step_finished`, `step_stalled`, `workflow_finished`.

### MCP server (`kinet mcp`)
JSON-RPC 2.0 over stdin/stdout, newline-delimited, implemented with the standard library (`json`, `sys`). Implement `initialize`, `tools/list`, `tools/call`. Tools: `run`, `status`, `explain`, `replace`, `insert`, `skip`, `retry`, `continue`, `export`. Each tool calls the same internal functions as the CLI and returns the same JSON envelope as text content. Never prompt; return `needs_confirmation` errors instead.

### Agent docs
- `docs/agents.md`: about 30 lines — when to wrap a command sequence in `kinet run --json`, how to read `failed_step` and `next`, how to repair with `replace`/`insert`/`skip`, how to resume.
- `skills/kinet/SKILL.md`: an Agent Skill with the same guidance and a frontmatter `name`/`description`.
- A paste-in snippet for `AGENTS.md` / `CLAUDE.md` in the README.

---

## 10. Testing (`tests/`, `unittest` only)

Every test uses a temporary `KINET_HOME`. Steps are tiny shell commands (`true`, `false`, `exit 3`, `sleep 1`, `echo x >> counter`) so the suite runs fast.

| Layer | Must prove |
| --- | --- |
| Parser | `&&` inside quotes not split; escaped quotes; each refused construct refused; empty steps rejected; `cd`/`export` recognized |
| State | Round-trip; truncated file falls back to `.bak`; unknown schema refused; permissions 600 |
| Engine | Fail at step 2 → `continue` runs only 2 and 3; replace/insert/skip renumber correctly; `done` never set on non-zero exit |
| Side-effect counting | Each step appends to a counter file; after fail/continue every line appears exactly once |
| Signals | SIGINT during `sleep` → `interrupted`, exit 130, child gone; SIGKILL the runner → next load marks outcome unknown |
| Locks | Two concurrent `continue` → one runs, the other exits 5 |
| Run-once | `-o` step refused on `rerun`/`retry` (exit 7); runs again only with `--force-once` |
| Stall/timeout | Silent step past short `--stall` → `stalled`, exit 6; a step reading stdin fails at once in `--json` mode |
| Detach | Detached run survives its parent exiting; `status` from a new process reads progress |
| Export | Exported script, run in a clean folder, performs exactly the repaired steps |
| Menus | Driven through a pty with scripted keys; absent when stdout is a pipe |
| Typo correction | Close misspellings suggest the right verb; nonsense does not |
| JSON contract | Output validates against `tests/schema_example.json`; stdout is pure JSON even when steps print a lot |
| MCP | Scripted client sends real requests; every tool's response matches the JSON contract |
| Golden output | `status` text with `NO_COLOR=1` matches snapshot files |
| End-to-end | The installed `kinet` command runs in subprocesses; exit codes checked |

CI: GitHub Actions on `ubuntu-latest` and `macos-latest`, Python 3.9 and 3.13 (plus one version in between). (Python 3.9 on Linux runs on `ubuntu-24.04`: `ubuntu-latest`, now 26.04, has no 3.9 build.)

---

## 11. Packaging and release

- `pipx install kinet-cli` / `uv tool install kinet-cli` (recommended in README), `pip install kinet-cli`.
- Zipapp (`python -m zipapp`) `kinet.pyz` attached to each GitHub release.
- The owner's own Homebrew tap: `brew install <owner>/tap/kinet`.
- Release workflow: tag `vX.Y.Z` → build wheel, sdist, zipapp → publish to PyPI with **trusted publishing** (no stored token) → attach files to the GitHub release.
- **Do not publish anything to PyPI, Homebrew or GitHub releases without the owner's explicit go-ahead.**

### README must include
Logo (`assets/logo.png`), one-line description, the 60-second demo (run → fail → fix → continue), install commands, quoting rules (`kinet run '…'` needs quotes), supported syntax, the limitations list (fresh shell per step; `cd`/`export` built-ins only; pipes are not `pipefail`; time-saved is an estimate; no Windows yet), the agent snippet, and the MIT license.

---

## 12. Build roadmap

Work through these in order. Each step ends with tests passing. **At the end of each milestone, stop, summarize what was built and how to try it, and wait for the owner before starting the next milestone.**

### Milestone 1 — Core (about 3–5 hours)
1. Repo setup: `pyproject.toml` with the `kinet` entry point, `src/kinet_cli/`, `tests/`, MIT license, README stub, `.gitignore`, GitHub Actions CI.
2. `parser.py` with tests first (section 4).
3. `state.py`: dataclasses, atomic JSON, `.bak`, permissions, `flock`, state folder resolution, `stats.json` (section 6).
4. `context.py`: cwd, git HEAD, status hash, boot ID (Linux `/proc/sys/kernel/random/boot_id`; macOS `sysctl -n kern.boottime`).
5. `runner.py` basic: `/bin/sh -c` in a new session, inherit the terminal for now; record exit and duration; mark `running` before and result after.
6. Signals and stale-PID/boot detection.
7. `cli.py`: `run` (string, `-s`, `--dry-run`), `continue`, `status`, `history`; current-workflow lookup; `--id`.
8. `render.py`: mockups 1–5, 8, 9; `Next:` lines; `NO_COLOR`; ASCII fallback.
9. `jsonout.py`: `--json` everywhere, `next` actions, exit 4 instead of prompting.
10. Exit codes; end-to-end tests with the installed commands.

### Milestone 2 — Repair (about 1 day)
11. `retry` (`--times`, `--delay`), `skip`, `replace` (with prefilled editing), `insert --before/--after`; edit log; auto-continue unless `--no-run`.
12. `rerun N`, `undo`.
13. Run-once steps (`-o`, exit 7, `--force-once`); side-effect warning list with `--yes`.
14. Staleness warning on `continue` (mockup 6).

### Milestone 3 — Reliability (about 1–2 days)
15. Pseudo-terminal capture + logs; `log` command.
16. Stall detection, `--timeout`, `/dev/null` stdin in non-terminal mode, exit 6.
17. `detach.py` (`--detach`), status/log/pause from any terminal.
18. `pause`, `abandon`, `clean --older-than`, `doctor`.

### Milestone 4 — Discoverability (about 1 day)
19. `menu.py`: guided menu (mockups 10–11) and failure key menu (mockup 2).
20. Typo correction, aliases, examples-first `help` (mockups 13–14).
21. Shell completions (bash, zsh, fish — complete verbs and step numbers with their commands), `prompt`, `--notify`, `history --stats`.

### Milestone 5 — Reuse and agents (about 1–2 days)
22. `explain`, `export --sh/--md`, `last` (read `$HISTFILE`, or `~/.zsh_history` / `~/.bash_history`), `save` / `run @name`, `run -f`.
23. `--events` stream.
24. `mcp.py` and its tests.
25. `docs/agents.md`, `skills/kinet/SKILL.md`, README.
26. Packaging: release workflow, zipapp, Homebrew tap formula (prepared, not published), release checklist. Ask the owner before tagging v1.0.0.

---

## 13. Working rules for Claude Code

- The owner is not a programmer. Explain progress in plain language: what was built, how to try it (exact commands to copy), and what's next.
- Do not add runtime dependencies. If something seems to need one, stop and explain the trade-off.
- Do not change product decisions in this file on your own (names, commands, exit codes, hard rules). If something in this spec is wrong or impossible, stop and explain the problem with options.
- Keep features inside the brief. Rejected on purpose: parallel steps, conditional branches, config files, built-in AI fixes, remote sync, web dashboards.
- Commit after each completed roadmap step with a clear message. Never push, publish or create public repos without asking.
- Run the full test suite before saying a milestone is done.

### Decisions already made (defaults — do not reopen without asking)
| Decision | Chosen |
| --- | --- |
| Shell for steps | `/bin/sh` |
| Repair commands | Auto-continue; `--no-run` to opt out |
| Staleness | Warn only |
| State location | Per-user state folder, never in the project |
| License | MIT (confirmed 2026-12-10) |
| Minimum Python | 3.9 |
| Command | `kinet` (single command; renamed from `superfluid`/`sfl` on 2026-12-10) |

### Open items to check before public release (owner)
- Done 2026-12-10: no Homebrew formula/cask, Debian package or known tool installs a `kinet` command; the
  new logo (`assets/logo.png`) is the owner's. Known nearby names: KiNET (Signify's lighting protocol) and the
  Keras team's `kinetic` command. See RELEASE.md.
- Trademark check with a lawyer only if Kinet is ever sold commercially.
