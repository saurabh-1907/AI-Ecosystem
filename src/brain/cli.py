"""`brain` command line interface."""

from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import sys
from pathlib import Path

from . import __version__, compiler, loader
from .model import TARGET_NAMES

STATUS_LABEL = {"ok": "Added", "degraded": "Check before using", "dropped": "Not added"}


def _root(args) -> Path:
    if getattr(args, "root", None):
        return Path(args.root).resolve()
    return loader.find_root()


def _load(args):
    brain = loader.load(_root(args))
    for d in brain.diagnostics:
        print(d, file=sys.stderr)
    return brain


def _report_table(rows, only_issues: bool = False) -> str:
    """Group identical findings across targets so shared files report once."""
    grouped: dict[tuple, list[str]] = {}
    for r in rows:
        if only_issues and r.status == "ok":
            continue
        targets = grouped.setdefault((r.status, r.item, r.note), [])
        if r.target not in targets:
            targets.append(r.target)
    lines = ["| Targets | Status | Item | Notes |", "| --- | --- | --- | --- |"]
    for (status, item, note), targets in grouped.items():
        lines.append(f"| {', '.join(targets)} | {STATUS_LABEL[status]} | {item} | {note} |")
    return "\n".join(lines)


# --------------------------------------------------------------------------- commands


def cmd_init(args) -> int:
    root = Path(args.root or ".").resolve()
    if (root / ".brain" / "brain.yaml").exists():
        print(f"{root}/.brain already exists", file=sys.stderr)
        return 1
    example = Path(__file__).resolve().parents[2] / "examples" / "acme-platform" / ".brain"
    if args.example and example.is_dir():
        shutil.copytree(example, root / ".brain", ignore=shutil.ignore_patterns("audit", ".index", "brain.lock.json", "runtime"))
        print(f"Initialised {root}/.brain from the example brain.")
        return 0
    b = root / ".brain"
    (b / "instructions").mkdir(parents=True)
    (b / "skills").mkdir()
    (b / "agents").mkdir()
    (b / "memory" / "decision").mkdir(parents=True)
    name = args.name or root.name
    (b / "brain.yaml").write_text(
        f"""version: 1
name: {name}
description: Portable enterprise brain for {name}.
targets: [claude, codex, gemini, cursor, opencode, gateway]
runtime:
  python: python3
  brain_command: [brain]
models:
  default: smart
  profiles:
    smart:
      description: everyday coding model
      claude: sonnet
      codex: gpt-6.2-sol
      gemini: gemini-3-pro-preview
      opencode: anthropic/claude-sonnet-5-5
      gateway: anthropic/claude-sonnet-5-5
    fast:
      description: cheap, quick scans and summaries
      claude: haiku
      codex: gpt-6-luna
      gemini: gemini-3-flash-preview
      opencode: ollama/qwen3-coder
      gateway: {{model: ollama/qwen3-coder, api_base: "http://localhost:11434"}}
""",
        encoding="utf-8",
    )
    (b / "instructions" / "00-company.md").write_text("# How we work\n\n- Describe your engineering conventions here once; every agent harness gets them.\n", encoding="utf-8")
    (b / "hooks.yaml").write_text(
        """hooks:
  - name: policy
    event: [pre_tool, prompt_submit]
    run: builtin:policy
  - name: context
    event: session_start
    run: builtin:context
  - name: audit
    event: [session_start, prompt_submit, pre_tool, post_tool, stop, session_end]
    run: builtin:audit
""",
        encoding="utf-8",
    )
    (b / "policy.yaml").write_text(
        """policy:
  fail_closed: true
  shell:
    deny:
      - pattern: '\\brm\\s+-[a-zA-Z]*r[a-zA-Z]*f?\\s+(/|~|\\$HOME)(\\s|$)'
        reason: recursive delete of a root or home directory
      - pattern: '\\bgit\\s+push\\b.*(--force(?!-with-lease)|\\s-f\\b)'
        reason: force-push rewrites shared history; use --force-with-lease on your own branch
  paths:
    protected: ['.env', '.env.*', '**/*.pem', '**/id_rsa*', 'secrets/**']
  secrets:
    scan_prompts: true
""",
        encoding="utf-8",
    )
    print(f"Initialised {b}. Edit it, then run `brain compile`.")
    return 0


def cmd_import(args) -> int:
    from .importers.claude import import_claude

    if args.source != "claude":
        print("only `brain import claude` is implemented so far", file=sys.stderr)
        return 2
    root = Path(args.root or ".").resolve()
    rep = import_claude(root, name=args.name, backup=not args.no_backup)
    print(f"Imported Claude Code setup into {root}/.brain ({len(rep.created)} files).")
    if rep.backup:
        print(f"Originals backed up to {rep.backup}")
    for n in rep.notes:
        print(f"  review: {n}")
    print("Next: `brain compile --force` replaces the hand-written harness files with generated ones.")
    return 0


def cmd_validate(args) -> int:
    brain = _load(args)
    if brain.errors:
        return 1
    print(f"{brain.name}: {len(brain.instructions)} instructions, {len(brain.skills)} skills, {len(brain.agents)} agents, "
          f"{len(brain.mcp)} MCP servers, {len(brain.hooks)} hooks, {len(brain.memories)} memories - valid")
    return 0


def cmd_compile(args) -> int:
    brain = _load(args)
    result = compiler.build(brain, args.target or None)
    if result.errors:
        for e in result.errors:
            print(e, file=sys.stderr)
        return 1
    rep = compiler.write(brain.root, result, force=args.force, dry_run=args.dry_run)
    if rep.conflicts:
        print("Refusing to overwrite:", file=sys.stderr)
        for c in rep.conflicts:
            print(f"  {c}", file=sys.stderr)
        return 1
    verb = "Would write" if args.dry_run else "Wrote"
    print(f"{verb} {len(rep.written)} files ({len(rep.unchanged)} unchanged, {len(rep.removed)} removed) for {', '.join(args.target or brain.targets)}.")
    for p in rep.written if args.verbose else []:
        print(f"  + {p}")
    for p in rep.removed:
        print(f"  - {p}")
    issues = [r for r in result.rows if r.status != "ok"]
    if issues:
        print("\nPortability notes (everything else mapped 1:1):")
        print(_report_table(issues, only_issues=True))
    return 0


def cmd_check(args) -> int:
    brain = _load(args)
    result = compiler.build(brain)
    problems = result.errors + compiler.check(brain.root, result)
    if problems:
        print("Enterprise Brain drift detected:")
        for p in problems:
            print(f"  {p}")
        print("Fix: edit .brain/ (never the generated harness files) and run `brain compile`.")
        return 1
    print(f"OK: generated files match .brain/ (digest {result.digest[:12]}).")
    return 0


def cmd_report(args) -> int:
    brain = _load(args)
    result = compiler.build(brain, args.target or None)
    print(_report_table(result.rows))
    return 0


def cmd_matrix(args) -> int:
    from .runtime.brain_hook import NATIVE_EVENTS
    from .targets import REGISTRY

    harnesses = [t for t in TARGET_NAMES if t != "gateway"]
    rows = ["instructions", "skills", "subagents", "commands", "mcp", "hooks", "policy"]
    out = ["| Concern | " + " | ".join(harnesses) + " |", "| --- |" + " --- |" * len(harnesses)]
    for row in rows:
        out.append(f"| {row} | " + " | ".join(f"`{REGISTRY[h].layout.get(row, '-')}`" for h in harnesses) + " |")
    out += ["", "| Canonical event | " + " | ".join(harnesses) + " |", "| --- |" + " --- |" * len(harnesses)]
    from .model import EVENTS

    for ev in EVENTS:
        out.append(f"| `{ev}` | " + " | ".join(f"`{NATIVE_EVENTS[h][ev]}`" if ev in NATIVE_EVENTS[h] else "-" for h in harnesses) + " |")
    print("\n".join(out))
    return 0


def cmd_hook(args) -> int:
    from .runtime import brain_hook

    argv = ["--harness", args.harness, "--event", args.event]
    if args.bundle:
        argv += ["--bundle", args.bundle]
    os.environ.setdefault("BRAIN_ROOT", str(_root(args)))
    return brain_hook.main(argv)


def cmd_mcp(args) -> int:
    from .mcp_server import BrainServer, serve_http, serve_stdio

    root = Path(args.root).resolve() if args.root else (Path(os.environ["BRAIN_ROOT"]) if os.environ.get("BRAIN_ROOT") else loader.find_root())
    server = BrainServer(root, readonly=args.readonly)
    if args.http:
        host, _, port = args.http.rpartition(":")
        httpd = serve_http(server, host or "127.0.0.1", int(port))
        print(f"Enterprise Brain MCP (streamable HTTP) on http://{host or '127.0.0.1'}:{port}/mcp", file=sys.stderr)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    serve_stdio(server)
    return 0


def cmd_memory(args) -> int:
    from .memory import MemoryStore

    if args.action == "pull":
        return cmd_memory_pull(args)
    store = MemoryStore(_root(args))
    if args.action == "search":
        hits = store.search(" ".join(args.text), limit=args.limit)
        for h in hits:
            print(f"[{h.memory.kind}] {h.memory.title}  ({h.memory.path})")
        if not hits:
            print("no matches")
        return 0
    path = store.write(args.title, " ".join(args.text), kind=args.kind, tags=args.tag or [])
    print(f"wrote {path}")
    return 0


def cmd_audit(args) -> int:
    root = _root(args)
    adir = Path(os.environ.get("BRAIN_AUDIT_DIR") or root / ".brain" / "audit")
    files = sorted(adir.glob("*.jsonl"))[-args.days:] if adir.is_dir() else []
    counts: collections.Counter = collections.Counter()
    denies = []
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            counts[(rec.get("harness"), rec.get("event"), rec.get("decision"))] += 1
            if rec.get("decision") in ("deny", "ask"):
                denies.append(rec)
    if not counts:
        print("no audit records")
        return 0
    print("| Harness | Event | Decision | Count |\n| --- | --- | --- | --- |")
    for (h, e, d), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"| {h} | {e} | {d} | {n} |")
    if denies:
        print("\nRecent blocks:")
        for r in denies[-10:]:
            print(f"  {r['ts']} {r['harness']} {r.get('tool') or r['event']}: {r.get('reason')}")
    return 0


def _cloud_request(url: str, token: str, method: str = "GET", data: bytes | None = None, headers: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request

    if not (url.startswith("https://") or url.startswith(("http://localhost", "http://127.0.0.1"))):
        raise SystemExit("refusing to send a token to a non-https URL")
    req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": f"Bearer {token}", "User-Agent": f"enterprise-brain/{__version__}", **(headers or {})})  # noqa: S310 # nosec B310 - scheme checked above
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 # nosec B310 - scheme checked above
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {"error": exc.reason}


def _cloud_args(args) -> tuple[str, str]:
    url = (args.url or os.environ.get("BRAIN_CLOUD_URL", "")).rstrip("/")
    token = args.token or os.environ.get("BRAIN_CLOUD_TOKEN", "")
    if not url or not token:
        raise SystemExit("set --url/--token or BRAIN_CLOUD_URL/BRAIN_CLOUD_TOKEN")
    if not url.startswith("https://") and not url.startswith(("http://localhost", "http://127.0.0.1")):
        raise SystemExit("refusing to send a token over plain http to a non-local host")
    return url, token


def cmd_export(args) -> int:
    from .exporter import export_flat

    brain = _load(args)
    if brain.errors:
        return 1
    out = export_flat(brain, Path(args.dest))
    print(f"Exported flattened brain to {out}")
    return 0


def cmd_publish(args) -> int:
    import subprocess
    import tempfile

    from .exporter import export_flat, tar_brain

    brain = _load(args)
    if brain.errors:
        return 1
    url, token = _cloud_args(args)
    slug = args.slug or brain.name
    with tempfile.TemporaryDirectory() as tmp:
        export_flat(brain, Path(tmp))
        archive = tar_brain(Path(tmp))
    source = {}
    for key, cmd in (("git_commit", ["git", "rev-parse", "HEAD"]), ("git_branch", ["git", "rev-parse", "--abbrev-ref", "HEAD"])):
        try:
            source[key] = subprocess.run(cmd, cwd=brain.root, capture_output=True, text=True, timeout=5).stdout.strip()  # noqa: S603 - fixed argv
        except OSError:
            pass
    status, body = _cloud_request(f"{url}/api/v1/brains/{slug}/versions", token, "POST", archive,
                                  {"Content-Type": "application/gzip", "X-Brain-Source": json.dumps(source)})
    if status >= 300:
        print(f"publish failed ({status}): {body.get('error')}", file=sys.stderr)
        for d in body.get("details") or []:
            print(f"  {d}", file=sys.stderr)
        return 1
    state = "unchanged (same digest)" if body.get("unchanged") else f"published v{body['version']}"
    print(f"{slug}: {state} -> {body.get('url')}")
    return 0


def cmd_memory_pull(args) -> int:
    from .memory import MemoryStore

    root = _root(args)
    url, token = _cloud_args(args)
    slug = args.slug or loader.load(root).name
    status, body = _cloud_request(f"{url}/api/v1/brains/{slug}/memory-proposals?status=approved", token)
    if status >= 300:
        print(f"pull failed ({status}): {body.get('error')}", file=sys.stderr)
        return 1
    store = MemoryStore(root)
    for p in body.get("proposals", []):
        path = store.write(p["title"], p["content"], kind=p["kind"], tags=p.get("tags") or [], author=p.get("proposed_by"))
        _cloud_request(f"{url}/api/v1/memory-proposals/{p['id']}/exported", token, "POST", b"")
        print(f"  + {path.relative_to(root)}")
    print(f"Pulled {len(body.get('proposals', []))} approved memory entries. Commit them in a pull request.")
    return 0


def cmd_doctor(args) -> int:
    ok = True
    print(f"enterprise-brain {__version__}, python {sys.version.split()[0]}")
    for exe in ("claude", "codex", "gemini", "cursor-agent", "opencode", "litellm"):
        print(f"  {exe:13} {'found' if shutil.which(exe) else 'not installed'}")
    try:
        brain = _load(args)
    except loader.BrainNotFound as exc:
        print(f"  brain: {exc}")
        return 1
    if brain.errors:
        ok = False
    result = compiler.build(brain)
    drift = compiler.check(brain.root, result)
    print(f"  brain '{brain.name}': {'in sync' if not drift else f'{len(drift)} drift issue(s) - run brain check'}")
    size = len(result.files.get("AGENTS.md").content) if "AGENTS.md" in result.files else 0
    if size > 32 * 1024:
        print(f"  warning: AGENTS.md is {size} bytes; Codex reads 32 KiB by default (project_doc_max_bytes)")
    if not shutil.which(brain.runtime.brain_command[0]) and brain.runtime.register_mcp:
        print(f"  warning: '{brain.runtime.brain_command[0]}' not on PATH; harnesses cannot start the brain MCP server (pipx install enterprise-brain)")
    return 0 if ok and not drift else 1


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="brain", description="Enterprise Brain: write agent context once, run it on any harness or model.")
    ap.add_argument("--version", action="version", version=f"enterprise-brain {__version__}")
    ap.add_argument("--root", help="repository root (default: nearest directory with .brain/)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="scaffold a .brain/ directory")
    p.add_argument("--name")
    p.add_argument("--example", action="store_true", help="start from the bundled example brain")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("import", help="import an existing harness setup into .brain/")
    p.add_argument("source", choices=["claude"])
    p.add_argument("--name")
    p.add_argument("--no-backup", action="store_true")
    p.set_defaults(fn=cmd_import)

    sub.add_parser("validate", help="validate .brain/").set_defaults(fn=cmd_validate)

    p = sub.add_parser("compile", help="generate native files for every target harness")
    p.add_argument("--target", action="append", choices=TARGET_NAMES)
    p.add_argument("--force", action="store_true", help="overwrite unmanaged or hand-edited files")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_compile)

    sub.add_parser("check", help="fail if generated files drifted from .brain/ (use in CI)").set_defaults(fn=cmd_check)

    p = sub.add_parser("report", help="portability/fidelity report per target")
    p.add_argument("--target", action="append", choices=TARGET_NAMES)
    p.set_defaults(fn=cmd_report)

    sub.add_parser("matrix", help="print the cross-harness capability matrix").set_defaults(fn=cmd_matrix)

    p = sub.add_parser("hook", help="run the universal hook runtime (installed mode)")
    p.add_argument("--harness", required=True)
    p.add_argument("--event", required=True)
    p.add_argument("--bundle")
    p.set_defaults(fn=cmd_hook)

    p = sub.add_parser("mcp", help="serve the brain over MCP (stdio by default)")
    p.add_argument("--http", metavar="HOST:PORT", help="serve streamable HTTP instead of stdio")
    p.add_argument("--readonly", action="store_true", help="disable memory_write")
    p.set_defaults(fn=cmd_mcp)

    p = sub.add_parser("memory", help="search or add organisational memory")
    msub = p.add_subparsers(dest="action", required=True)
    m = msub.add_parser("search")
    m.add_argument("text", nargs="+")
    m.add_argument("--limit", type=int, default=5)
    m = msub.add_parser("pull", help="write approved memory proposals from the cloud into .brain/memory")
    m.add_argument("--url")
    m.add_argument("--token")
    m.add_argument("--slug")
    m = msub.add_parser("add")
    m.add_argument("--title", required=True)
    m.add_argument("--kind", default="fact")
    m.add_argument("--tag", action="append")
    m.add_argument("text", nargs="+")
    p.set_defaults(fn=cmd_memory)

    p = sub.add_parser("export", help="write the resolved brain (with everything it extends) as one flat .brain/")
    p.add_argument("dest")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("publish", help="publish this brain to Enterprise Brain Cloud")
    p.add_argument("--url", help="cloud base URL (or BRAIN_CLOUD_URL)")
    p.add_argument("--token", help="API token with the publish scope (or BRAIN_CLOUD_TOKEN)")
    p.add_argument("--slug", help="brain name in the cloud (default: brain.yaml name)")
    p.set_defaults(fn=cmd_publish)

    p = sub.add_parser("audit", help="summarise the cross-harness audit log")
    p.add_argument("--days", type=int, default=7)
    p.set_defaults(fn=cmd_audit)

    sub.add_parser("doctor", help="check installed harnesses and brain health").set_defaults(fn=cmd_doctor)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except loader.BrainNotFound as exc:
        print(f"error: {exc}. Run `brain init` or `brain import claude`.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
