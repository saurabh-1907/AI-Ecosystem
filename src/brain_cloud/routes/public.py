"""Public website: landing page, product docs, security page, demo requests, health."""

from __future__ import annotations

import re
from pathlib import Path

import markdown
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import mailer
from ..models import Lead
from ..web import Ctx, client_ip, csrf_protect, get_db, is_platform_admin, load_session, redirect, render, settings_of
from .auth import EMAIL_RE, throttle

router = APIRouter()

DOC_TITLES = {
    "overview": "Overview",
    "01-research-lock-in": "Why switching breaks everything",
    "02-architecture": "Architecture",
    "03-capability-matrix": "Capability matrix",
    "04-deployment-options": "Deployment options",
    "05-roadmap": "Roadmap",
    "06-cloud-deployment": "Deploy Brain Cloud",
    "07-engineering-and-security": "Engineering & security",
}


def _viewer(request: Request, db: Session):
    ws = load_session(request, db)
    return ws.user if ws and not ws.mfa_pending else None


@router.api_route("/", methods=["GET", "HEAD"])
def home(request: Request, db: Session = Depends(get_db)):
    return render(request, "public/home.html", {"viewer": _viewer(request, db), "page": "home"})


@router.get("/security")
def security_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "public/security.html", {"viewer": _viewer(request, db), "page": "security"})


def _doc_path(request: Request, slug: str) -> Path | None:
    s = settings_of(request)
    if slug == "overview":
        return s.readme_path if s.readme_path.is_file() else None
    if slug not in DOC_TITLES:
        return None
    p = s.docs_dir / f"{slug}.md"
    return p if p.is_file() else None


def _render_md(src: str) -> str:
    # Mermaid diagrams are shown as source (no third-party scripts on the site).
    html = markdown.markdown(src, extensions=["tables", "fenced_code", "toc", "sane_lists"], output_format="html5")
    html = re.sub(r'href="(?:\.\./)?(?:docs/)?(0\d-[a-z0-9-]+)\.md(#[^"]*)?"', r'href="/docs/\1\2"', html)
    # Other repository-relative links point into the private source tree: show the text, drop the link.
    html = re.sub(r'<a href="(?!https?://|/|#|mailto:)[^"]*">(.*?)</a>', r'\1', html, flags=re.S)
    return html


@router.get("/docs")
@router.get("/docs/{slug}")
def docs(request: Request, slug: str = "overview", db: Session = Depends(get_db)):
    path = _doc_path(request, slug)
    if path is None:
        raise HTTPException(404, "No such page.")
    nav = [(k, v) for k, v in DOC_TITLES.items() if _doc_path(request, k)]
    return render(request, "public/doc.html", {"html": _render_md(path.read_text(encoding="utf-8")), "nav": nav, "slug": slug,
                                               "title": DOC_TITLES[slug], "viewer": _viewer(request, db), "page": "docs"})


@router.get("/contact")
def contact_form(request: Request, db: Session = Depends(get_db)):
    return render(request, "public/contact.html", {"viewer": _viewer(request, db), "values": {}, "page": "contact"})


@router.post("/contact", dependencies=[Depends(csrf_protect)])
def contact(request: Request, name: str = Form(""), email: str = Form(""), company: str = Form(""), message: str = Form(""),
            website: str = Form(""), db: Session = Depends(get_db)):
    values = {"name": name, "email": email, "company": company, "message": message}
    if website:  # honeypot field humans never see
        return redirect("/contact/thanks")
    if throttle(db, "contact:" + client_ip(request), 5, 3600):
        return render(request, "public/contact.html", {"values": values, "error": "Too many requests. Please try again later.", "page": "contact"}, 429)
    email = email.strip().lower()
    if not name.strip() or not EMAIL_RE.match(email):
        return render(request, "public/contact.html", {"values": values, "error": "Please enter your name and a valid work email.", "page": "contact"}, 400)
    db.add(Lead(name=name.strip()[:200], email=email, company=company.strip()[:200], message=message.strip()[:5000], ip=client_ip(request)))
    db.commit()
    s = settings_of(request)
    if s.contact_email:
        mailer.send(s, s.contact_email, f"New demo request from {company or name}", f"Name: {name}\nEmail: {email}\nCompany: {company}\n\n{message}")
    return redirect("/contact/thanks")


@router.get("/contact/thanks")
def contact_thanks(request: Request, db: Session = Depends(get_db)):
    return render(request, "public/thanks.html", {"viewer": _viewer(request, db), "page": "contact"})


@router.get("/admin/leads")
def leads(request: Request, db: Session = Depends(get_db)):
    ws = load_session(request, db)
    if ws is None or ws.mfa_pending or not is_platform_admin(request, ws.user):
        raise HTTPException(404, "Not found")
    rows = db.scalars(select(Lead).order_by(Lead.created_at.desc()).limit(500)).all()
    return render(request, "app/leads.html", {"rows": rows, "nav": "leads"}, auth=Ctx(ws.user, ws, None, None))


@router.api_route("/livez", methods=["GET", "HEAD"])
def livez():
    """Liveness: the process is serving (no dependencies checked)."""
    return {"status": "ok"}


@router.api_route("/healthz", methods=["GET", "HEAD"])
def healthz(request: Request, db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        return JSONResponse({"status": "degraded", "database": "unreachable"}, status_code=503)
    return {"status": "ok", "database": "ok"}


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /app\nDisallow: /account\nDisallow: /api\nDisallow: /mcp\nDisallow: /admin\n"
