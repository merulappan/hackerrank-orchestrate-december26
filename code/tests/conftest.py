"""Expose this repository's `code` package alongside Python's stdlib `code`.

Some pytest plugins import the standard-library module first. Keep its public
attributes intact and add this checkout's package path so submodules resolve.
"""
import sys
from pathlib import Path

import code as stdlib_code

repo_package=str(Path(__file__).resolve().parents[1])
if not hasattr(stdlib_code,'__path__'):
    stdlib_code.__path__=[]
if repo_package not in stdlib_code.__path__:
    stdlib_code.__path__.append(repo_package)
