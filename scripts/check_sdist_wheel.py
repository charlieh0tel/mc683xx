"""Fails unless the wheel pip builds from the sdist carries the stubs and
py.typed, which only the python-source layout puts in the sdist
(crates/python/pyproject.toml).  Run by release.yml's sdist job.

  check_sdist_wheel.py WHEEL
"""

import sys
import zipfile

# The files a typed package's wheel must hold (PEP 561).
TYPED = {"mc683xx/__init__.pyi", "mc683xx/py.typed"}

with zipfile.ZipFile(sys.argv[1]) as wheel:
    missing = sorted(TYPED - set(wheel.namelist()))
if missing:
    sys.exit(f"the sdist's wheel lacks {missing}")
