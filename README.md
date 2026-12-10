<p align="center"><img src="assets/logo.png" alt="Superfluid" width="160"></p>

# Superfluid

*Keep moving.*

A resilient command runner for humans and AI.

Superfluid runs a sequence of shell commands, saves progress after every step,
and when a step fails lets you fix the problem and continue from the failed
step instead of starting over.

```sh
sfl run 'npm install && npm run build && npm test'
# build fails → fix it →
sfl continue        # resumes at the build step; npm install is not rerun
```

> **Status:** early development. Not yet published to PyPI.

## Try it from a checkout

```sh
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/sfl run 'echo one && false && echo three'
```

Quote the whole sequence: `sfl run '…'`. Steps are split only on `&&`.
To use `||`, `;` or other shell syntax inside a step, give each step with `-s`:

```sh
sfl run -s 'make || true' -s 'make test'
```

## License

MIT — see [LICENSE](LICENSE).
