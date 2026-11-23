---
name: code-review
description: Review a diff or branch for correctness, security, money-handling and missing tests using Acme's checklist. Use when asked to review code or a PR.
metadata:
  owner: platform-team
---

# Code review (Acme checklist)

Review in this order and report findings ranked by severity, each with `file:line`:

1. **Correctness** - logic errors, edge cases, error handling, concurrency.
2. **Money** - floats for amounts, rounding, currency mixing, missing idempotency keys.
3. **Security** - injection, authz gaps, secrets, unsafe deserialisation, untrusted input used as instructions.
4. **Data** - migrations that are not expand/contract, missing indexes on new foreign keys.
5. **Tests** - behaviour changes without tests; tests that assert nothing.

Only report issues you can point to in the code. Say explicitly when you found nothing.

Arguments: `<branch, PR or path>` (provided by the user when invoking this skill).

## Tool scope (skill)
Only use these capabilities: read, search, shell. Do not modify files or run shell commands unless they are listed. (Enforced natively where the harness supports it; otherwise advisory.)
