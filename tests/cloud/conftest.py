from __future__ import annotations

import pytest

from brain_cloud import mailer  # noqa: E402
from brain_cloud.app import create_app  # noqa: E402
from brain_cloud.config import load_settings  # noqa: E402
from brain_cloud.routes import auth as auth_routes  # noqa: E402
from cloudkit import BASE, client_for, signup  # noqa: E402


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    for var in ("SMTP_HOST", "OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "SIGNUP_MODE", "ENVIRONMENT"):
        monkeypatch.delenv(var, raising=False)
    auth_routes._buckets.clear()
    auth_routes._discovery.clear()
    mailer.OUTBOX.clear()
    import os

    db_url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path}/cloud.db"
    if db_url.startswith("postgres"):  # fresh schema per test on a real PostgreSQL
        from brain_cloud.config import normalise_db_url
        from brain_cloud.models import Base, make_engine

        db_url = normalise_db_url(db_url)
        eng = make_engine(db_url)
        Base.metadata.drop_all(eng)
        eng.dispose()
    return load_settings(
        base_url=BASE, secret_key="t" * 48, database_url=db_url, data_dir=tmp_path / "data",
        platform_admin_emails=["owner@acme.com"], contact_email="sales@example.com",
    )


@pytest.fixture()
def app(settings):
    return create_app(settings)


@pytest.fixture()
def client(app):
    return client_for(app)


@pytest.fixture()
def owner(client):
    assert signup(client).status_code == 303
    return client
