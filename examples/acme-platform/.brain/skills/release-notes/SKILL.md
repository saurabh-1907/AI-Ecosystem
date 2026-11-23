---
name: release-notes
description: Draft customer-facing release notes from merged changes since the last tag.
invocation: user
argument-hint: <from-tag>..<to-ref>
allowed-tools: [read, search, shell]
---

# Release notes

1. List merged changes: `git log --merges --pretty='%s' <range>`.
2. Group into Added / Changed / Fixed / Security. Drop internal-only changes.
3. Write for customers: what changed for them, not how it was implemented.
4. Flag anything that needs a migration or config change in a "Before you upgrade" section.
