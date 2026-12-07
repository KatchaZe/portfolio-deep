"""
tools/get_gdrive_token.py — one-time helper to obtain a Google Drive OAuth refresh token.

WHY: Render's free tier wipes data/portfolio.json on every restart/redeploy. The app
mirrors that file to YOUR Google Drive so it survives. To let the app write to your Drive
it needs a *refresh token* (a long-lived key tied to your own account). This script runs
on your computer, opens a browser so you approve access, then puts the refresh token on
your clipboard for Render's Environment settings.

NOTE (2026): Google REMOVED the "Download JSON" button for OAuth clients, so this script
no longer needs client_secret.json. Instead you paste your Client ID + Client Secret when
asked. Get them from: Google Cloud Console -> APIs & Services -> Credentials -> your client.
  * Client ID is shown in full on that page.
  * Client secret is masked (****). If you don't have the full value, click "+ Add secret"
    to generate a new one — it is shown in full once; copy it.

(If you happen to still have an old client_secret.json in this folder, the script uses it
automatically and skips the prompts.)

USAGE (run in the project folder):
    pip install google-auth-oauthlib google-api-python-client
    python -m tools.get_gdrive_token

The new refresh token goes to your clipboard (never the screen or a file); paste it into
Render -> Environment -> GDRIVE_OAUTH_REFRESH_TOKEN. `--show` prints it instead, for a
machine with no clipboard tool. Re-minting for the drive.readonly scope (round K7):
docs/drive_reauth.md. First-time setup: docs/GOOGLE_DRIVE_OAUTH_SETUP.md.
"""
import os
import sys

# Must match sources/gdrive_store._SCOPES. drive.file = the app writes only files it
# created (portfolio.json and its caches). drive.readonly = the app can READ
# consensus_import.json, which a Claude scheduled task writes into the same folder; the
# app's code reads that one file and nothing else (docs/drive_reauth.md).
SCOPES = ["https://www.googleapis.com/auth/drive.file",
          "https://www.googleapis.com/auth/drive.readonly"]

CLIENT_SECRET_FILE = "client_secret.json"


def _build_flow():
    """Return an InstalledAppFlow, either from a legacy client_secret.json (if present)
    or from a Client ID + Client Secret typed in by the user (the 2026 way)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    # Path A (legacy): a downloaded JSON still works if you have one.
    if os.path.exists(CLIENT_SECRET_FILE):
        print(f"Using {CLIENT_SECRET_FILE} found in this folder.")
        return InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_FILE, scopes=SCOPES)

    # Path B (current): build the config from values you paste in.
    print("No client_secret.json here — that's fine (Google no longer lets you download it).")
    print("Open Google Cloud Console -> APIs & Services -> Credentials -> your Desktop client.\n")
    client_id = input("Paste your Client ID:     ").strip()
    client_secret = input("Paste your Client Secret: ").strip()
    if not client_id or not client_secret:
        print("\nERROR: both Client ID and Client Secret are required. Run the script again.\n")
        sys.exit(1)

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    return InstalledAppFlow.from_client_config(client_config, scopes=SCOPES)


def main():
    # Import here so a missing library gives a clear, friendly message.
    try:
        import google_auth_oauthlib  # noqa: F401
    except ImportError:
        print("\nERROR: required library missing. Install it first:")
        print("  pip install google-auth-oauthlib google-api-python-client\n")
        sys.exit(1)

    flow = _build_flow()

    # Run the browser consent flow. access_type='offline' + prompt='consent' FORCE Google to
    # return a refresh token (otherwise a repeat run may return none). port=0 = any free port.
    print("\nOpening your browser to approve Google Drive access...")
    print("If a warning says \"Google hasn't verified this app\", that is expected for your")
    print("own app — click Advanced / Continue, then Allow.\n")
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    # Verify a refresh token actually came back before celebrating.
    if not creds.refresh_token:
        print("\nERROR: no refresh token returned. This usually means you approved this app")
        print("before. Remove its access at https://myaccount.google.com/permissions, then")
        print("run this script again.\n")
        sys.exit(1)

    granted = set(getattr(creds, "granted_scopes", None) or creds.scopes or [])
    missing = [x for x in SCOPES if granted and x not in granted]
    if missing:
        print("\nERROR: Google did not grant " + ", ".join(missing) + ".")
        print("On the consent screen tick EVERY box (both Drive permissions), then run again.\n")
        sys.exit(1)

    # The refresh token is a key to your Drive: it goes to the clipboard, not the screen
    # or a file (docs/drive_reauth.md). --show prints it when no clipboard tool exists.
    token = creds.refresh_token
    print("\n" + "=" * 70)
    if "--show" not in sys.argv and _to_clipboard(token):
        print("SUCCESS - the new refresh token is on your clipboard (ends ..." + token[-4:] + ").")
        print("Render -> your service -> Environment -> GDRIVE_OAUTH_REFRESH_TOKEN -> Edit,")
        print("paste (Ctrl+V), Save Changes. Client ID and secret stay as they are.")
    elif "--show" in sys.argv:
        print("GDRIVE_OAUTH_REFRESH_TOKEN = " + token)
        print("(a key to your Drive - do NOT commit it, share it, or leave it in a file)")
    else:
        print("SUCCESS, but no clipboard tool was found. Run again with --show to print it.")
    print("GDRIVE_OAUTH_CLIENT_ID     = " + str(creds.client_id) + "  (unchanged)")
    print("Scopes granted: " + ", ".join(sorted(granted or SCOPES)))
    print("=" * 70 + "\n")


def _to_clipboard(text):
    """True when `text` went to the system clipboard (Windows clip, macOS pbcopy,
    Linux xclip/xsel)."""
    import shutil
    import subprocess
    for cmd in (["clip"], ["pbcopy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode("ascii"), check=True, timeout=10)
                return True
            except Exception:
                continue
    return False


if __name__ == "__main__":
    main()
