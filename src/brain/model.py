"""Canonical, harness-neutral data model for an Enterprise Brain.

Everything an AI coding harness needs to behave like "our company's agent"
is described here once, independently of Claude Code, Codex, Gemini CLI,
Cursor, OpenCode or whichever model sits underneath. Target adapters
(``brain.targets``) translate this model into each harness's native files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Canonical capability names used by skills (allowed-tools), subagents (tools)
# and hooks (tools filter). Each target maps these to its own tool names.
CAPABILITIES = ("read", "search", "edit", "shell", "web", "mcp", "agent", "todo")

# Canonical lifecycle events. Each target maps these to its own event names.
EVENTS = (
    "session_start",
    "session_end",
    "prompt_submit",
    "pre_tool",
    "post_tool",
    "stop",
    "pre_compact",
    "subagent_start",
    "subagent_stop",
    "notification",
)

TARGET_NAMES = ("claude", "codex", "gemini", "cursor", "opencode", "gateway")

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def valid_name(name: str) -> bool:
    """Agent Skills naming rule: 1-64 chars, lowercase alnum + single hyphens."""
    return bool(name) and len(name) <= 64 and bool(NAME_RE.match(name))


@dataclass
class Diagnostic:
    level: str  # "error" | "warning"
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.level.upper()}: {self.where}: {self.message}"


@dataclass
class ModelProfile:
    """A stable, vendor-neutral model alias such as ``smart`` or ``fast``.

    ``per_target`` maps a target name to the concrete model id that target
    should use. ``gateway`` entries may be dicts with LiteLLM params.
    """

    name: str
    per_target: dict[str, Any] = field(default_factory=dict)
    description: str = ""


@dataclass
class Runtime:
    python: str = "python3"
    brain_command: list[str] = field(default_factory=lambda: ["brain"])
    register_mcp: bool = True
    audit_dir: str = ".brain/audit"


@dataclass
class Instruction:
    name: str
    body: str
    targets: list[str] | None = None  # None = all targets
    source: str = ""
    origin: str = "local"  # "local" or the extended brain's name


@dataclass
class Skill:
    name: str
    description: str
    body: str
    source_dir: Path
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    allowed_tools: list[str] = field(default_factory=list)  # canonical caps
    invocation: str = "both"  # "model" | "user" | "both"
    argument_hint: str | None = None
    files: list[str] = field(default_factory=list)  # support files, posix rel
    origin: str = "local"


@dataclass
class Agent:
    name: str
    description: str
    prompt: str
    model: str = "inherit"  # profile name or "inherit"
    tools: list[str] | None = None  # canonical caps; None = inherit all
    skills: list[str] = field(default_factory=list)
    max_turns: int | None = None
    temperature: float | None = None
    source: str = ""
    origin: str = "local"

    @property
    def readonly(self) -> bool:
        return self.tools is not None and not ({"edit", "shell"} & set(self.tools))


@dataclass
class McpServer:
    name: str
    transport: str  # "stdio" | "http"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    bearer_token_env: str | None = None
    include_tools: list[str] = field(default_factory=list)
    exclude_tools: list[str] = field(default_factory=list)
    targets: list[str] | None = None
    description: str = ""
    origin: str = "local"


@dataclass
class HookRule:
    name: str
    events: list[str]
    run: str  # "builtin:policy" | "builtin:audit" | "builtin:context" | shell command
    tools: list[str] | None = None  # canonical caps filter for tool events
    timeout: int = 30  # seconds
    compat: str = "canonical"  # "canonical" | "claude" (legacy Claude Code hook script)
    targets: list[str] | None = None
    origin: str = "local"


@dataclass
class Rule:
    pattern: str
    reason: str
    locked: bool = False  # true when inherited from an org brain


@dataclass
class Policy:
    fail_closed: bool = True
    shell_deny: list[Rule] = field(default_factory=list)
    shell_ask: list[Rule] = field(default_factory=list)
    protected_paths: list[str] = field(default_factory=list)  # no read, no edit
    readonly_paths: list[str] = field(default_factory=list)  # no edit
    protect_generated: bool = True  # generated harness files are read-only to agents
    scan_prompts_for_secrets: bool = True
    secret_patterns: list[Rule] = field(default_factory=list)  # extra, on top of built-ins
    mcp_allow: list[str] | None = None  # None = allow all configured servers


@dataclass
class Memory:
    slug: str
    title: str
    kind: str  # decision | fact | runbook | lesson | glossary
    body: str
    tags: list[str] = field(default_factory=list)
    pin: bool = False  # pinned memories are injected at session start everywhere
    status: str = "active"
    created: str = ""
    path: str = ""
    origin: str = "local"


@dataclass
class Brain:
    root: Path  # the repository root (parent of .brain)
    name: str
    description: str = ""
    targets: list[str] = field(default_factory=lambda: list(TARGET_NAMES))
    runtime: Runtime = field(default_factory=Runtime)
    profiles: dict[str, ModelProfile] = field(default_factory=dict)
    default_profile: str | None = None  # models.default: the session model everywhere
    instructions: list[Instruction] = field(default_factory=list)
    skills: dict[str, Skill] = field(default_factory=dict)
    agents: dict[str, Agent] = field(default_factory=dict)
    mcp: dict[str, McpServer] = field(default_factory=dict)
    hooks: list[HookRule] = field(default_factory=list)
    policy: Policy = field(default_factory=Policy)
    memories: list[Memory] = field(default_factory=list)
    extends: list[str] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def brain_dir(self) -> Path:
        return self.root / ".brain"

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "error"]

    def instructions_for(self, target: str) -> list[Instruction]:
        return [i for i in self.instructions if i.targets is None or target in i.targets]

    def mcp_for(self, target: str) -> list[McpServer]:
        return [s for s in self.mcp.values() if s.targets is None or target in s.targets]

    def hooks_for(self, target: str) -> list[HookRule]:
        return [h for h in self.hooks if h.targets is None or target in h.targets]

    def resolve_model(self, profile: str, target: str) -> Any | None:
        """Return the concrete model for ``target`` or None to inherit."""
        if not profile or profile == "inherit":
            return None
        prof = self.profiles.get(profile)
        if prof is None:
            return None
        return prof.per_target.get(target)
