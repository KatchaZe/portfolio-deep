"""Round K10c (2026-12-11): the import read after a deploy.

E193: one Drive client (one httplib2.Http) was shared by every thread; the push worker and
     a fetch worker's folder lookup used one socket and the lookup timed out. Clients are
     per thread now; the pull's _find_id caches the store folder (GDRIVE_FOLDER_ID first).
E194: the folder lookup is retried once after a timeout; every call of the read runs with
     min(15 s, time left) as its socket timeout, so 45 s is a hard cap.
E197: the coverage chip also warns when the DCF coverage is below 1.5x.
"""
import os
import socket
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sources import gdrive_store as g                     # noqa: E402
from tests._harness import check, run_suite                # noqa: E402

FOLDER = "FOLDER-OF-PORTFOLIO"
FILES = [{"id": "P", "name": "portfolio.json", "parents": [FOLDER], "body": b"{}"},
         {"id": "C", "name": "consensus_import.json", "parents": [FOLDER],
          "body": b'{"schema": "consensus-import/1", "records": []}'}]


class Req:
    def __init__(self, svc, kind, fn):
        self.svc, self.kind, self.fn = svc, kind, fn

    def execute(self):
        self.svc.env.on_call(self.svc, self.kind)
        return self.fn()


class FakeSvc:
    """A Drive service whose calls go through env.on_call (busy flags, clock, errors)."""
    def __init__(self, env, role):
        self.env, self.role, self.owner = env, role, threading.get_ident()
        self.calls = []
        self.busy = False

    def files(self):
        svc = self

        class F:
            def list(self, q=None, **kw):
                import re
                svc.calls.append(("list", q))
                name = re.search(r"name = '([^']+)'", q).group(1)
                hits = [dict(id=f["id"], name=f["name"], parents=f["parents"]) for f in FILES if f["name"] == name]
                return Req(svc, "list", lambda: {"files": hits})

            def get(self, fileId=None, fields=None, **kw):
                svc.calls.append(("get", fileId))
                f = next(x for x in FILES if x["id"] == fileId)
                return Req(svc, "get", lambda: {"parents": f["parents"]})
        return F()


class Env:
    def __init__(self):
        self.built = []
        self.now = 0.0
        self.slept = []
        self.errors = []            # [(role, kind, exception)] raised once each, in order
        self.hang = set()           # roles whose calls hang until the socket timeout
        self.lock = threading.Lock()

    def build(self, creds):
        svc = FakeSvc(self, creds)
        with self.lock:
            self.built.append(svc)
        return svc

    def on_call(self, svc, kind):
        if svc.busy:                # another thread is mid-request on this very client
            raise socket.timeout("The read operation timed out")
        t = g.current_timeout()
        for i, (role, k, e) in enumerate(self.errors):
            if role == svc.role and k == kind:
                self.errors.pop(i)
                if isinstance(e, socket.timeout):
                    self.now += t or g.CLIENT_TIMEOUT_S
                else:
                    self.now += 1.0
                raise e
        if svc.role in self.hang:
            self.now += t or g.CLIENT_TIMEOUT_S
            raise socket.timeout("timed out")
        self.now += 0.1


def _with(env, fn, folder_env=None):
    keep = (g.enabled, g._build, g._credentials, g._download, g._service, g._reader, g._store_creds,
            g._reader_creds, dict(g._ids), g._store_folder_id, g._sleep, g._clock, os.environ.get("GDRIVE_FOLDER_ID"))
    g.enabled = lambda: True
    g._build = env.build
    g._credentials = lambda scopes: "reader" if any("readonly" in s for s in scopes) else "store"
    g._download = lambda svc, fid: (env.on_call(svc, "media"), next(f["body"] for f in FILES if f["id"] == fid))[1]
    g._service = g._reader = g._store_creds = g._reader_creds = None
    g._ids.clear()
    g._store_folder_id = None
    g._sleep = lambda x: (env.slept.append(x), setattr(env, "now", env.now + x))
    g._clock = lambda: env.now
    os.environ.pop("GDRIVE_FOLDER_ID", None)
    if folder_env:
        os.environ["GDRIVE_FOLDER_ID"] = folder_env
    g._reset_clients()
    try:
        return fn()
    finally:
        (g.enabled, g._build, g._credentials, g._download, g._service, g._reader, g._store_creds,
         g._reader_creds, ids, g._store_folder_id, g._sleep, g._clock, fe) = keep
        g._ids.clear(); g._ids.update(ids)
        os.environ.pop("GDRIVE_FOLDER_ID", None)
        if fe is not None:
            os.environ["GDRIVE_FOLDER_ID"] = fe
        g._reset_clients()


def _read():
    return g.read_store_folder_json("consensus_import.json")


def test_E193_one_client_per_thread_and_a_busy_shared_client():
    env = Env()

    def body():
        main = g._client()
        main.busy = True            # the push worker is mid-upload on ITS client
        out = {}

        def worker():
            out["svc"] = g._client()
            out["res"] = _read()
        t = threading.Thread(target=worker)
        t.start(); t.join()
        main.busy = False
        return main, out
    main, out = _with(env, body)
    check(out["svc"] is not main, "a second thread gets its own client (its own Http)")
    check(out["res"][1] == "ok", "the import read in a worker is not stalled by the busy client of another thread",
          str(out["res"]))
    check(len({s.owner for s in env.built if s.role == "store"}) == 2, "two store clients, one per thread")
    # the pre-K10c failure, reproduced on purpose: the SAME client busy in another thread
    env2 = Env()

    def shared():
        g._service = env2.build("store")
        g._service.busy = True
        return _read()
    r = _with(env2, shared)
    check(r[1] == "error" and "timed out" in r[2], "a shared busy client reproduces the live timeout", str(r))


def test_E193_folder_cached_from_the_pull():
    env = Env()

    def body():
        store = g._client()
        g._find_id(store, g.REMOTE_NAME)          # what drive_pull does first
        n = len(store.calls)
        r = _read()
        return store, n, r
    store, n, r = _with(env, body)
    check(g.REMOTE_NAME and r[1] == "ok" and len(store.calls) == n,
          "after the pull the import read makes no folder lookup", str(store.calls))
    env = Env()

    def with_env_folder():
        r = _read()
        return [c for s in env.built if s.role == "store" for c in s.calls], r
    calls, r = _with(env, with_env_folder, folder_env=FOLDER)
    check(r[1] == "ok" and calls == [], "GDRIVE_FOLDER_ID set: no lookup at all", str(calls))


def test_E194_folder_lookup_timeout_retried_once():
    env = Env()
    env.errors = [("store", "list", socket.timeout("The read operation timed out"))]
    r = _with(env, _read)
    check(r[1] == "ok" and env.slept == [2.0], "a timed-out folder lookup is retried once, then reads", f"{r} {env.slept}")
    check(env.now <= g.READ_DEADLINE_S, "inside the deadline", str(env.now))
    env = Env()
    env.errors = [("store", "list", socket.timeout("timed out"))] * 3
    r = _with(env, _read)
    check(r[1] == "error" and env.slept == [2.0] and "2 attempts" in r[2],
          "a second lookup timeout is not retried again", f"{r} {env.slept}")
    env = Env()
    env.errors = [("reader", "list", socket.timeout("timed out"))]
    r = _with(env, _read)
    check(r[1] == "error" and env.slept == [], "a timeout on the read itself is still not retried", f"{r} {env.slept}")


def test_E194_hard_deadline_fast_failure_then_slow_attempt():
    env = Env()
    env.errors = [("store", "list", ConnectionResetError("Connection reset by peer"))]
    env.hang = {"reader"}           # attempt 2: every read call hangs to its socket timeout
    seen = []
    real = g._set_timeout

    def spy(svc, secs):
        seen.append(secs)
        real(svc, secs)
    g._set_timeout = spy
    try:
        r = _with(env, _read)
    finally:
        g._set_timeout = real
    budgets = [x for x in seen if x != g.CLIENT_TIMEOUT_S]
    check(r[1] == "error" and env.now <= g.READ_DEADLINE_S + 1e-9,
          "reset at 1 s, then a hanging attempt: stops at the 45 s hard cap", f"{env.now:.1f}s {r}")
    check(budgets and max(budgets) <= g.META_TIMEOUT_S, "every call's socket timeout <= 15 s", str(budgets))
    check(seen[-1] == g.CLIENT_TIMEOUT_S, "the thread's client timeout is restored to 30 s afterwards", str(seen[-3:]))
    env = Env()
    env.hang = {"store"}
    r = _with(env, _read)
    check(env.now <= g.READ_DEADLINE_S + 1e-9 and env.slept == [2.0],
          "a dead Drive: lookup 15 s, retry 15 s, stop (<= 45 s)", f"{env.now:.1f}s {env.slept}")


def test_E197_coverage_warns_on_a_low_dcf_coverage():
    from domain.engine import deep_v82 as E
    from types import SimpleNamespace as NS
    f = NS(operating_income=10.0, interest_expense=4.0)          # TTM 2.5x
    w = E._coverage_display(f, NS(coverage=1.2))
    check(w["kd_coverage_shown_x"] == 1.2 and w["kd_coverage_warn"] and "EBIT ของ DCF" in w["kd_coverage_warn"],
          "DCF 1.2x, TTM 2.5x: shown 1.2x with a warning", str(w))
    w = E._coverage_display(f, NS(coverage=3.0))
    check(not w["kd_coverage_warn"], "both >= 1.5x: no warning", str(w))
    w = E._coverage_display(NS(operating_income=4.0, interest_expense=4.0), NS(coverage=3.0))
    check(w["kd_coverage_warn"] and "ความสามารถชำระดอกเบี้ยจริงวันนี้ต่ำ" in w["kd_coverage_warn"], "TTM 1.0x: the TTM warning")


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K10C TESTS PASSED")
