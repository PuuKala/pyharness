#!/usr/bin/env python3
"""Bundle the package into one runnable file: dist/pyharness.pyz.

    python3 build.py
    python3 dist/pyharness.pyz --help

The archive holds only the package's .py files and needs nothing but Python.
"""
import pathlib
import shutil
import tempfile
import zipapp

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "dist" / "pyharness.pyz"

with tempfile.TemporaryDirectory() as tmp:
    stage = pathlib.Path(tmp)
    (stage / "pyharness").mkdir()
    for f in (ROOT / "pyharness").glob("*.py"):
        shutil.copy2(f, stage / "pyharness" / f.name)
    (stage / "__main__.py").write_text("from pyharness.__main__ import main\nmain()\n")
    OUT.parent.mkdir(exist_ok=True)
    zipapp.create_archive(stage, OUT, interpreter="/usr/bin/env python3", compressed=True)

print(f"built {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")
