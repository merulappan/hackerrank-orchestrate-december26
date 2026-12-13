"""Campaign planner package.

This package shares its name with Python's stdlib ``code`` module. If the
checkout is imported as ``code`` (for example by pytest), re-export the stdlib
console helpers while retaining this package's submodule path.
"""
import importlib.util
import sysconfig
from pathlib import Path

_stdlib_file=Path(sysconfig.get_path('stdlib'))/'code.py'
_spec=importlib.util.spec_from_file_location('_python_stdlib_code',_stdlib_file)
if _spec and _spec.loader:
    _stdlib=importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_stdlib)
    for _name in ('InteractiveInterpreter','InteractiveConsole','compile_command'):
        globals()[_name]=getattr(_stdlib,_name)
