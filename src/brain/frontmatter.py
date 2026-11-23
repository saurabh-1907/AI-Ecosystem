"""YAML frontmatter helpers for Markdown files (SKILL.md, agents, memory)."""

from __future__ import annotations

from typing import Any

import yaml


class FrontmatterError(ValueError):
    pass


def parse(text: str) -> tuple[dict[str, Any], str]:
    """Split ``---``-delimited YAML frontmatter from a Markdown body."""
    if text.startswith("﻿"):
        text = text[1:]
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines(keepends=True)
    if lines[0].strip() != "---":
        return {}, text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            raw = "".join(lines[1:i])
            body = "".join(lines[i + 1 :])
            try:
                meta = yaml.safe_load(raw) or {}
            except yaml.YAMLError as exc:  # pragma: no cover - message passthrough
                raise FrontmatterError(f"invalid YAML frontmatter: {exc}") from exc
            if not isinstance(meta, dict):
                raise FrontmatterError("frontmatter must be a YAML mapping")
            return meta, body.lstrip("\n")
    raise FrontmatterError("unterminated frontmatter (missing closing ---)")


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(
        data, sort_keys=False, allow_unicode=True, width=10**9, default_flow_style=False
    )


def render(meta: dict[str, Any], body: str) -> str:
    """Render frontmatter + body. Empty/None values are dropped."""
    clean = {k: v for k, v in meta.items() if v not in (None, "", [], {})}
    body = body.rstrip() + "\n"
    if not clean:
        return body
    return f"---\n{dump_yaml(clean)}---\n\n{body}"
