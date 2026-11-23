---
name: release-notes
description: Draft customer-facing release notes from merged changes since the last tag.
disable-model-invocation: true
---

# Release notes

1. List merged changes: `git log --merges --pretty='%s' <range>`.
2. Group into Added / Changed / Fixed / Security. Drop internal-only changes.
3. Write for customers: what changed for them, not how it was implemented.
4. Flag anything that needs a migration or config change in a "Before you upgrade" section.

Arguments: `<from-tag>..<to-ref>` (provided by the user when invoking this skill).

## Tool scope (skill)
Only use these capabilities: read, search, shell. Do not modify files or run shell commands unless they are listed. (Enforced natively where the harness supports it; otherwise advisory.)
