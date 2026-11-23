"""Housekeeping: expire sessions and tokens, prune rate-limit rows, enforce audit retention.

Runs once a day inside the app (only one worker wins the Postgres advisory lock),
or on demand with `brain-cloud maintenance`. No separate cron service needed.
"""

from __future__ import annotations

import datetime as dt
import logging
import shutil
import threading
from pathlib import Path

from sqlalchemy import delete, select, text

from .config import Settings
from .models import AuditEvent, Brain, Invite, LoginAttempt, OneTimeToken, RateEvent, SecurityEvent, WebSession, utcnow

log = logging.getLogger("brain_cloud.maintenance")
LOCK_ID = 727275


def run(settings: Settings, sessionmaker) -> dict[str, int]:
    now = utcnow()
    counts: dict[str, int] = {}
    db = sessionmaker()
    try:
        if db.bind.dialect.name == "postgresql":
            got = db.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_ID}).scalar()
            if not got:
                return {"skipped": 1}
        steps = {
            "sessions": delete(WebSession).where((WebSession.expires_at < now) | (WebSession.last_seen_at < now - dt.timedelta(hours=settings.session_idle_hours))),
            "login_attempts": delete(LoginAttempt).where(LoginAttempt.created_at < now - dt.timedelta(days=30)),
            "rate_events": delete(RateEvent).where(RateEvent.created_at < now - dt.timedelta(days=1)),
            "one_time_tokens": delete(OneTimeToken).where(OneTimeToken.expires_at < now - dt.timedelta(days=7)),
            "invites": delete(Invite).where(Invite.expires_at < now - dt.timedelta(days=30)),
            "audit_events": delete(AuditEvent).where(AuditEvent.ts < now - dt.timedelta(days=settings.audit_retention_days)),
            "security_events": delete(SecurityEvent).where(SecurityEvent.created_at < now - dt.timedelta(days=max(settings.audit_retention_days, 730))),
        }
        for name, stmt in steps.items():
            counts[name] = db.execute(stmt).rowcount or 0
        db.commit()
        latest = {v for (v,) in db.execute(select(Brain.latest_version_id)).all() if v}
        snap_dir = Path(settings.data_dir) / "snapshots"
        removed = 0
        if snap_dir.is_dir():
            for d in snap_dir.iterdir():
                if d.is_dir() and d.name.isdigit() and int(d.name) not in latest:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1
        counts["stale_snapshots"] = removed
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_ID})
            db.commit()
    finally:
        db.close()
    log.info("maintenance done: %s", counts)
    return counts


def start_daily(settings: Settings, sessionmaker, interval_hours: float = 24.0) -> threading.Thread:
    def loop() -> None:
        stop = threading.Event()
        stop.wait(60)  # let the app finish starting
        while True:
            try:
                run(settings, sessionmaker)
            except Exception:  # noqa: BLE001 - never kill the worker; retried next cycle
                log.exception("maintenance failed")
            stop.wait(interval_hours * 3600)

    t = threading.Thread(target=loop, name="brain-maintenance", daemon=True)
    t.start()
    return t
