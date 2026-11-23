"""Runtime configuration, read from environment variables (12-factor)."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


def _list(name: str) -> list[str]:
    return [x.strip().lower() for x in os.environ.get(name, "").split(",") if x.strip()]


def normalise_db_url(url: str) -> str:
    # Render/Heroku/Fly hand out postgres:// URLs; SQLAlchemy + psycopg3 wants postgresql+psycopg://
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


@dataclass
class Settings:
    base_url: str = "http://localhost:8000"
    secret_key: str = ""
    database_url: str = "sqlite:///./brain-cloud.db"
    data_dir: Path = Path("./data")
    environment: str = "development"
    # "bootstrap": only the very first user may sign up, everyone else needs an invite (default)
    # "open": anyone may sign up and create an organisation; "invite": invites only
    signup_mode: str = "bootstrap"
    site_name: str = "Enterprise Brain"
    contact_email: str = ""
    # email
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    mail_from: str = ""
    # single sign-on (any OpenID Connect provider: Google, Microsoft Entra ID, Okta, Auth0, Keycloak)
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_name: str = "SSO"
    oidc_allowed_domains: list[str] = field(default_factory=list)
    oidc_default_org: str = ""
    oidc_default_role: str = "member"
    # SSO users who enabled local 2FA are still asked for it, unless the IdP is trusted to enforce MFA.
    oidc_trust_idp_mfa: bool = False
    # encryption of secrets stored in the database (TOTP seeds); defaults to a key derived from SECRET_KEY
    encryption_key: str = ""
    # sessions / limits
    session_idle_hours: int = 12
    session_max_days: int = 7
    max_upload_mb: int = 10
    platform_admin_emails: list[str] = field(default_factory=list)
    audit_retention_days: int = 365
    db_pool_size: int = 5
    db_max_overflow: int = 5
    log_format: str = "json"  # json | text
    docs_dir: Path = Path(__file__).resolve().parents[2] / "docs"
    readme_path: Path = Path(__file__).resolve().parents[2] / "README.md"

    @property
    def secure(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def production(self) -> bool:
        return self.environment == "production"

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_client_secret)

    @property
    def smtp_enabled(self) -> bool:
        return bool(self.smtp_host and self.mail_from)

    @property
    def session_cookie(self) -> str:
        # __Host- prefix: Secure, Path=/, no Domain -> cannot be set or overwritten by subdomains
        return "__Host-eb_session" if self.secure else "eb_session"

    @property
    def csrf_cookie(self) -> str:
        return "__Host-eb_csrf" if self.secure else "eb_csrf"


def _platform_url(env) -> str:
    """BASE_URL, or the public URL the hosting platform injects."""
    if env.get("BASE_URL"):
        return env["BASE_URL"]
    if env.get("RENDER_EXTERNAL_URL"):  # Render
        return env["RENDER_EXTERNAL_URL"]
    if env.get("RAILWAY_PUBLIC_DOMAIN"):  # Railway
        return "https://" + env["RAILWAY_PUBLIC_DOMAIN"]
    if env.get("FLY_APP_NAME"):  # Fly.io
        return f"https://{env['FLY_APP_NAME']}.fly.dev"
    return "http://localhost:8000"


def load_settings(**overrides) -> Settings:
    env = os.environ
    s = Settings(
        base_url=_platform_url(env).rstrip("/"),
        secret_key=env.get("SECRET_KEY", ""),
        database_url=normalise_db_url(env.get("DATABASE_URL", "sqlite:///./brain-cloud.db")),
        data_dir=Path(env.get("DATA_DIR", "./data")),
        environment=env.get("ENVIRONMENT", "development"),
        signup_mode=env.get("SIGNUP_MODE", "bootstrap"),
        site_name=env.get("SITE_NAME", "Enterprise Brain"),
        contact_email=env.get("CONTACT_EMAIL", ""),
        smtp_host=env.get("SMTP_HOST", ""),
        smtp_port=int(env.get("SMTP_PORT", "587")),
        smtp_user=env.get("SMTP_USER", ""),
        smtp_password=env.get("SMTP_PASSWORD", ""),
        smtp_starttls=_bool("SMTP_STARTTLS", True),
        mail_from=env.get("MAIL_FROM", ""),
        oidc_issuer=env.get("OIDC_ISSUER", "").rstrip("/"),
        oidc_client_id=env.get("OIDC_CLIENT_ID", ""),
        oidc_client_secret=env.get("OIDC_CLIENT_SECRET", ""),
        oidc_name=env.get("OIDC_NAME", "SSO"),
        oidc_allowed_domains=_list("OIDC_ALLOWED_DOMAINS"),
        oidc_default_org=env.get("OIDC_DEFAULT_ORG", ""),
        oidc_default_role=env.get("OIDC_DEFAULT_ROLE", "member"),
        oidc_trust_idp_mfa=_bool("OIDC_TRUST_IDP_MFA", False),
        encryption_key=env.get("ENCRYPTION_KEY", ""),
        audit_retention_days=int(env.get("AUDIT_RETENTION_DAYS", "365")),
        db_pool_size=int(env.get("DB_POOL_SIZE", "5")),
        db_max_overflow=int(env.get("DB_MAX_OVERFLOW", "5")),
        log_format=env.get("LOG_FORMAT", "json" if env.get("ENVIRONMENT") == "production" else "text"),
        session_idle_hours=int(env.get("SESSION_IDLE_HOURS", "12")),
        session_max_days=int(env.get("SESSION_MAX_DAYS", "7")),
        max_upload_mb=int(env.get("MAX_UPLOAD_MB", "10")),
        platform_admin_emails=_list("PLATFORM_ADMIN_EMAILS"),
    )
    if env.get("DOCS_DIR"):
        s.docs_dir = Path(env["DOCS_DIR"])
    if env.get("README_PATH"):
        s.readme_path = Path(env["README_PATH"])
    for k, v in overrides.items():
        setattr(s, k, v)
    if s.signup_mode not in ("bootstrap", "open", "invite"):
        raise RuntimeError("SIGNUP_MODE must be bootstrap, open or invite")
    if s.oidc_default_role not in ("admin", "member", "viewer"):
        raise RuntimeError("OIDC_DEFAULT_ROLE must be admin, member or viewer")
    if not s.secret_key:
        if s.production:
            raise RuntimeError("SECRET_KEY must be set in production (e.g. `python -c 'import secrets;print(secrets.token_urlsafe(48))'`)")
        s.secret_key = secrets.token_urlsafe(48)  # dev only: sessions reset on restart
    if s.production and len(s.secret_key) < 32:
        raise RuntimeError("SECRET_KEY must be at least 32 characters")
    if s.production and not s.secure:
        raise RuntimeError("BASE_URL must be https:// in production")
    return s
