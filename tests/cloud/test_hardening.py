"""Regression tests for the security and operability hardening."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import logging
import os
import re
import secrets
import tarfile

import pytest
from sqlalchemy import select

from brain_cloud import mailer
from brain_cloud.app import create_app
from brain_cloud.migrate import pending_model_changes, upgrade
from brain_cloud.models import Base, User, make_engine
from brain_cloud.storage import UploadError, safe_extract

from cloudkit import BASE, PASSWORD, client_for, login, make_token, post


def _user(app, email="owner@acme.com") -> User:
    db = app.state.SessionLocal()
    try:
        return db.scalars(select(User).where(User.email == email)).one()
    finally:
        db.close()


def test_new_passwords_use_argon2id(app, owner):
    assert _user(app).password_hash.startswith("$argon2id$")


def test_legacy_scrypt_hash_is_upgraded_on_login(app, owner):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(PASSWORD.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    legacy = f"scrypt$16384$8$1${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"
    db = app.state.SessionLocal()
    db.scalars(select(User)).one().password_hash = legacy
    db.commit()
    db.close()
    assert login(client_for(app)).status_code == 303
    assert _user(app).password_hash.startswith("$argon2id$")


def test_totp_seed_encrypted_at_rest(app, owner):
    post(owner, "/account/2fa/start")
    stored = _user(app).totp_secret
    shown = re.search(r'<p class="secret">([A-Z2-7]+)</p>', owner.get("/account").text).group(1)
    assert stored.startswith("enc1:") and shown not in stored
    assert app.state.cipher.decrypt(stored) == shown


def test_gzip_bomb_rejected(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo(".brain/big.bin")
        info.size = 200 * 1024 * 1024
        tf.addfile(info, io.BytesIO(b"\0" * info.size))
    bomb = gzip.compress(buf.getvalue(), compresslevel=9)
    assert len(bomb) < 1024 * 1024  # tiny upload, huge expansion
    with pytest.raises(UploadError, match="size limit"):
        safe_extract(bomb, tmp_path)


def test_rate_limits_are_shared_across_workers(app, client):
    # Two separate app instances on one database behave like two worker processes.
    other_worker = client_for(create_app(app.state.settings))
    codes = []
    for i in range(6):
        c = client if i % 2 == 0 else other_worker
        codes.append(post(c, "/contact", {"name": "N", "email": f"n{i}@co.com"}).status_code)
    assert codes[:5] == [303] * 5 and codes[5] == 429


def test_api_rate_limit_per_token(app, owner, monkeypatch):
    from brain_cloud.routes import api as api_routes

    tok = make_token(owner)
    real = api_routes.enforce_rate
    monkeypatch.setattr(api_routes, "enforce_rate", lambda db, key, limit, per: real(db, key, 2, per))
    hdr = {"Authorization": f"Bearer {tok}"}
    assert [owner.post("/api/v1/audit", json={"harness": "x"}, headers=hdr).status_code for _ in range(3)] == [202, 202, 429]


def test_secret_links_are_redacted_from_access_logs(app, client, caplog):
    caplog.set_level(logging.INFO, logger="brain_cloud.access")
    client.get("/reset-password/super-secret-token-value")
    client.get("/invite/another-secret")
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "super-secret-token-value" not in logged and "another-secret" not in logged
    assert "/reset-password/[redacted]" in logged


def test_request_id_and_generic_500(app, client):
    from fastapi import APIRouter

    r = client.get("/", headers={"X-Request-ID": "req-12345678"})
    assert r.headers["x-request-id"] == "req-12345678"
    boom = APIRouter()

    @boom.get("/boom")
    def _boom():
        raise RuntimeError("internal detail INTERNAL-ONLY-7f3a")

    app.include_router(boom)
    from fastapi.testclient import TestClient

    r = TestClient(app, base_url=BASE, raise_server_exceptions=False).get("/boom")
    assert r.status_code == 500 and "INTERNAL-ONLY-7f3a" not in r.text and "reference" in r.text


def test_production_host_check_and_no_email_bodies_in_logs(settings, caplog, monkeypatch):
    settings.environment = "production"
    monkeypatch.setenv("MAINTENANCE", "off")
    app = create_app(settings, create_schema=True)
    c = client_for(app)
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert c.get("/healthz", headers={"Host": "10.0.0.5:8000"}).status_code == 200  # platform health checks
    assert c.get("/").status_code == 200
    caplog.set_level(logging.WARNING, logger="brain_cloud.mail")
    mailer.send(settings, "a@b.co", "Reset your password", "link: https://x/reset-password/TOPSECRET")
    assert "TOPSECRET" not in caplog.text


def test_sso_still_requires_local_2fa_unless_idp_trusted(app, settings, owner, monkeypatch):
    from test_auth import FakeIdP, _enable_2fa, _sso

    db = app.state.SessionLocal()
    db.scalars(select(User)).one().email = "sam@acme.com"
    db.commit()
    db.close()
    _enable_2fa(owner)
    c, r = _sso(app, settings, monkeypatch, FakeIdP())
    assert r.headers["location"].startswith("/login/2fa")
    settings.oidc_trust_idp_mfa = True
    c, r = _sso(app, settings, monkeypatch, FakeIdP())
    assert r.headers["location"] == "/app"


def test_migrations_match_models(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        from brain_cloud.config import normalise_db_url

        url = normalise_db_url(url)
        eng = make_engine(url)
        Base.metadata.drop_all(eng)
        with eng.begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    else:
        url = f"sqlite:///{tmp_path}/mig.db"
    assert upgrade(url) == "0001"
    assert pending_model_changes(url) == []  # every model change needs a migration
    assert upgrade(url) == "0001"  # idempotent


def test_existing_create_all_database_is_adopted(tmp_path):
    url = f"sqlite:///{tmp_path}/old.db"
    Base.metadata.create_all(make_engine(url))  # what v0.2 did at startup
    assert upgrade(url) == "0001"
    assert pending_model_changes(url) == []
