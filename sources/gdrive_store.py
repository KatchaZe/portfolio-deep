"""
Google Drive I/O for the JSON store (optional, free-tier persistence).

Render's free tier has an EPHEMERAL disk, so data/portfolio.json is wiped on every
redeploy. This module copies named JSON files to and from Drive. It knows nothing
about WHEN that is safe; the pull/push guard lives in store_sync.py.

On a PERSONAL Gmail account authenticate as YOURSELF via OAuth: a service account
has no Drive storage quota, so its pushes fail with 403 "storageQuotaExceeded" even
inside a folder shared with it. See GOOGLE_DRIVE_OAUTH_SETUP.md.

Auth precedence (first one whose env vars are present wins):
  1) OAuth user creds  -> GDRIVE_OAUTH_CLIENT_ID / GDRIVE_OAUTH_CLIENT_SECRET /
                          GDRIVE_OAUTH_REFRESH_TOKEN
  2) Service account   -> GDRIVE_SA_JSON (legacy; Workspace Shared Drive only)
With neither set every function is a no-op. No function here ever raises.
"""
import os
import hashlib
import io
import re
import json
import socket
import logging
import datetime as _dt

log = logging.getLogger("portfolio.gdrive")

# Live status for /api/persist and the UI badge, so a silent backup failure is
# visible. store_sync also records its guard decisions here.
STATUS = {
    "last_pull": None,        # ISO timestamp of last pull attempt
    "pull_result": None,      # "pulled" | "absent" | "error" | "local-kept"
    "last_push": None,        # ISO timestamp of last push attempt
    "push_result": None,      # "pushed" | "skipped" | "error" | "conflict"
    "last_error": None,       # str(last exception) from pull or push
    "remote_version": None,   # Drive `version` of portfolio.json we last pulled/pushed
    "remote_md5": None,       # md5 of the bytes we last pulled/pushed (content lock)
    "local_sidecar": None,    # local copy kept when a pull replaced a different file
    "conflict_file": None,    # local sidecar holding the remote copy after a conflict
    "conflict_remote": None,  # Drive name of this instance's copy during a conflict
}

REMOTE_NAME = "portfolio.json"
# drive.file: the app may only touch files it created or opened itself. It cannot see
# consensus_import.json, which the scheduled task writes through the Drive connector
# (E144), so the import reader also asks for drive.readonly. read_store_folder_json is
# the ONE caller of the read scope, and it reads one named file in the store's folder.
SCOPE_FILE = "https://www.googleapis.com/auth/drive.file"
SCOPE_READ = "https://www.googleapis.com/auth/drive.readonly"
_SCOPES = [SCOPE_FILE, SCOPE_READ]       # what tools/get_gdrive_token mints
# The portfolio.json client keeps drive.file alone in BOTH modes. OAuth: refreshing a
# token minted before E144 with a scope it was never granted fails (invalid_scope), and
# that would take the store down with the import. Service account: with drive.readonly
# the store's _find_id would see every file shared with it and could pick another
# portfolio.json (E151). So only the import reader holds the read scope.
_STORE_SCOPES = {"oauth": [SCOPE_FILE], "sa": [SCOPE_FILE], None: [SCOPE_FILE]}

_service = None          # cached Drive client
_reader = None           # cached client with the read scope (import file only)
_reader_creds = None     # its credentials: granted_scopes is known after the first call
_store_folder_id = None  # the folder that holds portfolio.json, once found
_ids = {}                # remote name -> cached Drive file id (None = not found)
_enabled = None          # None = not probed yet


def _now():
    return _dt.datetime.now().isoformat(timespec="seconds")


def _auth_mode():
    """'oauth', 'sa', or None."""
    if (os.environ.get("GDRIVE_OAUTH_REFRESH_TOKEN")
            and os.environ.get("GDRIVE_OAUTH_CLIENT_ID")
            and os.environ.get("GDRIVE_OAUTH_CLIENT_SECRET")):
        return "oauth"
    if os.environ.get("GDRIVE_SA_JSON"):
        return "sa"
    return None


def enabled():
    """True only when credentials are configured AND the google libs import.
    Probed once per process."""
    global _enabled
    if _enabled is not None:
        return _enabled
    if _auth_mode() is None:
        _enabled = False
        return False
    try:
        import googleapiclient            # noqa: F401
        import google.auth                # noqa: F401
        _enabled = True
    except Exception as e:
        log.warning("Google Drive libs missing, staying local-only: %s", e)
        _enabled = False
    return _enabled


def _credentials(scopes):
    if _auth_mode() == "oauth":
        from google.oauth2.credentials import Credentials
        return Credentials(
            None,                                   # no access token yet -> auto-refresh
            refresh_token=os.environ["GDRIVE_OAUTH_REFRESH_TOKEN"],
            client_id=os.environ["GDRIVE_OAUTH_CLIENT_ID"],
            client_secret=os.environ["GDRIVE_OAUTH_CLIENT_SECRET"],
            token_uri="https://oauth2.googleapis.com/token",
            scopes=list(scopes),
        )
    from google.oauth2 import service_account
    info = json.loads(os.environ["GDRIVE_SA_JSON"])
    return service_account.Credentials.from_service_account_info(info, scopes=list(scopes))


def _build(creds):
    from googleapiclient.discovery import build
    # httplib2's default has NO timeout: a hung socket would stall the push worker
    # (or the first-load pull) forever.
    try:
        import httplib2
        from google_auth_httplib2 import AuthorizedHttp
        return build("drive", "v3", cache_discovery=False,
                     http=AuthorizedHttp(creds, http=httplib2.Http(timeout=30)))
    except ImportError:                     # very old client libs
        return build("drive", "v3", credentials=creds, cache_discovery=False)


def _client():
    """Build (and cache) the authenticated Drive client for portfolio.json and the
    app's own auxiliary files."""
    global _service
    if _service is None:
        _service = _build(_credentials(_STORE_SCOPES[_auth_mode()]))
    return _service


def _reader_client():
    """The client with drive.readonly. Used by read_store_folder_json ONLY."""
    global _reader, _reader_creds
    if _reader is None:
        _reader_creds = _credentials(_SCOPES)
        _reader = _build(_reader_creds)
    return _reader


def _read_scope_missing():
    """True when the token's refresh answered without drive.readonly. Google then logs a
    warning and hands back a drive.file token (granular consent lets the owner untick a
    scope), and a drive.file listing of a file it did not create is simply empty, which
    would read as "absent"."""
    granted = getattr(_reader_creds, "granted_scopes", None)
    return bool(granted) and not ({SCOPE_READ, "https://www.googleapis.com/auth/drive"} & set(granted))


def _folder():
    return os.environ.get("GDRIVE_FOLDER_ID")


def _find_id(svc, name):
    """Locate `name` (inside GDRIVE_FOLDER_ID when set); cache the id."""
    if _ids.get(name):
        return _ids[name]
    q = f"name = '{name}' and trashed = false"
    if _folder():
        q += f" and '{_folder()}' in parents"
    res = svc.files().list(q=q, spaces="drive", fields="files(id, name)",
                           pageSize=1).execute()
    files = res.get("files", [])
    _ids[name] = files[0]["id"] if files else None
    return _ids[name]


def _download(svc, fid):
    from googleapiclient.http import MediaIoBaseDownload
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=fid))
    done = False
    while not done:
        _, done = dl.next_chunk()
    return buf.getvalue()


def _upload_media(data):
    """A fresh upload body over an IN-MEMORY copy of the file.

    A file-backed upload keeps the local file open for the whole request, and on
    Windows an open handle makes the racing save's `os.replace` fail, losing that
    write. A FRESH BytesIO per attempt: a consumed stream would upload zero bytes on
    the 404 re-resolve and folder-fallback retries.
    """
    from googleapiclient.http import MediaIoBaseUpload
    return MediaIoBaseUpload(io.BytesIO(data), mimetype="application/json",
                             resumable=False)


def remote_version(svc, fid):
    """Drive's `version` of file `fid` (a monotonically increasing string). Raises."""
    return remote_state(svc, fid)[0]


def remote_state(svc, fid):
    """(version, md5Checksum or None) of file `fid`. Raises."""
    meta = svc.files().get(fileId=fid, fields="version,md5Checksum").execute()
    return str(meta["version"]), meta.get("md5Checksum")


def _md5(data):
    return hashlib.md5(data).hexdigest()


def _create(svc, name, data, retry_any_failure):
    """Create `name`; returns the response dict (id, version). A hand-made folder may be invisible under the
    drive.file scope, so a failed create retries in "My Drive" root. Raises."""
    meta = {"name": name}
    if _folder():
        meta["parents"] = [_folder()]
    try:
        return svc.files().create(body=meta, media_body=_upload_media(data),
                                  fields="id,version").execute()
    except Exception as e:
        if not (_folder() or retry_any_failure):
            raise
        log.warning("Drive: create of %s failed (%s); retrying in My Drive root", name, e)
        meta.pop("parents", None)
        return svc.files().create(body=meta, media_body=_upload_media(data),
                                  fields="id,version").execute()


def _upload(name, local_path, retry_any_failure=False):
    """Create or update the remote `name` from local_path. Returns the new Drive
    version (str) or None when the response carried none, and the md5 of the bytes
    sent. Raises."""
    with open(local_path, "rb") as fh:      # read + close before the network
        data = fh.read()
    return _send(name, data, retry_any_failure), _md5(data)


def _send(name, data, retry_any_failure):
    svc = _client()
    fid = _find_id(svc, name)
    if fid:
        try:
            return _version_of(svc.files().update(
                fileId=fid, media_body=_upload_media(data),
                fields="id,version").execute())
        except Exception as e:
            # The cached id goes stale when the file is deleted/moved in Drive.
            if "404" not in str(e):
                raise
            log.warning("Drive: cached file id for %s stale (%s); re-resolving", name, e)
            _ids[name] = None
            fid = _find_id(svc, name)
            if fid:
                return _version_of(svc.files().update(
                    fileId=fid, media_body=_upload_media(data),
                    fields="id,version").execute())
    made = _create(svc, name, data, retry_any_failure)
    _ids[name] = made["id"]
    return _version_of(made)


def _version_of(resp):
    v = (resp or {}).get("version")
    return str(v) if v is not None else None


# --- portfolio.json (status-tracked; store_sync applies the data-loss guard) --- #
def _keep_differing_local(local_path, remote_bytes):
    """About to overwrite an existing local file with different bytes: keep it."""
    try:
        with open(local_path, "rb") as fh:
            local = fh.read()
    except FileNotFoundError:
        return
    if local == remote_bytes:
        return
    side = f"{local_path}.local-{_dt.datetime.now().strftime('%Y%m%d-%H%M')}"
    with open(side, "wb") as fh:
        fh.write(local)
    STATUS["local_sidecar"] = os.path.basename(side)
    log.warning("Drive pull is replacing a different local %s; the old local copy "
                "was saved to %s", local_path, side)


def drive_pull(local_path):
    """Download the remote portfolio.json onto local_path. Returns:
      "pulled" -- remote existed and was written locally
      "absent" -- Drive reachable but no remote file yet (legit first run)
      "error"  -- Drive NOT reachable / auth failed; the caller must NOT push,
                  or an empty local store would overwrite the good remote backup."""
    if not enabled():
        if _auth_mode():
            STATUS["pull_result"] = "error"
            STATUS["last_error"] = ("pull: GDRIVE_* is set but Google libs are not "
                                    "importable — pip install google-api-python-client google-auth")
            return "error"
        return "absent"
    STATUS["last_pull"] = _now()
    try:
        svc = _client()
        fid = _find_id(svc, REMOTE_NAME)
        if not fid:
            log.info("Drive: no remote portfolio.json yet (first run)")
            STATUS["pull_result"] = "absent"
            return "absent"
        # The version BEFORE the bytes: a write landing mid-download then reads as a
        # moved remote at the next push (conflict), never as the version we hold.
        version = remote_version(svc, fid)
        data = _download(svc, fid)
        json.loads(data.decode("utf-8"))            # validate before overwriting
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        if not local_path.endswith(".remote"):      # the local-wins sidecar is a scratch copy
            _keep_differing_local(local_path, data)
        # Atomic replace: readers load() lock-free and must never see a half file.
        tmp = f"{local_path}.pull.{os.getpid()}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, local_path)
        log.info("Drive: pulled portfolio.json (%d bytes)", len(data))
        STATUS["pull_result"] = "pulled"
        STATUS["remote_version"] = version
        STATUS["remote_md5"] = _md5(data)
        STATUS["last_error"] = None
        return "pulled"
    except Exception as e:
        log.error("Drive pull FAILED — push disabled until a pull succeeds "
                  "(protects the remote backup): %s", e)
        STATUS["pull_result"] = "error"
        STATUS["last_error"] = f"pull: {e}"
        return "error"


def _stash_remote(svc, fid, local_path):
    """Keep the remote copy beside the local file so neither version is lost."""
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
    side = f"{local_path}.remote-{stamp}"
    try:
        with open(side, "wb") as fh:
            fh.write(_download(svc, fid))
    except Exception as e:
        log.warning("Drive: could not save the remote copy on conflict: %s", e)
        return None
    return side


def _conflict_name():
    """portfolio.conflict-<host>-<YYYYMMDD-HHMM>.json: never the guarded name."""
    host = os.environ.get("RENDER_SERVICE_NAME") or socket.gethostname() or "host"
    host = re.sub(r"[^A-Za-z0-9-]+", "-", host).strip("-")[:24].strip("-") or "host"
    return f"portfolio.conflict-{host}-{_dt.datetime.now().strftime('%Y%m%d-%H%M')}.json"


def conflict_remote_name():
    """This conflict episode's Drive name, fixed at first use (one per episode)."""
    STATUS["conflict_remote"] = STATUS.get("conflict_remote") or _conflict_name()
    return STATUS["conflict_remote"]


def push_conflict_copy(local_path):
    """Upload the local file under this conflict episode's own Drive name. Render's
    disk is ephemeral: without this, edits made after a conflict die with the
    instance. store_sync re-pushes it on every save. True on success."""
    if not enabled():
        return False
    return drive_push_json(conflict_remote_name(), local_path)


def enter_conflict(local_path, why, remote_side):
    """Block the guarded push for the rest of this process, keep the remote copy
    (`remote_side`, already on local disk) and put the local copy on Drive."""
    STATUS["push_result"] = "conflict"
    STATUS["conflict_file"] = os.path.basename(remote_side) if remote_side else None
    STATUS["last_error"] = f"push: conflict - {why}"
    push_conflict_copy(local_path)
    log.error("Drive push BLOCKED (%s); remote copy saved to %s, local copy uploaded "
              "as %s", why, remote_side, STATUS["conflict_remote"])


def drive_push(local_path):
    """Upload local_path as the remote portfolio.json. True on success.

    Optimistic lock: the push goes ahead only when Drive's version still equals the
    one this process last pulled/pushed. A moved (or unreadable) version means
    another writer changed the remote, so it is saved beside the local file, the local
    file goes to Drive under a conflict name, and the push is refused with
    push_result == "conflict", which stays until restart."""
    if not enabled():
        return False
    if STATUS["push_result"] == "conflict":
        return False
    STATUS["last_push"] = _now()
    try:
        svc = _client()
        fid = _find_id(svc, REMOTE_NAME)
        if fid:
            try:
                current, md5 = remote_state(svc, fid)
                # Drive also bumps `version` without new bytes (seen live right after
                # our own upload): a moved version over the same content is ours.
                moved = (current != STATUS["remote_version"]
                         and not (md5 and md5 == STATUS.get("remote_md5")))
                why = f"remote version {current} != last seen {STATUS['remote_version']}"
            except Exception as e:
                moved, why = True, f"remote version unreadable: {e}"
            if moved:
                enter_conflict(local_path, why, _stash_remote(svc, fid, local_path))
                return False
        version, md5 = _upload(REMOTE_NAME, local_path)
    except Exception as e:
        log.warning("Drive push failed (kept local copy only): %s", e)
        STATUS["push_result"] = "error"
        STATUS["last_error"] = f"push: {e}"
        return False
    log.info("Drive: pushed portfolio.json")
    STATUS["push_result"] = "pushed"
    STATUS["remote_version"] = version
    STATUS["remote_md5"] = md5
    STATUS["last_error"] = None
    return True


# --- auxiliary JSON files (e.g. risk_cache.json): rebuildable, untracked ------ #
def drive_pull_json(name):
    """The parsed remote `name`, or None (disabled / absent / unreachable / invalid).
    Never touches local disk; callers merge in memory."""
    if not enabled():
        return None
    try:
        svc = _client()
        fid = _find_id(svc, name)
        if not fid:
            return None
        return json.loads(_download(svc, fid).decode("utf-8"))
    except Exception as e:
        log.warning("Drive aux pull '%s' failed (ignored): %s", name, e)
        return None


def drive_push_json(name, local_path):
    """Upload local_path as the remote `name`. True on success."""
    if not enabled():
        return False
    try:
        _upload(name, local_path, retry_any_failure=True)
    except Exception as e:
        log.warning("Drive aux push '%s' failed (kept local only): %s", name, e)
        return False
    log.info("Drive: pushed %s", name)
    return True


# --- a file someone else wrote into the store's folder (read scope) ---------- #
READ_OFF, READ_OK, READ_ABSENT = "off", "ok", "absent"
READ_NO_FOLDER, READ_NO_SCOPE, READ_ERROR, READ_PARSE = "no_folder", "no_scope", "error", "parse"


def _store_folder(svc):
    """The folder that holds portfolio.json (its parent), else GDRIVE_FOLDER_ID, else None."""
    global _store_folder_id
    if _store_folder_id:
        return _store_folder_id
    fid = _find_id(svc, REMOTE_NAME)
    if fid:
        parents = (svc.files().get(fileId=fid, fields="parents").execute() or {}).get("parents") or []
        if parents:
            _store_folder_id = parents[0]
            return _store_folder_id
    return _folder()


def _scope_problem(e):
    """True for a refused scope: the refresh grant rejects a scope the token never had
    (invalid_scope), or Drive answers 403 insufficient permissions. A rate-limit 403 is
    not a scope problem."""
    text = str(e).lower()
    if "ratelimit" in text.replace(" ", "") or "rate limit" in text:
        return False
    if "scope" in text or "insufficient" in text:
        return True
    status = getattr(getattr(e, "resp", None), "status", None)
    return str(status) == "403"


# E183 (K9d live refresh 2026-12-09: "store folder: The read operation timed out" cost the
# consensus import for the whole refresh): a FAST transient failure is tried again, up to
# READ_RETRIES times after READ_BACKOFF_S seconds.
# E188 (K10 verify 2): only fast failures are retried: a connection reset, a 5xx, a 429, or
# Drive's 403 rateLimitExceeded / userRateLimitExceeded. A timeout is not (the attempt
# already spent the client's 30 s socket timeout), nor an attempt that took
# READ_SLOW_ATTEMPT_S or more, nor scope / other 403 / 404. A retry starts only when the
# time so far + its backoff + the last attempt's length fits in READ_DEADLINE_S (45 s), so
# the read stays near 45 s in total. If every attempt fails, the detail names the LAST
# error with the attempt count.
READ_RETRIES = 2
READ_BACKOFF_S = (2.0, 5.0)
READ_DEADLINE_S = 45.0
READ_SLOW_ATTEMPT_S = 20.0
_sleep = None           # tests swap in a fake; None = time.sleep
_clock = None           # tests swap in a fake; None = time.monotonic
_RATE_LIMIT_REASONS = ("ratelimitexceeded", "userratelimitexceeded")


def _status_of(e):
    status = getattr(getattr(e, "resp", None), "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _rate_limited_403(e):
    text = (str(e) + " " + str(getattr(e, "content", b"") or b"")).lower().replace(" ", "")
    return any(r in text for r in _RATE_LIMIT_REASONS)


def _transient(e):
    """True for a FAST error worth a second try: a reset or aborted connection, an HTTP
    5xx or 429, or a 403 that is Drive's rate limit. A timeout, a scope problem, any other
    403 and a 404 are not."""
    status = _status_of(e)
    if status is not None:
        if status == 403:
            return _rate_limited_403(e)
        return status == 429 or 500 <= status < 600
    if _scope_problem(e):
        return False
    text = str(e).lower()
    # a timeout (socket.timeout, TimeoutError, or a connection error that timed out) is
    # never retried: that attempt already spent the full socket timeout
    if "timed out" in text or "timeout" in text:
        return False
    if isinstance(e, ConnectionError):
        return True
    return any(k in text for k in ("connection reset", "connection aborted", "temporarily unavailable",
                                   "broken pipe"))


def read_store_folder_json(name):
    """(parsed JSON or None, status, detail) for the ONE file called `name` whose parent
    is the store's folder: the folder that holds portfolio.json. Nothing else is listed,
    opened or read with the read scope. Never raises.

    status: ok | off (no Drive) | absent (no such file there) | no_folder | no_scope
    (old drive.file-only token, or the folder not shared with the service account)
    | error | parse. A fast transient error is retried within READ_DEADLINE_S (E183, E188)."""
    if not enabled():
        return None, READ_OFF, "Google Drive is not configured"
    import time
    sleep = _sleep or time.sleep
    clock = _clock or time.monotonic
    t0 = clock()
    attempts = 0
    while True:
        attempts += 1
        a0 = clock()
        out, exc = _read_store_folder_once(name)
        took = clock() - a0
        if exc is None:
            return out
        wait = READ_BACKOFF_S[min(attempts - 1, len(READ_BACKOFF_S) - 1)]
        retry = (_transient(exc) and attempts <= READ_RETRIES and took < READ_SLOW_ATTEMPT_S
                 and (clock() - t0) + wait + took <= READ_DEADLINE_S)
        if not retry:
            if attempts > 1:
                out = (out[0], out[1], (f"{out[2]} (after {attempts} attempts)")[:240])
            return out
        log.warning("Drive: reading %s failed (attempt %d, retrying): %s", name, attempts, exc)
        sleep(wait)


def _read_store_folder_once(name):
    """One attempt: ((json, status, detail), the exception or None)."""
    try:
        folder = _store_folder(_client())
    except Exception as e:
        return (None, READ_ERROR, f"store folder: {e}"[:200]), e
    if not folder:
        return (None, READ_NO_FOLDER, "no portfolio.json on Drive and no GDRIVE_FOLDER_ID"), None
    try:
        rd = _reader_client()
        q = f"name = '{name}' and '{folder}' in parents and trashed = false"
        res = rd.files().list(q=q, spaces="drive", fields="files(id, name, parents)",
                              orderBy="modifiedTime desc", pageSize=5).execute()
        if _read_scope_missing():
            return (None, READ_NO_SCOPE, "token granted: " + " ".join(_reader_creds.granted_scopes)), None
        hits = [f for f in (res or {}).get("files", [])
                if f.get("name") == name and folder in (f.get("parents") or [])]
        if not hits:
            return (None, READ_ABSENT, f"no {name} in the folder of {REMOTE_NAME}"), None
        data = _download(rd, hits[0]["id"])
    except Exception as e:
        kind = READ_NO_SCOPE if _scope_problem(e) else READ_ERROR
        log.warning("Drive: reading %s failed (%s): %s", name, kind, e)
        return (None, kind, str(e)[:200]), e
    try:
        return (json.loads(data.decode("utf-8")), READ_OK, None), None
    except Exception as e:
        return (None, READ_PARSE, str(e)[:200]), None


def status():
    """Snapshot for /api/persist."""
    mode = _auth_mode()
    return {"configured": mode is not None, "auth_mode": mode,
            "enabled": enabled(), **STATUS}
