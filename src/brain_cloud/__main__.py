"""`brain-cloud`: serve and administer Brain Cloud."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from sqlalchemy import select


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="brain-cloud", description="Enterprise Brain Cloud")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve", help="apply migrations, then run the web server")
    # 0.0.0.0 inside the container; only the reverse proxy / platform router can reach it.
    p.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))  # nosec B104 # noqa: S104
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    p.add_argument("--workers", type=int, default=int(os.environ.get("WEB_CONCURRENCY", "2")))
    p.add_argument("--no-migrate", action="store_true", help="skip `migrate` (if you run it as a separate release step)")
    sub.add_parser("migrate", help="apply database migrations")
    sub.add_parser("maintenance", help="expire sessions/tokens and enforce audit retention now")
    p = sub.add_parser("invite", help="create an organisation (if needed) and print an invitation link")
    p.add_argument("--org", required=True, help="organisation name")
    p.add_argument("--email", required=True)
    p.add_argument("--role", default="owner", choices=["owner", "admin", "member", "viewer"])
    sub.add_parser("check-config", help="validate configuration, database connectivity and schema version")
    args = ap.parse_args(argv)

    from . import logs
    from .config import load_settings

    settings = load_settings()
    logs.configure(settings.log_format)

    if args.cmd in ("serve", "migrate"):
        from .migrate import upgrade

        if args.cmd == "migrate" or not args.no_migrate:
            rev = upgrade(settings.database_url)
            print(f"database schema at revision {rev}", file=sys.stderr)
        if args.cmd == "migrate":
            return 0
        import uvicorn

        uvicorn.run(
            "brain_cloud.wsgi:app", host=args.host, port=args.port, workers=args.workers,
            proxy_headers=True,
            # Only trust X-Forwarded-For from these addresses (your reverse proxy). Never "*" when the
            # container is directly reachable, or clients could spoof their IP past rate limits.
            forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
            server_header=False, date_header=True, access_log=False,  # our access log redacts secret paths
            timeout_keep_alive=15, limit_concurrency=int(os.environ.get("LIMIT_CONCURRENCY", "200")),
        )
        return 0

    from .models import make_engine, make_sessionmaker

    engine = make_engine(settings.database_url)
    if args.cmd == "check-config":
        from .migrate import current_revision, head_revision

        with engine.connect():
            pass
        cur, head = current_revision(settings.database_url), head_revision(settings.database_url)
        print(f"OK: {settings.base_url} | db {engine.url.render_as_string(hide_password=True)} | schema {cur or 'empty'} (head {head}) | "
              f"signup={settings.signup_mode} | smtp={'on' if settings.smtp_enabled else 'off'} | sso={'on' if settings.oidc_enabled else 'off'}")
        return 0 if cur == head else 1
    if args.cmd == "maintenance":
        from .maintenance import run

        print(run(settings, make_sessionmaker(engine)))
        return 0

    from . import security
    from .models import Invite, Organization, utcnow
    from .routes.auth import slugify, unique_slug

    db = make_sessionmaker(engine)()
    org = db.scalars(select(Organization).where(Organization.slug == slugify(args.org))).first()
    if org is None:
        org = Organization(name=args.org, slug=unique_slug(db, args.org))
        db.add(org)
        db.flush()
    token = security.new_token()
    db.add(Invite(org_id=org.id, email=args.email.strip().lower(), role=args.role, token_hash=security.digest(token), expires_at=utcnow() + dt.timedelta(days=7)))
    db.commit()
    print(f"{settings.base_url}/invite/{token}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
