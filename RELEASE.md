# Release checklist

Nothing in this list happens automatically. Publishing to PyPI, Homebrew or GitHub releases needs the
owner's explicit go-ahead, and the first public release is v1.0.0.

## 1. Decisions for the owner (before v1.0.0)

- [x] **License:** MIT (owner confirmed 2026-12-10).
- [x] **`sfl` name** (checked 2026-12-10): no conflict found. Homebrew has no `sfl` formula or cask; Debian
      stable has no package with a path containing `bin/sfl`; PyPI has no `sfl` project; the npm package
      `sfl` is a CSS library with no command. (Ubuntu's search site did not respond; its packages largely
      come from Debian.) macOS ships `/usr/bin/sfltool`, a different name, which only affects Tab completion.
- [x] **Homebrew name** (checked 2026-12-10): no `superfluid` formula or cask in Homebrew.
- [x] **Logo** (checked 2026-12-10): clearly different from the Superfluid crypto protocol's (superfluid.org)
      logo, a green rounded square of block shapes with a capitalised "Superfluid". Ours is a slanted
      two-ribbon "S" with a lowercase wordmark in white on black. Any confusion would come from the name,
      not the logo.
- [ ] **NEW: a second developer tool named Superfluid** (found 2026-12-10). Base Compute's Superfluid
      (https://superfluid.sh, https://github.com/basecompute/superfluid, Apache-2.0, public since November
      2026) runs AI models locally and launches coding agents. It already uses:
      - the PyPI name **`superfluid-cli`** (our chosen package name),
      - a **`superfluid`** command (one of our two commands),
      - the **`SUPERFLUID_HOME`** environment variable (our state folder setting).
      Decide: keep the Superfluid name with a different package name, only the `sfl` command and a
      different variable, or rename the product before v1.0.0.
- [ ] **Trademark:** only if Superfluid is ever sold commercially, check with a lawyer.
- [ ] **GitHub owner name:** replace `<owner>` / `OWNER` in `README.md` and `packaging/homebrew/superfluid.rb`.

## 2. One-time setup (owner)

- [ ] Create the GitHub repository and push `main` (CI runs on Ubuntu and macOS, Python 3.9/3.11/3.13).
- [ ] On GitHub, create an environment named `pypi` (Settings → Environments). Optionally require approval.
- [ ] On PyPI, add a **trusted publisher** for the project `superfluid-cli` (Account → Publishing → Add a
      pending publisher): owner and repository, workflow `release.yml`, environment `pypi`. No token is stored.
- [ ] Create the tap repository `<owner>/homebrew-tap`.

## 3. Each release

- [ ] All CI checks are green on `main`.
- [ ] Set the version in `src/superfluid_cli/__init__.py` (for example `1.0.0`). The release workflow refuses
      a tag that does not match it.
- [ ] Remove the "pre-release" status note from `README.md` (first release only).
- [ ] Try it from a clean install: `pipx install .` then `sfl doctor` and the README demo.
- [ ] Commit, then tag and push the tag (owner): `git tag v1.0.0 && git push origin v1.0.0`.
      The **Release** workflow builds the wheel, sdist and `superfluid.pyz`, tests them, publishes to PyPI,
      and creates the GitHub release with all files attached.
- [ ] Check https://pypi.org/project/superfluid-cli/ and `pipx install superfluid-cli` on another machine.

## 4. Homebrew (after PyPI)

- [ ] In `packaging/homebrew/superfluid.rb` set `url` to the sdist on PyPI and `sha256` to its checksum
      (`curl -sL <url> | shasum -a 256`), and the `homepage`.
- [ ] Test locally: `brew install --build-from-source ./packaging/homebrew/superfluid.rb`,
      `brew test superfluid`, `brew audit --strict --new superfluid`.
- [ ] Copy the formula to `<owner>/homebrew-tap` as `Formula/superfluid.rb` and push.
      Users then run `brew install <owner>/tap/superfluid`.

## Build locally without publishing

```sh
python -m pip install build && python -m build      # dist/*.whl and dist/*.tar.gz
python scripts/build_zipapp.py                      # dist/superfluid.pyz
```
