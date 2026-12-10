"""Build superfluid.pyz, a single-file zipapp that runs with any Python 3.9+.

    python scripts/build_zipapp.py [OUTPUT]      (default: dist/superfluid.pyz)

Standard library only. Run it with:  python3 superfluid.pyz --version
"""

import os
import shutil
import sys
import tempfile
import zipapp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.join(ROOT, "src", "superfluid_cli")


def build(output: str) -> str:
    output = os.path.abspath(output)
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(PACKAGE, os.path.join(tmp, "superfluid_cli"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        with open(os.path.join(tmp, "__main__.py"), "w") as f:
            f.write("import sys\nfrom superfluid_cli.cli import main\nsys.exit(main())\n")
        zipapp.create_archive(tmp, output, interpreter="/usr/bin/env python3", compressed=True)
    return output


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist", "superfluid.pyz")))
