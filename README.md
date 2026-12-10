<p align="center"><img src="assets/logo.png" alt="Superfluid" width="160"></p>

# Superfluid

*Keep moving.*

**A resilient command runner for humans and AI.** Superfluid runs a sequence of shell commands, saves
progress after every step, and when a step fails lets you (or an AI coding agent) repair the workflow and
continue from the failed step instead of starting over.

> **Status:** pre-release. The install commands below work once version 1.0 is published.

## The 60-second demo

```console
$ sfl run 'npm install && npm run build && npm test'
→ superfluid  3 steps  ·  ~/app  ·  id 20261210-1432-k7q2

✓ 1/3  npm install                         41.2s
✗ 2/3  npm run build                exit 2  12.8s
  src/app.ts(14,3): error TS2304: Cannot find name 'config'.
○ 3/3  npm test                            pending

Stopped at step 2. Step 1 is saved and will not rerun.

$ sfl fix                     # edit the failed command in place, or fix your code and run: sfl continue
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
pipx install superfluid-cli        # recommended
uv tool install superfluid-cli     # also recommended
pip install superfluid-cli
```

Or download `superfluid.pyz` from a GitHub release and run it with `python3 superfluid.pyz`, or use
Homebrew: `brew install <owner>/tap/superfluid`. You get two commands, `sfl` and `superfluid`; they are
the same. Python 3.9 or newer on macOS or Linux. No other dependencies, no accounts, no network access,
no telemetry.

## Everyday use

| You want to | Run |
| --- | --- |
| Run steps and keep progress | `sfl run 'npm install && npm run build'` |
| Pick up after a failure | `sfl continue` |
| Change the step that failed | `sfl fix` (or `sfl replace 2 'new command'`) |
| Add or skip a step | `sfl insert --before 2 'npm ci'` · `sfl skip` |
| See what went wrong | `sfl why` · `sfl log` |
| Save the version that worked | `sfl export > setup.sh` · `sfl save release` then `sfl run @release` |
| Run in the background | `sfl run --detach '…'`, then `sfl status` / `sfl pause` from any terminal |
| Turn the command you just ran into a workflow | `sfl last` |
| See everything | `sfl help all` |

Typing just `sfl` in a terminal opens a menu for the workflow waiting in the current folder. Repair
commands (`fix`, `insert`, `skip`, `retry`) continue automatically; add `--no-run` to only make the change.
`sfl undo` reverses the last repair.

## Quoting and supported syntax

Put the whole sequence in **single quotes**: `sfl run '…'`. Without quotes your shell runs the `&&` itself
and Superfluid only sees the first command.

- Steps are split **only on `&&`** at the top level (not inside quotes).
- Pipes (`|`) and redirects (`>`, `<`, `2>&1`) inside a step are fine.
- `||`, `;`, `&`, `|&`, `$( )` and backticks outside quotes, `<<` here-documents, `( )` subshells and line
  breaks are **refused** with a clear message, never guessed at. Give such steps one at a time with `-s`:
  `sfl run -s 'make || true' -s 'make test'`. `-s` steps are run exactly as written.
- `-o 'npm publish'` adds a **run-once** step, which is never started a second time.
- `-f steps.txt` reads one step per line (`#` comments and blank lines are ignored).
- `sfl run --dry-run '…'` shows how a string will be split, without running anything.

## Limitations

- **Each step runs in a fresh `/bin/sh`.** Shell state does not carry over between steps, except through
  the two built-in steps below.
- **`cd <dir>` and `export NAME=value` are the only built-ins.** As whole steps they change the folder and
  environment of later steps. Values of variables whose names look secret (`TOKEN`, `KEY`, `SECRET`,
  `PASSWORD`, …) are never saved; after a restart, export them in your shell again.
- **Pipes are not `pipefail`.** A pipeline's exit code is that of its last command, as in `/bin/sh`.
- **Time saved is an estimate**, based on how long the skipped steps took when they last ran.
- **Changed-file warnings** compare `git status` and `HEAD`; outside git there is no such check.
- **No Windows support yet.** macOS and Linux only.

## For AI coding agents

Every command takes `--json` (exactly one JSON object on stdout, never a prompt) and `--events` (one JSON
line per event). `sfl explain --json` summarises a failure. `sfl mcp` starts an MCP server with the same
tools; for example in Claude Code: `claude mcp add superfluid -- sfl mcp`. See [docs/agents.md](docs/agents.md)
and the Agent Skill in [skills/superfluid](skills/superfluid/SKILL.md).

Paste this into your `AGENTS.md` or `CLAUDE.md`:

```markdown
## Running command sequences
When running two or more dependent shell commands (install, build, test, deploy), use Superfluid:
`sfl run --json 'cmd1 && cmd2 && cmd3'`. If `ok` is false, read `failed_step`, the step's `stderr_tail`
and `next`; fix the cause, then repair with `sfl replace N '<cmd>' --json`, `sfl insert --before N '<cmd>' --json`,
`sfl skip N --json`, or `sfl continue --json` after editing files. Completed steps are not rerun.
Never pass `--yes` to re-run a step flagged `side_effect_risk` (e.g. git push, npm publish) unless repeating
it is safe.
```

## Where things are kept

Workflow state and logs live in `$SUPERFLUID_HOME`, else `$XDG_STATE_HOME/superfluid`, else
`~/.local/state/superfluid` (macOS too), with private permissions. Nothing is ever written into your project.
`sfl clean` removes old finished workflows; `sfl doctor` checks the setup.

## Shell integration

```sh
eval "$(sfl completions zsh)"                                  # ~/.zshrc (after compinit)
eval "$(sfl completions bash)"                                 # ~/.bashrc
sfl completions fish > ~/.config/fish/completions/sfl.fish     # fish
PS1='$(sfl prompt) '"$PS1"                                     # shows e.g. ✗ 2/3 (zsh: setopt prompt_subst)
```

## License

MIT. See [LICENSE](LICENSE).
