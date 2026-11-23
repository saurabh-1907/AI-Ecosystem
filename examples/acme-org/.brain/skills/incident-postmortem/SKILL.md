---
name: incident-postmortem
description: Write a blameless incident postmortem in Acme's format. Use when the user asks for a postmortem, incident review, or RCA.
invocation: both
argument-hint: <incident id or summary>
allowed-tools: [read, search, mcp:brain]
---

# Incident postmortem

1. Search organisational memory for related incidents and runbooks (`memory_search`).
2. Gather the timeline from the information the user provides. Do not invent timestamps.
3. Fill in `template.md` from this skill (load it with your file tools, or `skill_get file=template.md`).
4. Keep it blameless: describe systems and decisions, not people.
5. Record the key lesson with `memory_write` (kind `lesson`) so every future agent knows it.
