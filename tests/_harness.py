"""Shared runner for the suites run_tests.py starts as `python -m tests.<suite>`.

check() records a failure and keeps going, so one run reports every broken check.
Under pytest, which never calls run_suite, a failed check raises at once instead.
A plain `assert` still stops the suite at the first failure, as it always has.
"""
import atexit
import hashlib
import json
import os
import sys
import time

FAIL = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# E161 (audit F23): the user's store. A suite may read it; none may write it.
REAL_STORE = os.path.join(ROOT, "data", "portfolio.json")


def store_sha(path=None):
    """sha256 of the file (the user's store by default), or None when it does not exist."""
    path = path or REAL_STORE
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def isolate_store():
    """Point store.PATH, and PORTFOLIO_STORE_PATH for anything started later, at a temp
    copy of data/portfolio.json (an empty store when there is none). Returns the path."""
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="store_")
    path = os.path.join(d, "portfolio.json")
    if os.path.exists(REAL_STORE):
        shutil.copyfile(REAL_STORE, path)
    os.environ["PORTFOLIO_STORE_PATH"] = path
    import store
    store.PATH = path
    return path


def full_store(path=None):
    """The user's store at `path` (data/portfolio.json by default) when it is a whole
    store, else None. Suites that also check an invariant on the real store read it only
    through this: a missing, partial or old-shaped file (a sample with holdings as a list,
    no facts or results) is skipped with a note, never a failure of the suite."""
    path = path or REAL_STORE
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            s = json.load(fh)
    except ValueError:
        print("  SKIP real-store check: %s is not JSON" % path)
        return None
    if not (isinstance(s, dict) and all(isinstance(s.get(k), dict) for k in ("holdings", "facts", "results"))):
        print("  SKIP real-store check: %s is not a whole store (holdings, facts, results)" % path)
        return None
    return s


def check(ok, label, detail=""):
    print(("  ok   " if ok else "  FAIL ") + label + (("  -> " + detail) if detail and not ok else ""))
    if not ok:
        FAIL.append(label)
        if os.environ.get("PYTEST_CURRENT_TEST"):   # review C18: pytest never reaches run_suite
            raise AssertionError(label + (("  -> " + detail) if detail else ""))


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", None, ""}
NET_ATTEMPTS = []


class NetworkCut(OSError):
    pass


def moat_cap_off():
    """For a suite whose fair values were worked by hand before the moat cap (2026-12-26):
    it tests its own rule, and tests/test_moat_durability.py tests the cap."""
    import config
    config.MOAT_EXCESS_CAP.update(wide=None, narrow=None)


def cut_network():
    """Every suite is offline by contract, so results do not depend on Yahoo, SEC or
    Damodaran being up that day. Refuse any non-loopback connection; the app's own
    fallbacks (bundled snapshots, cached files) then run, the same on every machine.
    Blocked hosts are listed at exit so a suite that leans on a fetch is visible."""
    import socket
    # The user's PC holds the real Drive credentials; no suite may see them.
    for var in [v for v in os.environ if v.startswith("GDRIVE_")]:
        del os.environ[var]

    def _host(addr):
        return addr[0] if isinstance(addr, tuple) else addr

    def _refuse_remote(host):
        if host not in _LOCAL_HOSTS:
            NET_ATTEMPTS.append(str(host))
            raise NetworkCut("test suites are offline: tried to reach %r" % (host,))

    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect
    real_create = socket.create_connection

    def getaddrinfo(host, *a, **k):
        _refuse_remote(host)
        return real_getaddrinfo(host, *a, **k)

    def connect(self, addr):
        _refuse_remote(_host(addr))
        return real_connect(self, addr)

    def create_connection(addr, *a, **k):
        _refuse_remote(_host(addr))
        return real_create(addr, *a, **k)

    socket.getaddrinfo, socket.socket.connect = getaddrinfo, connect
    socket.create_connection = create_connection
    # A proxy on loopback would hide the real destination from the check above.
    for var in list(os.environ):
        if var.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            del os.environ[var]
    atexit.register(_report_blocked)


def _report_blocked():
    if NET_ATTEMPTS:
        sys.stdout.flush()
        print("(offline) blocked: " + ", ".join(sorted(set(NET_ATTEMPTS))), file=sys.stderr)


class MonkeyPatch:
    """The part of pytest's monkeypatch fixture the suites use (setattr, undo), so a
    pytest-style test also runs under run_tests.py, where pytest is not a dependency."""

    def __init__(self):
        self._saved = []

    def setattr(self, target, name, value):
        self._saved.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    def undo(self):
        while self._saved:
            target, name, value = self._saved.pop()
            setattr(target, name, value)


def need_node():
    """Skip the running test when Node.js is missing (the user's PC). CI pins Node."""
    import shutil
    import unittest
    if not shutil.which("node"):
        raise unittest.SkipTest("node not available")


def _call(fn):
    import unittest
    try:
        return _call_now(fn)
    except unittest.SkipTest as e:
        print("SKIP %s: %s" % (fn.__name__, e))


def _call_now(fn):
    import inspect
    params = inspect.signature(fn).parameters
    if "monkeypatch" not in params:
        return fn()
    mp = MonkeyPatch()
    try:
        return fn(**{"monkeypatch": mp})
    finally:
        mp.undo()


def run_suite(ns, ok_msg):
    """Run the module's own test_* functions in definition order, then report.
    A test that asks for `monkeypatch` gets MonkeyPatch, undone after it."""
    module = ns["__name__"]
    before = store_sha()
    saved = open(REAL_STORE, "rb").read() if before else None
    try:
        for name, fn in list(ns.items()):
            if name.startswith("test_") and callable(fn) and getattr(fn, "__module__", None) == module:
                _call(fn)
    finally:
        if store_sha() != before:              # E161: put the user's store back, then fail
            if saved is not None:
                with open(REAL_STORE, "wb") as fh:
                    fh.write(saved)
            check(False, "the suite left data/portfolio.json as it found it (E161)",
                  "it was rewritten; restored from the copy taken before the suite")
    print()
    if FAIL:
        suite = os.path.splitext(os.path.basename(ns["__file__"]))[0]
        print(suite + " FAILED:", "; ".join(FAIL))
        sys.exit(1)
    print(ok_msg)


def age_data_files(data_dir, frozen_at):
    """Give every file under data_dir one mtime, 90 days before frozen_at.

    Each cache TTL compares a file's mtime with the clock. A snapshot runs under a
    frozen clock, so a fresh clone or a plain `cp -r` (mtimes later than the frozen
    instant) would flip cached reads into fetches and the snapshot would drift."""
    stamp = time.mktime(time.strptime(frozen_at, "%Y-%m-%d %H:%M:%S")) - 90 * 86400
    for base, _dirs, files in os.walk(data_dir):
        for name in files:
            os.utime(os.path.join(base, name), (stamp, stamp))


# The golden and ui baselines are LOCAL (gitignored): they are built from data/, which
# holds the owner's holdings and changes on every refresh or Drive pull. So a baseline
# records the inputs it was pinned on, and a check on different inputs says so instead
# of reporting a drift that code did not cause.
def data_fingerprint(root):
    digest = hashlib.sha1()
    data_dir = os.path.join(root, "data")
    for base, dirs, files in os.walk(data_dir):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(base, name)
            digest.update(os.path.relpath(path, data_dir).encode("utf-8"))
            with open(path, "rb") as fh:
                digest.update(hashlib.sha1(fh.read()).digest())
    return digest.hexdigest()[:16]


def save_pinned_inputs(stamp_path, root):
    with open(stamp_path, "w", encoding="utf-8") as fh:
        json.dump({"data_sha1": data_fingerprint(root)}, fh)
        fh.write("\n")


def baseline_gate(name, baseline_path, stamp_path, root):
    """None when the check may run; else (exit_code, message) to stop with."""
    if not os.path.exists(baseline_path):
        return 0, (f"{name}: no local baseline at {os.path.relpath(baseline_path, root)} "
                   f"(it is gitignored because it holds portfolio data); skipped. "
                   f"Pin one on a commit you trust: python -m tests.{name} --update")
    try:
        with open(stamp_path, encoding="utf-8") as fh:
            pinned = json.load(fh).get("data_sha1")
    except (OSError, ValueError):
        pinned = None
    current = data_fingerprint(root)
    if pinned != current:
        return 1, (f"{name.upper()} INPUT CHANGED: data/ is not what the baseline was pinned on "
                   f"(pinned {pinned}, now {current}), so a drift would not be a code check. "
                   f"Confirm the code is what you think (git status), then re-pin: "
                   f"python -m tests.{name} --update")
    return None
