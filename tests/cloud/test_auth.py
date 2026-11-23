from __future__ import annotations

import re
import time

import httpx

from brain_cloud import mailer, security
from brain_cloud.routes import auth as auth_routes

from cloudkit import BASE, client_for, csrf, flash_of, invite_link, login, new_pw, post, signup


def test_public_pages_and_security_headers(client):
    for path in ("/", "/docs", "/docs/01-research-lock-in", "/security", "/contact", "/login", "/signup"):
        r = client.get(path)
        assert r.status_code == 200, path
    h = client.get("/").headers
    assert "script-src 'self'" in h["content-security-policy"] and "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["strict-transport-security"].startswith("max-age=")
    assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"
    assert client.get("/healthz").json() == {"status": "ok", "database": "ok"}
    assert client.get("/docs/../../etc/passwd").status_code == 404


def test_bootstrap_signup_then_invite_only(app, client):
    r = signup(client)
    assert r.status_code == 303 and r.headers["location"] == "/app"
    cookie = [c for c in r.headers.get_list("set-cookie") if c.startswith("__Host-eb_session=")][0].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert client.get("/app").status_code == 200
    assert any("Confirm your email" in m["Subject"] for m in mailer.OUTBOX)
    other = client_for(app)
    assert signup(other, "mallory@evil.com", "Evil").status_code == 403  # bootstrap: only the first user


def test_csrf_and_origin_enforced(owner):
    assert owner.post("/app/settings/invites", data={"email": "a@b.co", "role": "member"}, headers={"Origin": BASE}).status_code == 403
    r = owner.post("/app/settings/invites", data={"email": "a@b.co", "role": "member", "csrf_token": csrf(owner)}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_login_lockout(app, owner):
    c = client_for(app)
    for _ in range(auth_routes.LOCK_AFTER):
        assert login(c, password=new_pw()).status_code == 401
    assert login(c).status_code == 429  # locked even with the right password
    assert "Too many failed attempts" in login(c).text


def test_unknown_user_and_wrong_password_look_the_same(app, owner):
    c = client_for(app)
    guess = new_pw()
    a = login(c, "nobody@acme.com", guess)
    b = login(c, "owner@acme.com", guess)
    assert a.status_code == b.status_code == 401
    assert "Incorrect email or password" in a.text and "Incorrect email or password" in b.text


def _enable_2fa(client) -> tuple[str, list[str]]:
    post(client, "/account/2fa/start")
    page = client.get("/account").text
    secret = re.search(r'<p class="secret">([A-Z2-7]+)</p>', page).group(1)
    r = post(client, "/account/2fa/confirm", {"code": security.totp_now(secret)})
    assert r.status_code == 200 and "recovery codes" in r.text
    codes = re.findall(r"<span>([a-z2-9]{4}-[a-z2-9]{4})</span>", r.text)
    assert len(codes) == 10
    return secret, codes


def test_two_factor_flow(app, owner, monkeypatch):
    secret, codes = _enable_2fa(owner)
    c = client_for(app)
    r = login(c)
    assert r.headers["location"].startswith("/login/2fa")
    assert c.get("/app").headers["location"] == "/login/2fa"  # password alone is not enough
    assert post(c, "/login/2fa", {"code": "000000", "next": "/app"}).status_code == 401
    # wait for a fresh time step so the code isn't a replay of the one used during setup
    future = time.time() + 30
    monkeypatch.setattr(security.time, "time", lambda: future)
    r = post(c, "/login/2fa", {"code": security.totp_now(secret, future), "next": "/app"})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    assert c.get("/app").status_code == 200
    # replaying the same TOTP code is refused
    c2 = client_for(app)
    login(c2)
    assert post(c2, "/login/2fa", {"code": security.totp_now(secret, future), "next": "/app"}).status_code == 401
    # a recovery code works exactly once
    assert post(c2, "/login/2fa", {"code": codes[0], "next": "/app"}).status_code == 303
    c3 = client_for(app)
    login(c3)
    assert post(c3, "/login/2fa", {"code": codes[0], "next": "/app"}).status_code == 401


def test_password_reset_signs_out_everywhere(app, owner):
    c = client_for(app)
    r = post(c, "/forgot-password", {"email": "owner@acme.com"})
    assert "If an account exists" in r.text
    assert "If an account exists" in post(c, "/forgot-password", {"email": "ghost@acme.com"}).text  # no enumeration
    link = re.search(r"https://testserver(/reset-password/\S+)", mailer.OUTBOX[-1].get_content()).group(1)
    assert post(c, link, {"password": "short"}).status_code == 400
    fresh, other = new_pw(), new_pw()
    assert post(c, link, {"password": fresh}).status_code == 303
    assert owner.get("/app").status_code == 303  # old session revoked
    assert post(c, link, {"password": other}).status_code == 400  # single use
    assert login(client_for(app), password=fresh).status_code == 303


def test_invites_and_roles(app, owner):
    link = invite_link(owner, "vic@acme.com", "viewer")
    v = client_for(app)
    page = v.get(link)
    assert "Join Acme Corp" in page.text and "viewer" in page.text
    viewer_pw = new_pw()
    r = post(v, link, {"name": "Vic Viewer", "password": viewer_pw})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    assert v.get("/app").status_code == 200
    assert post(v, "/app/settings/invites", {"email": "x@acme.com", "role": "member"}).status_code == 403
    assert v.get("/app/settings/organization").status_code == 403
    assert v.get("/app/settings/tokens").status_code == 403
    assert post(v, link, {"name": "again", "password": viewer_pw}).status_code == 400  # used
    members = owner.get("/app/settings/members").text
    assert "vic@acme.com" in members


def test_last_owner_cannot_be_demoted(owner):
    page = owner.get("/app/settings/members").text
    assert "owner@acme.com" in page
    # the owner's own row has no role form; try anyway via a crafted request
    from sqlalchemy import select

    from brain_cloud.models import Membership

    db = owner.app.state.SessionLocal()
    mid = db.scalars(select(Membership)).first().id
    db.close()
    r = post(owner, f"/app/settings/members/{mid}/role", {"role": "member"})
    assert r.status_code == 303
    assert "at least one owner" in flash_of(r)


def test_org_can_require_2fa(app, owner):
    r = post(owner, "/app/settings/organization", {"name": "Acme Corp", "require_2fa": "on"})
    assert "for your own account first" in flash_of(r)  # can't lock yourself out
    _enable_2fa(owner)
    post(owner, "/app/settings/organization", {"name": "Acme Corp", "require_2fa": "on"})
    link = invite_link(owner, "mia@acme.com")
    m = client_for(app)
    post(m, link, {"name": "Mia", "password": new_pw()})
    r = m.get("/app")
    assert r.status_code == 303 and r.headers["location"].startswith("/account?require_2fa=1")
    assert m.get("/account").status_code == 200


def test_contact_form_and_leads(app, client, owner):
    r = post(client, "/contact", {"name": "Bo", "email": "bo@bigco.com", "company": "BigCo\r\nBcc: victim@x.com", "message": "We use Codex and Claude"})
    assert "\n" not in mailer.OUTBOX[-1]["Subject"]
    assert r.headers["location"] == "/contact/thanks"
    assert post(client, "/contact", {"name": "Bot", "email": "bot@spam.com", "website": "http://spam"}).headers["location"] == "/contact/thanks"
    assert owner.get("/admin/leads").status_code == 404  # platform admin must verify the email first
    verify = re.search(r"https://testserver(/verify-email/\S+)", next(m for m in mailer.OUTBOX if "Confirm" in m["Subject"]).get_content()).group(1)
    assert owner.get(verify).status_code == 303
    assert "BigCo" in owner.get("/admin/leads").text and "spam.com" not in owner.get("/admin/leads").text
    assert client_for(app).get("/admin/leads").status_code == 404


class FakeIdP:
    issuer = "https://idp.example.com"

    def __init__(self, nonce_override=None, email="sam@acme.com"):
        self.nonce_override, self.email = nonce_override, email
        self.nonce = None

    def get(self, url, **kw):
        assert url == self.issuer + "/.well-known/openid-configuration"
        return httpx.Response(200, json={"issuer": self.issuer, "authorization_endpoint": self.issuer + "/authorize", "token_endpoint": self.issuer + "/token"}, request=httpx.Request("GET", url))

    def post(self, url, data=None, **kw):
        import base64
        import json

        assert data["code_verifier"] and data["client_secret"] == "secret"
        b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
        claims = {"iss": self.issuer, "aud": "client-1", "exp": time.time() + 300, "nonce": self.nonce_override or self.nonce, "email": self.email, "email_verified": True, "name": "Sam SSO"}
        return httpx.Response(200, json={"id_token": f"{b64({'alg': 'RS256'})}.{b64(claims)}.sig"}, request=httpx.Request("POST", url))


def _sso(app, settings, monkeypatch, idp):
    settings.oidc_issuer, settings.oidc_client_id, settings.oidc_client_secret = idp.issuer, "client-1", "secret"
    settings.oidc_allowed_domains, settings.oidc_default_org = ["acme.com"], "acme-corp"
    auth_routes._discovery.clear()
    monkeypatch.setattr(auth_routes.httpx, "get", idp.get)
    monkeypatch.setattr(auth_routes.httpx, "post", idp.post)
    c = client_for(app)
    r = c.get("/auth/oidc/start?next=/app")
    assert r.status_code == 303 and r.headers["location"].startswith(idp.issuer + "/authorize?")
    params = dict(httpx.URL(r.headers["location"]).params)
    assert params["code_challenge_method"] == "S256" and params["redirect_uri"] == BASE + "/auth/oidc/callback"
    idp.nonce = params["nonce"]
    return c, c.get(f"/auth/oidc/callback?code=abc&state={params['state']}")


def test_oidc_sso_login(app, settings, owner, monkeypatch):
    c, r = _sso(app, settings, monkeypatch, FakeIdP())
    assert r.status_code == 303 and r.headers["location"] == "/app"
    assert c.get("/app").status_code == 200  # joined the default org as member
    assert "sam@acme.com" in owner.get("/app/settings/members").text


def test_oidc_rejects_bad_nonce_and_domain(app, settings, owner, monkeypatch):
    _, r = _sso(app, settings, monkeypatch, FakeIdP(nonce_override="evil"))
    assert r.status_code == 400 and "replayed" in r.text
    _, r = _sso(app, settings, monkeypatch, FakeIdP(email="eve@other.com"))
    assert r.status_code == 400 and "sign in here" in r.text
    c = client_for(app)
    assert c.get("/auth/oidc/callback?code=abc&state=forged").status_code == 400


def test_logout(owner):
    r = post(owner, "/logout")
    assert r.status_code == 303
    assert owner.get("/app").status_code == 303
