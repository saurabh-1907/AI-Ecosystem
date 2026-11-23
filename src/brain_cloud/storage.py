"""Brain snapshots: validate uploads, extract safely, cache per version.

Archives live in the database (so app containers stay stateless). They are
extracted on demand into ``DATA_DIR/snapshots/<version id>/`` - a cache that
can be wiped at any time.
"""

from __future__ import annotations

import io
import os
import shutil
import tarfile
import tempfile
import threading
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

from brain import compiler, loader
from brain.model import Brain

MAX_FILES = 3000
MAX_TOTAL_BYTES = 60 * 1024 * 1024
_lock = threading.Lock()


class UploadError(ValueError):
    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.details = details or []


def _gunzip_bounded(data: bytes, limit: int) -> bytes:
    """Decompress gzip with a hard output cap, so a small 'zip bomb' can't burn CPU or memory."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    view = memoryview(data)
    step = 64 * 1024
    for i in range(0, len(view), step):
        out += d.decompress(view[i:i + step], limit + 1 - len(out))
        if len(out) > limit or d.unconsumed_tail:
            raise UploadError("archive expands beyond the size limit")
    out += d.flush()
    if len(out) > limit:
        raise UploadError("archive expands beyond the size limit")
    return bytes(out)


def safe_extract(data: bytes, dest: Path) -> None:
    """Extract a .brain tarball without trusting it: bounded decompression, regular
    files and dirs only, no absolute paths, no '..', everything under .brain/."""
    try:
        raw = _gunzip_bounded(data, MAX_TOTAL_BYTES + 1024 * 1024)  # + tar headers
    except zlib.error as exc:
        raise UploadError(f"not a gzip-compressed tar archive: {exc}") from exc
    try:
        tf = tarfile.open(fileobj=io.BytesIO(raw), mode="r:")
    except (tarfile.TarError, OSError) as exc:
        raise UploadError(f"not a tar archive: {exc}") from exc
    total = 0
    with tf:
        members = tf.getmembers()
        if len(members) > MAX_FILES:
            raise UploadError(f"archive has more than {MAX_FILES} entries")
        for m in members:
            name = PurePosixPath(m.name)
            if m.name.startswith("/") or ".." in name.parts or "\\" in m.name:
                raise UploadError(f"unsafe path in archive: {m.name}")
            if not name.parts or name.parts[0] != ".brain":
                raise UploadError(f"archive may only contain .brain/ (found {m.name})")
            if not (m.isfile() or m.isdir()):
                raise UploadError(f"links and special files are not allowed: {m.name}")
            total += m.size
            if total > MAX_TOTAL_BYTES:
                raise UploadError("archive expands beyond the size limit")
        for m in members:
            target = dest / m.name
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            if src is None:
                continue
            with open(target, "wb") as fh:
                shutil.copyfileobj(src, fh)
            os.chmod(target, 0o644)


def summarise(brain: Brain) -> dict[str, Any]:
    p = brain.policy
    return {
        "name": brain.name,
        "description": brain.description,
        "targets": brain.targets,
        "flattened_from": [],
        "instructions": [{"name": i.name, "targets": i.targets, "chars": len(i.body)} for i in brain.instructions],
        "skills": [{"name": s.name, "description": s.description, "invocation": s.invocation, "allowed_tools": s.allowed_tools} for s in brain.skills.values()],
        "agents": [{"name": a.name, "description": a.description, "model": a.model, "tools": a.tools} for a in brain.agents.values()],
        "mcp": [{"name": s.name, "transport": s.transport, "description": s.description} for s in brain.mcp.values()],
        "hooks": [{"name": h.name, "events": h.events, "run": h.run if h.run.startswith("builtin:") else "script", "compat": h.compat} for h in brain.hooks],
        "profiles": {name: {k: (v if isinstance(v, str) else (v or {}).get("model")) for k, v in prof.per_target.items()} for name, prof in brain.profiles.items()},
        "default_profile": brain.default_profile,
        "policy": {
            "fail_closed": p.fail_closed,
            "shell_deny": [{"pattern": r.pattern, "reason": r.reason, "locked": r.locked} for r in p.shell_deny],
            "shell_ask": [{"pattern": r.pattern, "reason": r.reason, "locked": r.locked} for r in p.shell_ask],
            "protected_paths": p.protected_paths,
            "readonly_paths": p.readonly_paths,
            "mcp_allow": p.mcp_allow,
            "scan_prompts_for_secrets": p.scan_prompts_for_secrets,
        },
        "memories": len(brain.memories),
    }


def validate_upload(data: bytes, max_bytes: int) -> tuple[Brain, dict[str, Any], list[dict[str, str]], str]:
    if len(data) > max_bytes:
        raise UploadError(f"upload exceeds {max_bytes // (1024 * 1024)} MB")
    tmp = Path(tempfile.mkdtemp(prefix="brain-upload-"))
    try:
        safe_extract(data, tmp)
        if not (tmp / ".brain" / "brain.yaml").is_file():
            raise UploadError("archive has no .brain/brain.yaml")
        try:
            brain = loader.load(tmp)
        except Exception as exc:  # noqa: BLE001 - surface any loader failure as a 422
            raise UploadError(f"could not load brain: {exc}") from exc
        if brain.extends:
            raise UploadError("publish a flattened brain (`brain publish` does this automatically); 'extends' cannot be resolved on the server")
        if brain.errors:
            raise UploadError("brain has validation errors", [str(e) for e in brain.errors])
        result = compiler.build(brain)
        if result.errors:
            raise UploadError("brain does not compile", result.errors)
        report = [{"target": r.target, "status": r.status, "item": r.item, "note": r.note} for r in result.rows]
        return brain, summarise(brain), report, result.digest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def snapshot_root(data_dir: Path, version_id: int, archive: bytes) -> Path:
    """Return a directory containing the extracted snapshot (extracting once)."""
    root = Path(data_dir) / "snapshots" / str(version_id)
    if (root / ".brain" / "brain.yaml").is_file():
        return root
    with _lock:
        if (root / ".brain" / "brain.yaml").is_file():
            return root
        root.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=f"{version_id}-", dir=root.parent))
        safe_extract(archive, tmp)
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
        tmp.rename(root)
    return root
