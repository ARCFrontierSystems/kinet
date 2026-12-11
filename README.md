<p align="center"><img src="https://raw.githubusercontent.com/ARCFrontierSystems/kinet/main/assets/logo.png" alt="Kinet" width="480"></p>

# Kinet

*Keep moving.*

**A resilient command runner for humans and AI.** Kinet runs a sequence of shell commands, saves
progress after every step, and when a step fails lets you (or an AI coding agent) repair the workflow and
continue from the failed step instead of starting over.

## The 60-second demo

<p align="center"><img src="https://raw.githubusercontent.com/ARCFrontierSystems/kinet/main/assets/demo.gif" alt="Kinet demo: npm install runs, the TypeScript build fails, a missing step is inserted from Kinet's menu, and the run continues without reinstalling" width="900"></p>

The same idea as text:

```console
$ kinet run 'npm install && npm run build && npm test'
→ kinet  3 steps  ·  ~/app  ·  id 20261210-1432-k7q2

✓ 1/3  npm install                         41.2s
✗ 2/3  npm run build                exit 2  12.8s
  src/app.ts(14,3): error TS2304: Cannot find name 'config'.
○ 3/3  npm test                            pending

Stopped at step 2. Step 1 is saved and will not rerun.

$ kinet fix                     # edit the failed command in place, or fix your code and run: kinet continue
Edit step 2 (Enter to save and continue, Ctrl+C to cancel):
> npm run build:prod
↻ step 2  npm run build  →  npm run build:prod

✓ 1/3  npm install                 done earlier · not rerun
✓ 2/3  npm run build:prod                  15.1s
✓ 3/3  npm test                             8.4s
✓ Finished 3 steps in 23.5s  (1 repair)
  About 41s saved by not rerunning step 1 (based on its last run time).
```

## Install

```sh
pipx install kinet-cli        # recommended
uv tool install kinet-cli     # also recommended
pip install kinet-cli
```

Or download `kinet.pyz` from a GitHub release and run it with `python3 kinet.pyz`, or use
Homebrew: `brew install arcfrontiersystems/tap/kinet`. This installs the `kinet` command.
Python 3.9 or newer on macOS or Linux. No other dependencies, no accounts, no network access,
no telemetry.

## Everyday use

| You want to | Run |
| --- | --- |
| Run steps and keep progress | `kinet run 'npm install && npm run build'` |
| Pick up after a failure | `kinet continue` |
| Change the step that failed | `kinet fix` (or `kinet replace 2 'new command'`) |
| Add or skip a step | `kinet insert --before 2 'npm ci'` · `kinet skip` |
| See what went wrong | `kinet why` · `kinet log` |
| Save the version that worked | `kinet export > setup.sh` · `kinet save release` then `kinet run @release` |
| Run in the background | `kinet run --detach '…'`, then `kinet status` / `kinet pause` from any terminal |
| Turn the command you just ran into a workflow | `kinet last` |
| See everything | `kinet help all` |

Typing just `kinet` in a terminal opens a menu for the workflow waiting in the current folder. Repair
commands (`fix`, `insert`, `skip`, `retry`) continue automatically; add `--no-run` to only make the change.
`kinet undo` reverses the last repair.

## Quoting and supported syntax

Put the whole sequence in **single quotes**: `kinet run '…'`. Without quotes your shell runs the `&&` itself
and Kinet only sees the first command.

- Steps are split **only on `&&`** at the top level (not inside quotes).
- Pipes (`|`) and redirects (`>`, `<`, `2>&1`) inside a step are fine.
- `||`, `;`, `&`, `|&`, `$( )` and backticks outside quotes, `<<` here-documents, `( )` subshells and line
  breaks are **refused** with a clear message, never guessed at. Give such steps one at a time with `-s`:
  `kinet run -s 'make || true' -s 'make test'`. `-s` steps are run exactly as written.
- `-o 'npm publish'` adds a **run-once** step, which is never started a second time.
- `-f steps.txt` reads one step per line (`#` comments and blank lines are ignored).
- `kinet run --dry-run '…'` shows how a string will be split, without running anything.

## Keeping checks honest

When an AI agent repairs a failing workflow, the easiest way to make a failing test "pass" is to weaken the
test. Kinet can refuse that:

```
kinet run -s 'npm ci' -s 'npm run build' -c 'npm test' --protect 'tests/**' --protect package.json
```

- `-c 'cmd'` marks a **check step** (a test, lint or typecheck). Skipping it, replacing its command, adding,
  changing or removing a `cd`/`export` step before it (which changes where or how it runs), abandoning the
  workflow before it passes, or any other edit that would weaken it (including through `kinet undo`) needs a
  person's approval.
- `--protect GLOB` names **protected files**. Kinet fingerprints them (works outside git too) when the run
  starts and after every step. If they changed before a resume, or a step that a repair added or edited
  changed them, Kinet stops and shows the exact files with a short diff (`kinet explain` shows it again).
  Steps from the original run may update them, but that is always shown in the summary, because a change
  made by something else while such a step runs looks the same.
- Patterns are relative to the workflow's folder. One without a slash (`*.test.ts`) matches at any depth;
  `tests/**` matches everything under `tests/`. `.git` and `node_modules` are skipped unless named.
- **Only a person can approve**, by answering a question in an interactive terminal. `--yes`, `--json`,
  `--events`, detached runs and the MCP server can't. Agents get exit **8** with the error
  `protected_files_changed` or `check_step_protected`, and a `next` hint telling them to stop and ask you.
- Kinet suggests `-c` for commands that look like tests (`npm test`, `pytest`, `go test`, …) and suggests
  protecting the config files those checks read (`package.json`, `pytest.ini`, …), including ones that don't
  exist yet, since creating one can change what a check does. It never applies them on its own.
- Starting a new workflow in the same folder with fewer checks or protected files than the one still waiting
  (or abandoned) there is allowed, but recorded and shown in the new workflow's summary.
- Every approval is recorded. The summary, `kinet status`, `kinet log`, `kinet explain` and the JSON
  output end with a plain line such as `Checks weakened: none` or
  `Checks weakened: step 3 skipped ('npm test') (approved in terminal)`.

This is a guard rail and a record, not a security boundary. Protection only exists if whoever starts the
workflow sets it (and dropping it later is recorded), and anything running as your user (including an agent with a shell) can still edit files
and run tests outside Kinet, edit Kinet's state folder, or fake a terminal. What it guarantees is that a
check can't be weakened *through Kinet* without a person saying yes, and that any approved weakening shows up.

## Limitations

- **Each step runs in a fresh `/bin/sh`.** Shell state does not carry over between steps, except through
  the two built-in steps below.
- **`cd <dir>` and `export NAME=value` are the only built-ins.** As whole steps they change the folder and
  environment of later steps. Values of variables whose names look secret (`TOKEN`, `KEY`, `SECRET`,
  `PASSWORD`, …) are never saved; after a restart, export them in your shell again.
- **Pipes are not `pipefail`.** A pipeline's exit code is that of its last command, as in `/bin/sh`.
- **Time saved is an estimate**, based on how long the skipped steps took when they last ran.
- **Changed-file warnings** compare `git status` and `HEAD`; outside git there is no such check (protected
  files are checked by content, in or outside git).
- **Checks and protected files are a guard rail, not a sandbox** (see [Keeping checks honest](#keeping-checks-honest)).
- **No Windows support yet.** macOS and Linux only.

## For AI coding agents

Every command takes `--json` (exactly one JSON object on stdout, never a prompt) and `--events` (one JSON
line per event). `kinet explain --json` summarises a failure. `kinet mcp` starts an MCP server with the same
tools; for example in Claude Code: `claude mcp add kinet -- kinet mcp`. See [docs/agents.md](https://github.com/ARCFrontierSystems/kinet/blob/main/docs/agents.md)
and the Agent Skill in [skills/kinet](https://github.com/ARCFrontierSystems/kinet/blob/main/skills/kinet/SKILL.md).

Paste this into your `AGENTS.md` or `CLAUDE.md`:

```markdown
## Running command sequences
When running two or more dependent shell commands (install, build, test, deploy), use Kinet:
`kinet run --json 'cmd1 && cmd2 && cmd3'`. If `ok` is false, read `failed_step`, the step's `stderr_tail`
and `next`; fix the cause, then repair with `kinet replace N '<cmd>' --json`, `kinet insert --before N '<cmd>' --json`,
`kinet skip N --json`, or `kinet continue --json` after editing files. Completed steps are not rerun.
Never pass `--yes` to re-run a step flagged `side_effect_risk` (e.g. git push, npm publish) unless repeating
it is safe. If a run-once step is refused (exit 7), it already started: check whether it actually took effect,
then `kinet skip N --json` if it did, or `kinet rerun N --force-once --yes --json` and `kinet continue --json`
if it did not. If unsure, ask.
Mark test, lint and typecheck steps with `-c` and protect test files and their config with `--protect`
(e.g. `kinet run --json -s 'npm ci' -c 'npm test' --protect 'tests/**' --protect package.json`). Never make a
check pass by weakening it. If a result has exit 8 (`protected_files_changed` or `check_step_protected`), stop
and ask the user; do not try to work around it.
```

## Where things are kept

Workflow state and logs live in `$KINET_HOME`, else `$XDG_STATE_HOME/kinet`, else
`~/.local/state/kinet` (macOS too), with private permissions. For `--protect`, copies of protected files up to
1 MiB are kept there too (to show diffs). Nothing is ever written into your project.
`kinet clean` removes old finished workflows; `kinet doctor` checks the setup.

## Shell integration

```sh
eval "$(kinet completions zsh)"                                  # ~/.zshrc (after compinit)
eval "$(kinet completions bash)"                                 # ~/.bashrc
kinet completions fish > ~/.config/fish/completions/kinet.fish     # fish
PS1='$(kinet prompt) '"$PS1"                                     # shows e.g. ✗ 2/3 (zsh: setopt prompt_subst)
```

## License

MIT. See [LICENSE](https://github.com/ARCFrontierSystems/kinet/blob/main/LICENSE).
