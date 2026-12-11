# Release checklist

Nothing in this list happens automatically. Publishing to PyPI, Homebrew or GitHub releases needs the
owner's explicit go-ahead, and the first public release is v1.0.0.

**Released:** v1.0.0 on 2026-12-10 — https://pypi.org/project/kinet-cli/1.0.0/ and
https://github.com/ARCFrontierSystems/kinet/releases/tag/v1.0.0. Homebrew tap published the same day at
https://github.com/ARCFrontierSystems/homebrew-tap (`brew install arcfrontiersystems/tap/kinet`); its CI builds
the formula from source and runs `brew test` and `brew audit --strict` on Linux and macOS.
Latest: v1.1.0 on 2026-12-11 (check steps and protected files), https://pypi.org/project/kinet-cli/1.1.0/;
the tap formula was updated the same day.

## 1. Decisions for the owner (before v1.0.0)

- [x] **License:** MIT (owner confirmed 2026-12-10).
- [x] **Name:** renamed from Superfluid to **Kinet** (owner decision, 2026-12-10). Base Compute's Superfluid
      (https://superfluid.sh) already used the `superfluid` command, the PyPI name `superfluid-cli` and the
      `SUPERFLUID_HOME` variable. Checks for Kinet, all on 2026-12-10:
      - **Command `kinet`:** no Homebrew formula or cask, no Debian package with a path containing `bin/kinet`,
        and no known tool installs it.
      - **Packages:** `kinet-cli` is free on PyPI and npm. The plain name `kinet` is taken on PyPI (a 2018
        library for Color Kinetics lights) and npm (a 2022 animation library); neither installs a command.
      - **Nearby names:** KiNET is Signify's (Philips Color Kinetics) lighting network protocol, a different
        field. The Keras team's Kinetic (https://github.com/keras-team/kinetic) installs a `kinetic` command:
        the two only meet in Tab completion, and their settings and import names differ.
- [x] **Logo:** new Kinet logo from the owner in `assets/logo.png` (2026-12-10).
- [ ] **Trademark:** only if Kinet is ever sold commercially, check with a lawyer (include KiNET above).
- [x] **GitHub owner:** `ARCFrontierSystems` (filled in 2026-12-10); repository `ARCFrontierSystems/kinet`.

## 2. One-time setup (owner)

- [ ] Create the GitHub repository and push `main` (CI runs on Ubuntu and macOS, Python 3.9/3.11/3.13).
- [ ] On GitHub, create an environment named `pypi` (Settings → Environments). Optionally require approval.
- [ ] On PyPI, add a **trusted publisher** for the project `kinet-cli` (Account → Publishing → Add a
      pending publisher): owner and repository, workflow `release.yml`, environment `pypi`. No token is stored.
- [ ] Create the tap repository `ARCFrontierSystems/homebrew-tap`.

## 3. Each release

- [ ] All CI checks are green on `main`.
- [ ] Set the version in `src/kinet_cli/__init__.py` (for example `1.0.0`). The release workflow refuses
      a tag that does not match it.
- [ ] Remove the "pre-release" status note from `README.md` (first release only).
- [ ] Try it from a clean install: `pipx install .` then `kinet doctor` and the README demo.
- [ ] Commit, then tag and push the tag (owner): `git tag v1.0.0 && git push origin v1.0.0`.
      The **Release** workflow builds the wheel, sdist and `kinet.pyz`, tests them, publishes to PyPI,
      and creates the GitHub release with all files attached.
- [ ] Check https://pypi.org/project/kinet-cli/ and `pipx install kinet-cli` on another machine.

## 4. Homebrew (after PyPI)

- [ ] In `packaging/homebrew/kinet.rb` set `url` to the sdist on PyPI and `sha256` to its checksum
      (`curl -sL <url> | shasum -a 256`), and the `homepage`.
- [ ] Test locally: `brew install --build-from-source ./packaging/homebrew/kinet.rb`,
      `brew test kinet`, `brew audit --strict --new kinet`.
- [ ] Copy the formula to `ARCFrontierSystems/homebrew-tap` as `Formula/kinet.rb` and push.
      Users then run `brew install arcfrontiersystems/tap/kinet`.

## Build locally without publishing

```sh
python -m pip install build && python -m build      # dist/*.whl and dist/*.tar.gz
python scripts/build_zipapp.py                      # dist/kinet.pyz
```
