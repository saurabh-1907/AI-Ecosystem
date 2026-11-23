from __future__ import annotations

import re
import secrets
import sys
from pathlib import Path

from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

BASE = "https://testserver"


def new_pw() -> str:
    """A fresh random test credential (never a literal in the repo)."""
    return "-".join(secrets.token_hex(3) for _ in range(4))


PASSWORD = new_pw()


def client_for(app) -> TestClient:
    return TestClient(app, base_url=BASE, follow_redirects=False)


def csrf(client: TestClient, path: str = "/login") -> str:
    if not client.cookies.get("__Host-eb_csrf"):
        client.get(path)
    return client.cookies.get("__Host-eb_csrf")


def post(client: TestClient, path: str, data: dict | None = None, **kw):
    data = dict(data or {})
    data.setdefault("csrf_token", csrf(client))
    return client.post(path, data=data, headers={"Origin": BASE}, **kw)


def signup(client, email="owner@acme.com", org="Acme Corp", name="Olivia Owner"):
    return post(client, "/signup", {"name": name, "email": email, "password": PASSWORD, "org_name": org})


def login(client, email="owner@acme.com", password=PASSWORD):
    return post(client, "/login", {"email": email, "password": password, "next": "/app"})


def make_token(client, name="ci", scopes=("publish", "mcp", "audit", "memory")) -> str:
    data = {"csrf_token": csrf(client), "name": name, "expires_days": "30", "scopes": list(scopes)}
    r = client.post("/app/settings/tokens", data=data, headers={"Origin": BASE})
    assert r.status_code == 201, r.text[:500]
    m = re.search(r'id="new-token"[^>]*value="(ebk_[^"]+)"', r.text)
    assert m, "token not shown"
    return m.group(1)


def invite_link(client, email, role="member") -> str:
    r = post(client, "/app/settings/invites", {"email": email, "role": role})
    assert r.status_code == 200, r.text[:300]
    m = re.search(r'id="invite-link"[^>]*value="([^"]+)"', r.text)
    assert m
    return m.group(1).replace(BASE, "")


def flash_of(resp) -> str:
    import json
    from urllib.parse import unquote

    for c in resp.headers.get_list("set-cookie"):
        if c.startswith("eb_flash="):
            return json.loads(unquote(c.split(";")[0].split("=", 1)[1]))["m"]
    return ""
