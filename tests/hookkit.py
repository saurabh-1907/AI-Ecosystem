"""Helpers shared by the core tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def run_hook(root: Path, harness: str, event: str, payload: dict, sha: str | None = "auto", env: dict | None = None) -> str:
    script = root / ".brain" / "runtime" / "brain_hook.py"
    args = [sys.executable, str(script), "--harness", harness, "--event", event]
    if sha == "auto":
        sha = json.loads((root / ".brain" / "brain.lock.json").read_text())["digest"]
    if sha:
        args += ["--sha256", sha]
    import os

    full_env = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_AUDIT")}
    full_env.update(env or {})
    full_env.setdefault("BRAIN_AUDIT_DIR", str(root / ".brain" / "audit"))
    proc = subprocess.run(args, input=json.dumps(payload), capture_output=True, text=True, cwd=root, env=full_env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout
