from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "examples"
sys.path.insert(0, str(REPO / "src"))

from brain import compiler, loader  # noqa: E402


def _copy_brain(src: Path, dst: Path) -> None:
    shutil.copytree(src / ".brain", dst / ".brain", ignore=shutil.ignore_patterns("runtime", "audit", ".index", "brain.lock.json"))


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """A fresh copy of the example org + platform brains (sources only)."""
    _copy_brain(EXAMPLES / "acme-org", tmp_path / "acme-org")
    _copy_brain(EXAMPLES / "acme-platform", tmp_path / "acme-platform")
    return tmp_path


@pytest.fixture()
def platform(workspace: Path) -> Path:
    return workspace / "acme-platform"


@pytest.fixture()
def compiled(platform: Path) -> Path:
    brain = loader.load(platform)
    assert not brain.errors, brain.errors
    result = compiler.build(brain)
    assert not result.errors, result.errors
    rep = compiler.write(platform, result)
    assert not rep.conflicts, rep.conflicts
    return platform


def run_hook(root: Path, harness: str, event: str, payload: dict, sha: str | None = "auto", env: dict | None = None) -> str:
    script = root / ".brain" / "runtime" / "brain_hook.py"
    args = [sys.executable, str(script), "--harness", harness, "--event", event]
    if sha == "auto":
        sha = json.loads((root / ".brain" / "brain.lock.json").read_text())["digest"]
    if sha:
        args += ["--sha256", sha]
    import os

    full_env = dict(os.environ)
    full_env.update(env or {})
    full_env["BRAIN_AUDIT_DIR"] = str(root / ".brain" / "audit")
    proc = subprocess.run(args, input=json.dumps(payload), capture_output=True, text=True, cwd=root, env=full_env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout
