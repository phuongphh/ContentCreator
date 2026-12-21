"""Test-only: keep a host .env from overriding test environments.

Python imports `sitecustomize` at interpreter start (content-pipeline is on
sys.path via PYTHONPATH=.), i.e. before any test module or `config` is
imported, so it covers full discovery and single-file runs alike.

It only acts when the interpreter was launched as a test run
(`-m unittest`, `-m pytest`, or a `test_*.py` script). Production pipeline, bot
and CLI processes never match, so they keep config.py's
`load_dotenv(override=True)`. Application defaults are untouched.
"""
import os
import sys


def _is_test_run(argv):
    for arg in argv[1:]:
        if arg in ("unittest", "pytest"):
            return True
        base = os.path.basename(arg)
        if base.startswith("test_") and base.endswith(".py"):
            return True
    return False


def _disable_dotenv():
    try:
        import dotenv
    except ImportError:
        return
    dotenv.load_dotenv = lambda *args, **kwargs: False


if _is_test_run(getattr(sys, "orig_argv", [])):
    _disable_dotenv()
