"""
Run every test suite.  python run_tests.py

A suite is any tests/test_*.py; each runs in its own `python -m` subprocess, so each
must end in an `if __name__ == "__main__":` block (checked below, since a suite
without one imports cleanly, runs nothing and exits 0). Other modules in tests/ are
helpers or manual tools unless listed in EXTRA. EXTRA are the system-level guards
(see docs/REVIEW_PROCESS.md) and run last.

test_extract / test_engine need the captured fixtures in tests/fixtures/
(run `python -m tools.capture` once, or commit the fixtures to the repo).
"""
import ast
import os
import subprocess
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SUITE_FILES = sorted(Path(HERE, "tests").glob("test_*.py"))
EXTRA = ["tests.replay_snapshot", "tests.golden_snapshot", "tests.audit2"]
TESTS = ["tests." + p.stem for p in SUITE_FILES] + EXTRA


# Every suite runs with the network cut (tests/_harness.cut_network): a suite that
# reaches the internet fails, even when the code under test swallows the error.
OFFLINE_LAUNCH = ("import runpy, sys; from tests import _harness; _harness.cut_network(); "
                  "t = sys.argv[1]; sys.argv = [t]; runpy.run_module(t, run_name='__main__', alter_sys=True)")


def _has_main_block(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(isinstance(node, ast.If)
               and ast.unparse(node.test) == "__name__ == '__main__'"
               for node in tree.body)


def main():
    from tests._harness import REAL_STORE, store_sha
    store_before = store_sha()
    # Windows reads and prints in cp1252, which has no Thai
    env = dict(os.environ, PYTHONUTF8="1")
    failed = ["tests.%s (no __main__ block, so it runs nothing)" % p.stem
              for p in SUITE_FILES if not _has_main_block(p)]
    for t in TESTS:
        print("=" * 60)
        print("RUN", t)
        print("=" * 60)
        r = subprocess.run([sys.executable, "-c", OFFLINE_LAUNCH, t], cwd=HERE, env=env)
        if r.returncode != 0:
            failed.append(t)
    store_after = store_sha()
    print("\n" + "=" * 60)
    print("data/portfolio.json sha256 before %s after %s: %s"
          % ((store_before or "-")[:12], (store_after or "-")[:12],
             "unchanged" if store_after == store_before else "CHANGED"))
    if store_after != store_before:          # E161: no suite writes the user's store
        failed.append("%s was rewritten by the run" % REAL_STORE)
    if failed:
        print("FAILED:", ", ".join(failed))
        sys.exit(1)
    print("ALL TEST SUITES PASSED OK")


if __name__ == "__main__":
    main()
