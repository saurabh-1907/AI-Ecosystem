---
name: incident-postmortem
description: Write a blameless incident postmortem in Acme's format. Use when the user asks for a postmortem, incident review, or RCA.
---

# Incident postmortem

1. Search organisational memory for related incidents and runbooks (`memory_search`).
2. Gather the timeline from the information the user provides. Do not invent timestamps.
3. Fill in `template.md` from this skill (load it with your file tools, or `skill_get file=template.md`).
4. Keep it blameless: describe systems and decisions, not people.
5. Record the key lesson with `memory_write` (kind `lesson`) so every future agent knows it.

Arguments: `<incident id or summary>` (provided by the user when invoking this skill).

## Tool scope (skill)
Only use these capabilities: read, search, mcp:brain. Do not modify files or run shell commands unless they are listed. (Enforced natively where the harness supports it; otherwise advisory.)
