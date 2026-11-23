"""Publishing, tenant isolation, audit ingest, hosted MCP and the memory review loop."""

from __future__ import annotations

import io
import socket
import tarfile
import threading
import time
from pathlib import Path

import pytest

from brain import loader
from brain.cli import main as brain_cli
from brain.exporter import export_flat, tar_brain

from cloudkit import BASE, REPO, client_for, make_token, post, signup

EXAMPLE = REPO / "examples" / "acme-platform"


@pytest.fixture(scope="module")
def archive(tmp_path_factory) -> bytes:
    d = tmp_path_factory.mktemp("flat")
    export_flat(loader.load(EXAMPLE), d)
    return tar_brain(d)


def bearer(tok: str, **extra) -> dict:
    return {"Authorization": f"Bearer {tok}", **extra}


def publish(client, tok, data, slug="acme-platform"):
    return client.post(f"/api/v1/brains/{slug}/versions", content=data, headers=bearer(tok, **{"Content-Type": "application/gzip"}))


def mcp(client, tok, method, params=None, org="acme-corp", brain="acme-platform", mid=1):
    return client.post(f"/mcp/{org}/{brain}", json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}, headers=bearer(tok))


def test_publish_versions_and_dashboard(owner, archive):
    tok = make_token(owner)
    r = publish(owner, tok, archive)
    assert r.status_code == 201, r.text
    assert r.json()["version"] == 1
    again = publish(owner, tok, archive)
    assert again.status_code == 200 and again.json()["unchanged"] is True
    page = owner.get("/app/brains/acme-platform").text
    for text in ("code-review", "reviewer", "org-locked", "Portability report", BASE + "/mcp/acme-corp/acme-platform"):
        assert text in page
    assert "acme-platform" in owner.get("/app/brains").text
    assert "ADR-007" in owner.get("/app/memory?q=idempotency").text


def test_token_scopes_and_revocation(owner, archive):
    mcp_only = make_token(owner, "laptop", ("mcp",))
    assert publish(owner, mcp_only, archive).status_code == 403
    assert owner.get("/api/v1/me", headers=bearer(mcp_only)).json()["scopes"] == ["mcp"]
    assert owner.post("/api/v1/audit", json={"harness": "x"}, headers=bearer("ebk_forged")).status_code == 401
    page = owner.get("/app/settings/tokens").text
    assert mcp_only not in page  # never shown again
    from sqlalchemy import select

    from brain_cloud.models import ApiToken

    db = owner.app.state.SessionLocal()
    tid = db.scalars(select(ApiToken).where(ApiToken.name == "laptop")).one().id
    db.close()
    post(owner, f"/app/settings/tokens/{tid}/revoke")
    assert owner.get("/api/v1/me", headers=bearer(mcp_only)).status_code == 401


def _tar(entries: list[tarfile.TarInfo], payload: bytes = b"x") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for info in entries:
            if info.isfile():
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            else:
                tf.addfile(info)
    return buf.getvalue()


@pytest.mark.parametrize("name,kind,needle", [
    ("../evil.txt", tarfile.REGTYPE, "unsafe path"),
    ("/etc/passwd", tarfile.REGTYPE, "unsafe path"),
    ("notbrain/x.md", tarfile.REGTYPE, "only contain .brain"),
    (".brain/link", tarfile.SYMTYPE, "links"),
])
def test_malicious_archives_rejected(owner, name, kind, needle):
    tok = make_token(owner)
    info = tarfile.TarInfo(name)
    info.type = kind
    if kind == tarfile.SYMTYPE:
        info.linkname = "/etc/passwd"
    r = publish(owner, tok, _tar([info]))
    assert r.status_code == 422 and needle in r.json()["error"]
    assert publish(owner, tok, b"not a tarball").status_code == 422


def test_invalid_brain_rejected_with_details(owner, tmp_path):
    tok = make_token(owner)
    (tmp_path / ".brain" / "agents").mkdir(parents=True)
    (tmp_path / ".brain" / "brain.yaml").write_text("name: broken\n")
    (tmp_path / ".brain" / "agents" / "x.md").write_text("---\nname: x\ndescription: d\nmodel: gpt-6.2-sol\n---\nbody\n")
    r = publish(owner, tok, tar_brain(tmp_path))
    assert r.status_code == 422 and any("never pin vendor model ids" in d for d in r.json()["details"])


def test_audit_ingest_and_tenant_isolation(app, owner, archive):
    tok = make_token(owner)
    records = [
        {"ts": "2026-11-20T10:00:00+00:00", "harness": "codex", "event": "pre_tool", "tool": "Bash", "tool_kind": "shell", "command": "git push --force", "decision": "deny", "reason": "force-push", "brain": "acme-platform"},
        {"harness": "gemini", "event": "pre_tool", "tool": "run_shell_command", "decision": "allow"},
    ]
    assert owner.post("/api/v1/audit", json=records, headers=bearer(tok)).status_code == 202
    assert owner.post("/api/v1/audit", json=records[0], headers=bearer(tok)).status_code == 202
    page = owner.get("/app/audit?days=30").text
    assert "git push --force" in page and "gemini" in page
    assert "force-push" in owner.get("/app").text
    # a second organisation sees none of it and cannot reach the first org's brain
    other = client_for(app)
    from brain_cloud.models import Organization, Membership, User
    from brain_cloud import security

    db = app.state.SessionLocal()
    org = Organization(name="Globex", slug="globex")
    user = User(email="hank@globex.com", name="Hank", password_hash=security.hash_password("globex passphrase 1"))
    db.add_all([org, user])
    db.flush()
    db.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
    db.commit()
    db.close()
    post(other, "/login", {"email": "hank@globex.com", "password": "globex passphrase 1", "next": "/app"})
    assert "git push --force" not in other.get("/app/audit?days=30").text
    publish(owner, tok, archive)
    globex_tok = make_token(other, "g", ("mcp",))
    assert mcp(other, globex_tok, "tools/list").status_code == 404
    assert other.get("/app/brains/acme-platform").status_code == 404


def test_hosted_mcp_and_memory_review(owner, archive):
    tok = make_token(owner)
    publish(owner, tok, archive)
    init = mcp(owner, tok, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert init["protocolVersion"] == "2025-06-18" and "ADR-007" in init["instructions"]
    assert owner.post("/mcp/acme-corp/acme-platform", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=bearer(tok)).status_code == 202
    tools = {t["name"] for t in mcp(owner, tok, "tools/list").json()["result"]["tools"]}
    assert {"memory_search", "memory_write", "skills_list", "policy_check"} <= tools
    hit = mcp(owner, tok, "tools/call", {"name": "memory_search", "arguments": {"query": "duplicate charges retries"}}).json()["result"]
    assert "INC-2291" in hit["content"][0]["text"]
    deny = mcp(owner, tok, "tools/call", {"name": "policy_check", "arguments": {"command": "git push --force origin main"}}).json()["result"]
    assert deny["structuredContent"]["decision"] == "deny"
    w = mcp(owner, tok, "tools/call", {"name": "memory_write", "arguments": {"title": "Use Redis Streams for webhook fan-out", "content": "Chosen after load tests in Q3.", "kind": "decision"}}).json()["result"]
    pid = w["structuredContent"]["proposal_id"]
    assert w["structuredContent"]["status"] == "pending"
    miss = mcp(owner, tok, "tools/call", {"name": "memory_search", "arguments": {"query": "redis streams webhook"}}).json()["result"]
    assert "Redis Streams" not in miss["content"][0]["text"]  # not visible until approved
    assert "Use Redis Streams" in owner.get("/app/memory").text
    post(owner, f"/app/memory/proposals/{pid}/approve")
    found = mcp(owner, tok, "tools/call", {"name": "memory_search", "arguments": {"query": "redis streams webhook"}}).json()["result"]
    assert "Use Redis Streams" in found["content"][0]["text"]
    approved = owner.get("/api/v1/brains/acme-platform/memory-proposals", headers=bearer(tok)).json()["proposals"]
    assert [p["id"] for p in approved] == [pid]
    assert owner.post(f"/api/v1/memory-proposals/{pid}/exported", headers=bearer(tok)).json()["status"] == "exported"
    assert owner.get("/mcp/acme-corp/acme-platform", headers=bearer(tok)).status_code == 405
    assert owner.post("/mcp/acme-corp/acme-platform", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=bearer(tok, Origin="https://evil.example")).status_code == 403


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_cli_publish_and_memory_pull_against_live_server(app, owner, tmp_path, capsys):
    import shutil

    import uvicorn

    tok = make_token(owner)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        work = tmp_path / "repos"
        for name in ("acme-org", "acme-platform"):
            shutil.copytree(REPO / "examples" / name / ".brain", work / name / ".brain", ignore=shutil.ignore_patterns("runtime", "audit", ".index", "brain.lock.json"))
        url = f"http://127.0.0.1:{port}"
        assert brain_cli(["--root", str(work / "acme-platform"), "publish", "--url", url, "--token", tok]) == 0
        assert "published v1" in capsys.readouterr().out
        w = mcp(owner, tok, "tools/call", {"name": "memory_write", "arguments": {"title": "Rotate webhook secrets quarterly", "content": "Security review decision.", "kind": "decision"}}).json()["result"]
        post(owner, f"/app/memory/proposals/{w['structuredContent']['proposal_id']}/approve")
        assert brain_cli(["--root", str(work / "acme-platform"), "memory", "pull", "--url", url, "--token", tok]) == 0
        written = list((work / "acme-platform" / ".brain" / "memory" / "decision").glob("*rotate-webhook-secrets*.md"))
        assert written and "Security review decision." in written[0].read_text()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_cli_refuses_plain_http_to_remote_hosts(tmp_path):
    with pytest.raises(SystemExit, match="plain http"):
        brain_cli(["--root", str(EXAMPLE), "publish", "--url", "http://brain.example.com", "--token", "ebk_x"])
