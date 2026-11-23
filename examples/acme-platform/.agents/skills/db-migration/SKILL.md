---
name: db-migration
description: Plan and write a safe PostgreSQL schema migration using the expand/contract pattern. Use for any schema change.
---

# Safe database migration

Never combine expand and contract in one deploy.

1. **Expand**: add nullable columns / new tables / new indexes `CONCURRENTLY`. Code must work with old and new schema.
2. **Migrate**: backfill in batches (see `scripts/backfill_template.py`), idempotent and resumable.
3. **Contract**: only after all readers use the new schema, drop old columns in a separate release.

Check every migration with `scripts/check_migration.py <file>` before proposing it.

## Tool scope (skill)
Only use these capabilities: read, search, edit, shell. Do not modify files or run shell commands unless they are listed. (Enforced natively where the harness supports it; otherwise advisory.)
