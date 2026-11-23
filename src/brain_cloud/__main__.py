"""`python -m brain_cloud` (or `brain-cloud`): serve and administer Brain Cloud."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from sqlalchemy import select


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="brain-cloud", description="Enterprise Brain Cloud")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve", help="run the web server")
    p.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    p.add_argument("--workers", type=int, default=int(os.environ.get("WEB_CONCURRENCY", "2")))
    p = sub.add_parser("invite", help="create an organisation (if needed) and print an invitation link")
    p.add_argument("--org", required=True, help="organisation name")
    p.add_argument("--email", required=True)
    p.add_argument("--role", default="owner", choices=["owner", "admin", "member", "viewer"])
    sub.add_parser("check-config", help="validate environment configuration and database connectivity")
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("brain_cloud.wsgi:app", host=args.host, port=args.port, workers=args.workers,
                    proxy_headers=True, forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "*"), server_header=False)
        return 0

    from . import security
    from .config import load_settings
    from .models import Invite, Organization, init_db, make_engine, make_sessionmaker, utcnow
    from .routes.auth import slugify, unique_slug

    settings = load_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    if args.cmd == "check-config":
        with engine.connect():
            pass
        print(f"OK: {settings.base_url} | db {engine.url.render_as_string(hide_password=True)} | signup={settings.signup_mode} | "
              f"smtp={'on' if settings.smtp_enabled else 'off'} | sso={'on' if settings.oidc_enabled else 'off'}")
        return 0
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
