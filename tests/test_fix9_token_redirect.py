"""Round 9 (plan step 3, A10): the app token leaves the address after the first visit.

Opening /?token=... set a cookie but left the token in the address bar and the browser
history, and every reload wrote it into the host's access log again. Over HTTPS a page
opened with a valid ?token= now gets the cookie and a 303 to the same address without
the token. API calls keep working with ?token=, and plain http (localhost) is unchanged."""
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, run_suite


def _client(base="https://dash.example"):
    os.environ["APP_TOKEN"] = "secret"
    for k in ("RENDER", "RENDER_EXTERNAL_URL", "PUBLIC_DEPLOY"):
        os.environ.pop(k, None)
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    return TestClient(app.app, base_url=base)


def test_page_with_token_redirects_without_it():
    c = _client()
    r = c.get("/?token=secret&tab=risk", follow_redirects=False)
    check(r.status_code == 303 and r.headers.get("location") == "/?tab=risk",
          "303 to the same page without the token", (r.status_code, r.headers.get("location")))
    sc = r.headers.get("set-cookie", "")
    check("app_token=" in sc and "HttpOnly" in sc and "Secure" in sc, "the cookie is set on the redirect", sc)
    check(r.headers.get("cache-control") == "no-store", "the redirect is never cached")
    r2 = c.get("/", cookies={"app_token": "secret"})
    check(r2.status_code == 200, "the cookie opens the page", r2.status_code)


def test_proxy_https_counts():
    c = _client("http://dash.example")
    r = c.get("/?token=secret", headers={"x-forwarded-proto": "https"}, follow_redirects=False)
    check(r.status_code == 303 and r.headers.get("location") == "/", "behind Render's proxy", r.status_code)


def test_api_and_plain_http_unchanged():
    c = _client()
    r = c.get("/healthz?token=secret", follow_redirects=False)
    check(r.status_code == 200, "healthz untouched", r.status_code)
    r = c.get("/api/quota?token=secret", follow_redirects=False)
    check(r.status_code != 303, "an API call with ?token= is answered, not redirected", r.status_code)
    lan = _client("http://lan.local")
    r = lan.get("/?token=secret", follow_redirects=False)
    check(r.status_code == 200, "plain http keeps the old behaviour (secure cookie would not stick)", r.status_code)
    check(_client().get("/?token=wrong", follow_redirects=False).status_code == 401, "a wrong token is refused")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix9_token_redirect PASSED")
