"""Target adapters: one per agent harness (plus the model gateway)."""

from __future__ import annotations

from .base import Target
from .claude import Claude
from .codex import Codex
from .cursor import Cursor
from .gateway import Gateway
from .gemini import Gemini
from .opencode import OpenCode

REGISTRY: dict[str, type[Target]] = {
    "claude": Claude,
    "codex": Codex,
    "gemini": Gemini,
    "cursor": Cursor,
    "opencode": OpenCode,
    "gateway": Gateway,
}


def get(name: str) -> Target:
    return REGISTRY[name]()
