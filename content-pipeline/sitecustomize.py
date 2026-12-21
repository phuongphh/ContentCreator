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


class _TestModuleFinder:
    """Disable dotenv as soon as a top-level `test_*` module is imported.

    Covers runners whose argv doesn't reveal a test run (e.g. `python -`
    with unittest discovery). Runs before the test module body executes, so
    before any `config` import it triggers. Never loads anything itself.
    """

    @staticmethod
    def find_spec(name, path=None, target=None):
        if path is None and name.startswith("test_"):
            _disable_dotenv()
        return None


if _is_test_run(getattr(sys, "orig_argv", [])):
    _disable_dotenv()
else:
    sys.meta_path.insert(0, _TestModuleFinder)
